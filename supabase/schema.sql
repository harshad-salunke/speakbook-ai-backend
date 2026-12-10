-- SpeakBook AI — Supabase schema with Row Level Security.
-- The FastAPI backend creates the same tables itself (SQLAlchemy create_all) when DATABASE_URL
-- points at this database; run this file once in the Supabase SQL editor to add RLS, so an
-- owner (and anyone reading through Supabase directly) only ever sees their own business.
-- The backend connects as the postgres role and enforces ownership in code as well.

create table if not exists businesses (
  id varchar(36) primary key,
  owner_id varchar(64) not null,
  name varchar(200) default '',
  persona varchar(40) default 'custom',
  languages jsonb default '[]'::jsonb,          -- primary first
  owner_name varchar(120) default '',
  city varchar(120) default '', district varchar(120) default '', state varchar(120) default '',
  phone varchar(20) default '', upi_id varchar(120) default '',
  profile_json jsonb default '{}'::jsonb,       -- drives the whole UI
  briefing_time varchar(5) default '08:00',
  created_at timestamptz default now()
);
create index if not exists ix_businesses_owner_id on businesses(owner_id);

create table if not exists registers (
  id varchar(36) primary key,
  business_id varchar(36) references businesses(id) on delete cascade,
  key varchar(60) not null,
  kind varchar(20) not null,                    -- ledger|money|quantity|attendance|measure|order|collection|rate
  title varchar(120) not null,
  fields_json jsonb default '{}'::jsonb,
  settings_json jsonb default '{}'::jsonb,      -- rate, wage, wage_type, hours_per_day, salary, prices
  position integer default 0,
  created_at timestamptz default now()
);
create index if not exists ix_registers_business_id on registers(business_id);

create table if not exists people (
  id varchar(36) primary key,
  business_id varchar(36) references businesses(id) on delete cascade,
  name varchar(120) not null,
  aliases jsonb default '[]'::jsonb,
  phone varchar(20) default '', whatsapp varchar(20) default '',
  preferred_language varchar(10) default '',
  notes text default '',
  created_at timestamptz default now()
);
create index if not exists ix_people_business_id on people(business_id);

create table if not exists entries (
  id varchar(36) primary key,
  business_id varchar(36) references businesses(id) on delete cascade,
  register_id varchar(36) references registers(id) on delete cascade,
  person_id varchar(36) references people(id) on delete set null,
  values_json jsonb default '{}'::jsonb,
  amount double precision default 0,
  delta double precision default 0,             -- signed effect on the person's balance
  occurred_at timestamptz default now(),
  source varchar(20) default 'voice',           -- voice|bubble|import|skill|app
  confidence double precision default 1,
  created_by varchar(64) default '',
  deleted_at timestamptz,
  created_at timestamptz default now()
);
create index if not exists ix_entries_biz_reg_time on entries(business_id, register_id, occurred_at);
create index if not exists ix_entries_person_id on entries(person_id);

create table if not exists skills (
  id varchar(36) primary key,
  business_id varchar(36) references businesses(id) on delete cascade,  -- null = library
  key varchar(60) default '',
  name varchar(80) not null,
  icon varchar(40) default 'bolt',
  triggers jsonb default '[]'::jsonb,
  recipe_json jsonb default '{}'::jsonb,
  pinned_slot integer check (pinned_slot between 1 and 6),  -- 1 = Speaky (system), 2-6 = the owner's
  created_at timestamptz default now()
);
create unique index if not exists ux_skills_pin on skills(business_id, pinned_slot) where pinned_slot is not null;

create table if not exists conversations (
  id varchar(36) primary key,
  business_id varchar(36) references businesses(id) on delete cascade,
  session_id varchar(64),
  turn_json jsonb default '{}'::jsonb,
  context_json jsonb default '{}'::jsonb,
  created_at timestamptz default now()
);

create table if not exists documents (
  id varchar(36) primary key,
  business_id varchar(36) references businesses(id) on delete cascade,
  type varchar(20) not null,                    -- bill|statement|labour_bill|slip|export
  person_id varchar(36),
  period varchar(40) default '',
  storage_path varchar(300) default '',
  total double precision default 0,
  data_json jsonb default '{}'::jsonb,
  created_at timestamptz default now()
);

create table if not exists imports (
  id varchar(36) primary key,
  business_id varchar(36) references businesses(id) on delete cascade,
  image_path varchar(300) default '',
  rows_json jsonb default '[]'::jsonb,
  status varchar(20) default 'review',
  created_at timestamptz default now()
);

-- Configurable platform: dynamic sheets, their rows, configuration proposals, tasks.
create table if not exists sheets (
  id varchar(36) primary key,
  business_id varchar(36) references businesses(id) on delete cascade,
  key varchar(60) not null,
  title jsonb default '{}'::jsonb,
  icon varchar(40) default 'table_chart',
  module varchar(40) default 'custom',
  source varchar(20) default 'table',          -- register | people | table
  register_id varchar(36),
  columns_json jsonb default '[]'::jsonb,
  origin varchar(20) default 'template',       -- template | register | ai | owner
  position int default 0,
  created_at timestamptz default now(),
  unique (business_id, key)
);
create index if not exists ix_sheets_business on sheets(business_id);

create table if not exists sheet_rows (
  id varchar(36) primary key,
  business_id varchar(36) references businesses(id) on delete cascade,
  sheet_id varchar(36) references sheets(id) on delete cascade,
  values_json jsonb default '{}'::jsonb,
  source varchar(20) default 'app',
  created_by varchar(64) default '',
  deleted_at timestamptz,
  created_at timestamptz default now(),
  updated_at timestamptz default now()
);
create index if not exists ix_sheet_rows_sheet on sheet_rows(business_id, sheet_id);

create table if not exists config_changes (
  id varchar(36) primary key,
  business_id varchar(36) references businesses(id) on delete cascade,
  agent varchar(40) default 'configuration',
  kind varchar(30) not null,                   -- enable_module | add_sheet | add_column
  payload_json jsonb default '{}'::jsonb,
  reason text default '',
  status varchar(20) default 'pending',        -- pending | applied | rejected
  created_at timestamptz default now(),
  decided_at timestamptz
);
create index if not exists ix_config_changes_business on config_changes(business_id);

create table if not exists tasks (
  id varchar(36) primary key,
  business_id varchar(36) references businesses(id) on delete cascade,
  title varchar(200) not null,
  detail text default '',
  action varchar(40) default 'manual',
  payload_json jsonb default '{}'::jsonb,
  insight_key varchar(120) default '',
  status varchar(20) default 'proposed',       -- proposed | approved | done | dismissed
  result_json jsonb default '{}'::jsonb,
  created_at timestamptz default now(),
  decided_at timestamptz
);
create index if not exists ix_tasks_business on tasks(business_id);

-- Voice sessions: pending confirmation / follow-up between turns, so any worker can continue
-- a conversation. Short-lived (SESSION_TTL_SECONDS); purged by the backend at startup.
create table if not exists voice_sessions (
  id varchar(64) primary key,
  business_id varchar(36) references businesses(id) on delete cascade,
  data_json jsonb default '{}'::jsonb,
  updated_at timestamptz default now()
);
create index if not exists ix_voice_sessions_business on voice_sessions(business_id);
create index if not exists ix_voice_sessions_updated on voice_sessions(updated_at);

-- ── Row Level Security ──────────────────────────────────────────────────────────────────
alter table businesses enable row level security;
alter table registers enable row level security;
alter table people enable row level security;
alter table entries enable row level security;
alter table skills enable row level security;
alter table conversations enable row level security;
alter table documents enable row level security;
alter table imports enable row level security;
alter table sheets enable row level security;
alter table sheet_rows enable row level security;
alter table config_changes enable row level security;
alter table tasks enable row level security;
alter table voice_sessions enable row level security;

create or replace function public.owns_business(bid varchar) returns boolean
language sql stable security definer set search_path = public as $$
  select exists(select 1 from businesses b where b.id = bid and b.owner_id = auth.uid()::text)
$$;

drop policy if exists own_business on businesses;
create policy own_business on businesses for all using (owner_id = auth.uid()::text)
  with check (owner_id = auth.uid()::text);

do $$
declare t text;
begin
  foreach t in array array['registers','people','entries','conversations','documents','imports',
                         'sheets','sheet_rows','config_changes','tasks','voice_sessions'] loop
    execute format('drop policy if exists own_rows on %I', t);
    execute format('create policy own_rows on %I for all using (public.owns_business(business_id)) '
                   'with check (public.owns_business(business_id))', t);
  end loop;
end $$;

drop policy if exists own_or_library on skills;
create policy own_or_library on skills for select using (business_id is null or public.owns_business(business_id));
drop policy if exists own_skills_write on skills;
create policy own_skills_write on skills for all using (public.owns_business(business_id))
  with check (public.owns_business(business_id));

-- Realtime: the app listens for entry changes to refresh Home. Idempotent: adding a table
-- that is already in the publication is an error, so check first.
do $$
begin
  if not exists (select 1 from pg_publication_tables
                 where pubname = 'supabase_realtime' and schemaname = 'public' and tablename = 'entries') then
    alter publication supabase_realtime add table entries;
  end if;
end $$;

-- Conversations older than 30 days are deleted by the backend at startup; optionally also:
-- select cron.schedule('speakbook-retention', '0 3 * * *',
--   $$delete from conversations where created_at < now() - interval '30 days'$$);

-- ══ Finale additions (additive; safe to re-run) ═════════════════════════════════════════
alter table people add column if not exists role varchar(20) default '';
alter table documents add column if not exists status varchar(20);
-- PLAN M7 U1 (additive): entries per site, and entries that settle an order or a document.
-- RLS: entries already has its policy (owns_business), nothing new to add.
alter table entries add column if not exists site_id varchar(36);
alter table entries add column if not exists ref_id varchar(36);
create index if not exists ix_entries_site_id on entries(site_id);
-- people.role contact types (no app users, D42): customer, supplier, client, worker, farmer, buyer.
alter table documents add column if not exists kind varchar(30);
alter table documents add column if not exists version integer;
alter table documents add column if not exists parent_id varchar(36);
alter table documents add column if not exists lines_json jsonb;
alter table documents add column if not exists discount double precision;
alter table documents add column if not exists advance double precision;
alter table documents add column if not exists paid double precision;
alter table documents add column if not exists due double precision;
alter table documents add column if not exists site_id varchar(36);
alter table documents add column if not exists booked_batch varchar(20);
alter table documents add column if not exists updated_at timestamptz;

-- PLAN F14 / D46: shared AI rate limit (RATE_LIMIT_STORE=db). Hashed token + minute only, no user content.
-- Backend-only: RLS on and no policy, so app clients can neither read nor write it.
create table if not exists rate_limit_hits (key varchar(16) not null, minute integer not null,
  hits integer default 0, primary key (key, minute));
alter table rate_limit_hits enable row level security;
-- PLAN M7 U4: a site's planned spend, compared with what was spent (additive).
alter table sites add column if not exists budget double precision;
-- PLAN M7 U5: HSN code per stocked item, printed on GST bills (additive).
alter table items add column if not exists hsn varchar(8);
-- PLAN C12: a customer's udhaar limit (warning only, never blocks); null = no limit (additive).
alter table people add column if not exists credit_limit double precision;
-- PLAN M7 U5: document numbers per (business, series, financial year), taken atomically.
create table if not exists number_series (
  id varchar(36) primary key, business_id varchar(36) not null references businesses(id) on delete cascade,
  series varchar(10) not null, fy varchar(5) default '', next_no integer default 1,
  constraint uq_number_series unique (business_id, series, fy));
create index if not exists ix_number_series_business on number_series(business_id);

create table if not exists sites (
  id varchar(36) primary key, business_id varchar(36) not null references businesses(id) on delete cascade,
  name varchar(120) not null, aliases jsonb default '[]'::jsonb, client_person_id varchar(36),
  status varchar(20) default 'active', created_at timestamptz default now());
create index if not exists ix_sites_business on sites(business_id);

create table if not exists items (
  id varchar(36) primary key, business_id varchar(36) not null references businesses(id) on delete cascade,
  site_id varchar(36), register_id varchar(36), name varchar(120) not null, key varchar(120) default '',
  aliases jsonb default '[]'::jsonb, unit varchar(20) default '', sell_price double precision,
  last_buy_price double precision, min_qty double precision, category varchar(60) default '',
  active integer default 1, created_at timestamptz default now());
create index if not exists ix_items_business on items(business_id);

create table if not exists stock_movements (
  id varchar(36) primary key, business_id varchar(36) not null references businesses(id) on delete cascade,
  item_id varchar(36) not null references items(id) on delete cascade, site_id varchar(36),
  qty double precision default 0, set_to double precision, type varchar(10) default 'in',
  source varchar(20) default 'manual', source_id varchar(36), entry_id varchar(36) unique,
  note varchar(200) default '', created_by varchar(64) default '', occurred_at timestamptz default now(),
  created_at timestamptz default now());
create index if not exists ix_moves_biz_item on stock_movements(business_id, item_id);

create table if not exists purchases (
  id varchar(36) primary key, business_id varchar(36) not null references businesses(id) on delete cascade,
  supplier_person_id varchar(36), site_id varchar(36), bill_no varchar(60) default '', bill_date varchar(10) default '',
  total_computed double precision default 0, total_on_bill double precision, paid_amount double precision default 0,
  image_path varchar(300) default '', image_hash varchar(64) default '', status varchar(20) default 'confirmed',
  batch varchar(20) default '', created_at timestamptz default now());
create index if not exists ix_purchases_business on purchases(business_id);
create index if not exists ix_purchases_hash on purchases(image_hash);

create table if not exists purchase_lines (
  id varchar(36) primary key, purchase_id varchar(36) not null references purchases(id) on delete cascade,
  business_id varchar(36) not null, item_id varchar(36), raw_text varchar(200) default '',
  qty double precision default 0, unit varchar(20) default '', rate double precision default 0,
  amount double precision default 0, confidence double precision default 1);
create index if not exists ix_purchase_lines_purchase on purchase_lines(purchase_id);

create table if not exists scans (
  id varchar(36) primary key, business_id varchar(36) not null references businesses(id) on delete cascade,
  storage_path varchar(300) default '', mime varchar(60) default '', image_hash varchar(64) default '',
  source varchar(20) default 'upload', doc_type varchar(30) default '', extraction_json jsonb default '{}'::jsonb,
  kept integer default 0, created_at timestamptz default now());
create index if not exists ix_scans_business on scans(business_id);

create table if not exists insights (
  id varchar(36) primary key, business_id varchar(36) not null references businesses(id) on delete cascade,
  type varchar(40) not null, priority integer default 50, facts_json jsonb default '{}'::jsonb,
  text_by_language_json jsonb default '{}'::jsonb, action jsonb default '{}'::jsonb,
  valid_until timestamptz, created_at timestamptz default now());
create index if not exists ix_insights_business on insights(business_id);

create table if not exists schemes (
  id varchar(60) primary key, name jsonb default '{}'::jsonb, ministry varchar(200) default '',
  official_url varchar(300) default '', business_types jsonb default '[]'::jsonb, states jsonb default '[]'::jsonb,
  who_can_apply jsonb default '{}'::jsonb, benefit jsonb default '{}'::jsonb, documents jsonb default '{}'::jsonb,
  how_to_apply jsonb default '{}'::jsonb, eligibility_json jsonb default '{}'::jsonb, source_url varchar(300) default '',
  last_verified_at varchar(10) default '', verified integer default 1, created_at timestamptz default now());

create table if not exists scheme_updates (
  id varchar(36) primary key, scheme_id varchar(60), title varchar(300) default '',
  summary_json jsonb default '{}'::jsonb, business_types jsonb default '[]'::jsonb, source_url varchar(300) default '',
  content_hash varchar(64) default '', found_at timestamptz default now());

create table if not exists business_scheme_status (
  id varchar(36) primary key, business_id varchar(36) not null references businesses(id) on delete cascade,
  scheme_id varchar(60) not null, status varchar(20) default 'seen', updated_at timestamptz default now());

create table if not exists payment_inbox (
  id varchar(36) primary key, business_id varchar(36) not null references businesses(id) on delete cascade,
  source_app varchar(80) default '', amount double precision default 0, payer_name varchar(120) default '',
  raw_text varchar(300) default '', received_at timestamptz default now(), matched_person_id varchar(36),
  status varchar(20) default 'new', entry_batch varchar(20) default '', fingerprint varchar(64) default '');
create index if not exists ix_payment_inbox_business on payment_inbox(business_id);

create table if not exists reminders (
  id varchar(36) primary key, business_id varchar(36) not null references businesses(id) on delete cascade,
  person_id varchar(36), schedule varchar(40) default '', template varchar(40) default 'payment',
  next_run_at timestamptz, active integer default 1, created_at timestamptz default now());

create table if not exists notifications (
  id varchar(36) primary key, business_id varchar(36) not null references businesses(id) on delete cascade,
  kind varchar(30) default 'info', title varchar(200) default '', body text default '', link varchar(300) default '',
  data_json jsonb default '{}'::jsonb, read_at timestamptz, created_at timestamptz default now());
create index if not exists ix_notifications_business on notifications(business_id);

do $$
declare t text;
begin
  foreach t in array array['sites','items','stock_movements','purchases','purchase_lines','scans','insights',
                         'business_scheme_status','payment_inbox','reminders','notifications','number_series'] loop
    execute format('alter table %I enable row level security', t);
    execute format('drop policy if exists own_rows on %I', t);
    execute format('create policy own_rows on %I for all using (public.owns_business(business_id)) '
                   'with check (public.owns_business(business_id))', t);
  end loop;
end $$;

-- Schemes and scheme updates are public reference data: anyone signed in may read, only the
-- backend (service role) writes.
alter table schemes enable row level security;
alter table scheme_updates enable row level security;
drop policy if exists read_all on schemes;
create policy read_all on schemes for select using (auth.role() = 'authenticated');
drop policy if exists read_all on scheme_updates;
create policy read_all on scheme_updates for select using (auth.role() = 'authenticated');

-- ══ Speaky (AI counter assistant; additive, safe to re-run) ═══════════════════════════════
alter table skills add column if not exists is_system integer default 0;
-- Speaky takes bubble slot 1, the owner keeps 5 pins (2-6): widen the old 1-5 check.
alter table skills drop constraint if exists skills_pinned_slot_check;
alter table skills add constraint skills_pinned_slot_check check (pinned_slot between 1 and 6);

create table if not exists speaky_sessions (
  id varchar(36) primary key, business_id varchar(36) not null references businesses(id) on delete cascade,
  person_id varchar(36), owner_lang varchar(10) default 'hi', customer_lang varchar(10) default '',
  mode varchar(10) default 'app', state varchar(30) default 'WELCOME', basket_json jsonb default '[]'::jsonb,
  context_json jsonb default '{}'::jsonb, started_at timestamptz default now(), ended_at timestamptz,
  outcome varchar(20), document_id varchar(36));
create index if not exists ix_speaky_sessions_business on speaky_sessions(business_id);

create table if not exists speaky_turns (
  id varchar(36) primary key, business_id varchar(36) not null references businesses(id) on delete cascade,
  session_id varchar(36) not null references speaky_sessions(id) on delete cascade,
  speaker varchar(10) default 'customer', text_original text default '', lang varchar(10) default '',
  text_owner_lang text default '', text_customer_lang text default '', intents_json jsonb default '[]'::jsonb,
  facts_json jsonb default '[]'::jsonb, owner_question_json jsonb, owner_answer_json jsonb,
  latency_ms_json jsonb default '{}'::jsonb, created_at timestamptz default now());
create index if not exists ix_speaky_turns_session on speaky_turns(session_id);

do $$
declare t text;
begin
  foreach t in array array['speaky_sessions','speaky_turns'] loop
    execute format('alter table %I enable row level security', t);
    execute format('drop policy if exists own_rows on %I', t);
    execute format('create policy own_rows on %I for all using (public.owns_business(business_id)) '
                   'with check (public.owns_business(business_id))', t);
  end loop;
end $$;
-- Turns not linked to a bill are deleted after 30 days by the backend at startup.
