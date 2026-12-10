"""The SpeakBook tables (PRD "Data model and API"): the eight original ones, sheets,
sheet_rows, config_changes and tasks for the configurable platform, and voice_sessions.

Supabase Postgres is the database in dev and prod; SQLite is used only by the pytest harness
(APP_ENV=test). Ids are UUID strings and list columns are JSON (jsonb on Postgres).
backend/supabase/schema.sql is the same schema with Row Level Security for direct Supabase
access. New tables and new columns are added at startup (db.create_all + db.sync_columns).
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import (JSON, CheckConstraint, DateTime, Float, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint, text)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.clock import now_ist
from app.db import Base

Json = JSON().with_variant(JSONB(), "postgresql")


def _id() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return now_ist()


class Business(Base):
    __tablename__ = "businesses"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    owner_id: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    persona: Mapped[str] = mapped_column(String(40), default="custom")
    languages: Mapped[list] = mapped_column(Json, default=list)  # primary first
    owner_name: Mapped[str] = mapped_column(String(120), default="")
    city: Mapped[str] = mapped_column(String(120), default="")
    district: Mapped[str] = mapped_column(String(120), default="")
    state: Mapped[str] = mapped_column(String(120), default="")
    phone: Mapped[str] = mapped_column(String(20), default="")
    upi_id: Mapped[str] = mapped_column(String(120), default="")
    profile_json: Mapped[dict] = mapped_column(Json, default=dict)
    briefing_time: Mapped[str] = mapped_column(String(5), default="08:00")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Register(Base):
    __tablename__ = "registers"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    key: Mapped[str] = mapped_column(String(60))
    # ledger | money | quantity | attendance | measure | order | collection
    kind: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(120))
    fields_json: Mapped[dict] = mapped_column(Json, default=dict)  # full register spec
    settings_json: Mapped[dict] = mapped_column(Json, default=dict)  # rate, wage, prices…
    position: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Person(Base):
    __tablename__ = "people"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    aliases: Mapped[list] = mapped_column(Json, default=list)
    phone: Mapped[str] = mapped_column(String(20), default="")
    whatsapp: Mapped[str] = mapped_column(String(20), default="")
    preferred_language: Mapped[str] = mapped_column(String(10), default="")
    # customer | supplier | worker | farmer | client ("" = customer). Set when a purchase bill
    # names a supplier, attendance names a worker, a collection names a farmer.
    role: Mapped[str | None] = mapped_column(String(20), nullable=True, default="")
    # Udhaar limit (C12): a new credit entry past it shows a warning on the card; never blocks. None = no limit.
    credit_limit: Mapped[float | None] = mapped_column(Float, nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Entry(Base):
    __tablename__ = "entries"
    __table_args__ = (Index("ix_entries_biz_reg_time", "business_id", "register_id", "occurred_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    register_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("registers.id", ondelete="CASCADE"), index=True
    )
    person_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("people.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # PLAN U1 (additive, nullable): the site an entry belongs to (contractor labour, expenses, client
    # payments roll up per site), and the order or document it settles (an advance on an order).
    site_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    ref_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    values_json: Mapped[dict] = mapped_column(Json, default=dict)
    amount: Mapped[float] = mapped_column(Float, default=0.0)  # money value of the entry
    delta: Mapped[float] = mapped_column(Float, default=0.0)  # signed effect on person balance
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    source: Mapped[str] = mapped_column(String(20), default="voice")  # voice|bubble|import|skill|app
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    created_by: Mapped[str] = mapped_column(String(64), default="")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Skill(Base):
    __tablename__ = "skills"
    # One skill per bubble slot per business (same rule as supabase/schema.sql), so the tests
    # catch any code that lets two skills share a slot, even for a moment.
    __table_args__ = (Index("ux_skills_pin", "business_id", "pinned_slot", unique=True,
                            postgresql_where=text("pinned_slot IS NOT NULL"),
                            sqlite_where=text("pinned_slot IS NOT NULL")),
                      CheckConstraint("pinned_slot BETWEEN 1 AND 6", name="skills_pinned_slot_check"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), nullable=True, index=True
    )
    key: Mapped[str] = mapped_column(String(60), default="")
    name: Mapped[str] = mapped_column(String(80))
    icon: Mapped[str] = mapped_column(String(40), default="bolt")
    triggers: Mapped[list] = mapped_column(Json, default=list)
    recipe_json: Mapped[dict] = mapped_column(Json, default=dict)
    pinned_slot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Built-in skills that can't be unpinned or deleted (Speaky, always bubble slot 1).
    is_system: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    session_id: Mapped[str] = mapped_column(String(64), index=True)
    turn_json: Mapped[dict] = mapped_column(Json, default=dict)
    context_json: Mapped[dict] = mapped_column(Json, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    type: Mapped[str] = mapped_column(String(20))  # bill|statement|labour_bill|slip|export
    person_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    period: Mapped[str] = mapped_column(String(40), default="")
    storage_path: Mapped[str] = mapped_column(String(300), default="")
    total: Mapped[float] = mapped_column(Float, default=0.0)
    data_json: Mapped[dict] = mapped_column(Json, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    # Bill agent (finale): quotation | draft | final | cancelled. Legacy rows have NULL = final.
    status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    kind: Mapped[str | None] = mapped_column(String(30), nullable=True)  # sale_bill | tailor_bill | labour_bill ...
    version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    parent_id: Mapped[str | None] = mapped_column(String(36), nullable=True)  # quotation -> bill, or previous version
    lines_json: Mapped[list | None] = mapped_column(Json, nullable=True)
    discount: Mapped[float | None] = mapped_column(Float, nullable=True)
    advance: Mapped[float | None] = mapped_column(Float, nullable=True)
    paid: Mapped[float | None] = mapped_column(Float, nullable=True)
    due: Mapped[float | None] = mapped_column(Float, nullable=True)
    site_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    booked_batch: Mapped[str | None] = mapped_column(String(20), nullable=True)  # entries made at finalize
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Sheet(Base):
    """A configurable, Excel-like data sheet (PRD "Dynamic business data sheets").

    source: register (a view over a voice register's entries) | people | table (sheet_rows)."""
    __tablename__ = "sheets"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    key: Mapped[str] = mapped_column(String(60))
    title: Mapped[dict] = mapped_column(Json, default=dict)  # {"en":..,"hi":..}
    icon: Mapped[str] = mapped_column(String(40), default="table_chart")
    module: Mapped[str] = mapped_column(String(40), default="custom")
    source: Mapped[str] = mapped_column(String(20), default="table")
    register_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    columns_json: Mapped[list] = mapped_column(Json, default=list)
    origin: Mapped[str] = mapped_column(String(20), default="template")  # template|register|ai|owner
    position: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class SheetRow(Base):
    __tablename__ = "sheet_rows"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    sheet_id: Mapped[str] = mapped_column(String(36), ForeignKey("sheets.id", ondelete="CASCADE"), index=True)
    values_json: Mapped[dict] = mapped_column(Json, default=dict)
    source: Mapped[str] = mapped_column(String(20), default="app")  # app|voice|document|invoice|image|agent
    created_by: Mapped[str] = mapped_column(String(64), default="")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ConfigChange(Base):
    """A proposed change to the business configuration. Nothing is applied until the owner
    approves it and it passes validation again at apply time."""
    __tablename__ = "config_changes"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    agent: Mapped[str] = mapped_column(String(40), default="configuration")
    kind: Mapped[str] = mapped_column(String(30))  # see agents/configuration.py CHANGE_KINDS
    payload_json: Mapped[dict] = mapped_column(Json, default=dict)
    reason: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|applied|rejected
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Task(Base):
    """An action from an approved recommendation (Action & Automation Agent)."""
    __tablename__ = "tasks"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(200))
    detail: Mapped[str] = mapped_column(Text, default="")
    action: Mapped[str] = mapped_column(String(40), default="manual")  # see agents/actions.py POLICY
    payload_json: Mapped[dict] = mapped_column(Json, default=dict)
    insight_key: Mapped[str] = mapped_column(String(120), default="")
    status: Mapped[str] = mapped_column(String(20), default="proposed")  # proposed|approved|done|dismissed
    result_json: Mapped[dict] = mapped_column(Json, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Import(Base):
    __tablename__ = "imports"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    image_path: Mapped[str] = mapped_column(String(300), default="")
    rows_json: Mapped[list] = mapped_column(Json, default=list)
    status: Mapped[str] = mapped_column(String(20), default="review")  # review|imported|discarded
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class VoiceSession(Base):
    """A voice session's short-lived state (pending confirmation or follow-up, last answers),
    so any worker or replica can continue a conversation (gap G1). Expires after
    SESSION_TTL_SECONDS; never holds screen text beyond the turn that used it."""
    __tablename__ = "voice_sessions"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    data_json: Mapped[dict] = mapped_column(Json, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)


# ── Finale: catalog + stock ledger, purchases, sites, insights, schemes, Paisa ─────────────
class RateLimitHit(Base):
    """AI requests per (hashed bearer token, minute) when RATE_LIMIT_STORE=db (PLAN F14, D46): one count
    shared by every worker and replica. No user content; old minutes are deleted as they pass."""
    __tablename__ = "rate_limit_hits"
    key: Mapped[str] = mapped_column(String(16), primary_key=True)
    minute: Mapped[int] = mapped_column(Integer, primary_key=True)  # Unix time // 60
    hits: Mapped[int] = mapped_column(Integer, default=0)


class NumberSeries(Base):
    """Next document number per (business, series, financial year) (PLAN U5). Taken with one atomic
    UPDATE … RETURNING, so two bills made at the same moment never share a number and a deleted
    document never gives its number back. fy = "" when the business does not reset numbers yearly."""
    __tablename__ = "number_series"
    __table_args__ = (UniqueConstraint("business_id", "series", "fy", name="uq_number_series"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    series: Mapped[str] = mapped_column(String(10))
    fy: Mapped[str] = mapped_column(String(5), default="")
    next_no: Mapped[int] = mapped_column(Integer, default=1)


class Site(Base):
    """A contractor's work site (Kothrud, Baner...). Stock, labour and expenses can belong to one."""
    __tablename__ = "sites"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    aliases: Mapped[list] = mapped_column(Json, default=list)
    client_person_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | done
    budget: Mapped[float | None] = mapped_column(Float, nullable=True)  # U4: what the owner plans to spend
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Item(Base):
    """One thing the business keeps in stock (catalog). Quantities live in stock_movements."""
    __tablename__ = "items"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    site_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    register_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    name: Mapped[str] = mapped_column(String(120))
    key: Mapped[str] = mapped_column(String(120), default="")  # lower-case name, the match key
    aliases: Mapped[list] = mapped_column(Json, default=list)
    unit: Mapped[str] = mapped_column(String(20), default="")
    sell_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_buy_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    min_qty: Mapped[float | None] = mapped_column(Float, nullable=True)  # set by voice; else learned
    category: Mapped[str] = mapped_column(String(60), default="")
    hsn: Mapped[str | None] = mapped_column(String(8), nullable=True)  # GST bills (U5, opt-in)
    active: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class StockMovement(Base):
    """Signed stock change. Every movement is linked to the entry that caused it (entry_id), so
    Undo of that entry (soft delete) takes the movement out of every stock figure."""
    __tablename__ = "stock_movements"
    __table_args__ = (Index("ix_moves_biz_item", "business_id", "item_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    item_id: Mapped[str] = mapped_column(String(36), ForeignKey("items.id", ondelete="CASCADE"), index=True)
    site_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    qty: Mapped[float] = mapped_column(Float, default=0.0)  # signed
    set_to: Mapped[float | None] = mapped_column(Float, nullable=True)  # adjust: counted level
    type: Mapped[str] = mapped_column(String(10), default="in")  # in | out | adjust
    source: Mapped[str] = mapped_column(String(20), default="manual")  # purchase|sale|usage|document|manual
    source_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    entry_id: Mapped[str | None] = mapped_column(String(36), nullable=True, unique=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    created_by: Mapped[str] = mapped_column(String(64), default="")
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Purchase(Base):
    __tablename__ = "purchases"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    supplier_person_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    site_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    bill_no: Mapped[str] = mapped_column(String(60), default="")
    bill_date: Mapped[str] = mapped_column(String(10), default="")  # YYYY-MM-DD
    total_computed: Mapped[float] = mapped_column(Float, default=0.0)
    total_on_bill: Mapped[float | None] = mapped_column(Float, nullable=True)
    paid_amount: Mapped[float] = mapped_column(Float, default=0.0)
    image_path: Mapped[str] = mapped_column(String(300), default="")
    image_hash: Mapped[str] = mapped_column(String(64), default="", index=True)
    status: Mapped[str] = mapped_column(String(20), default="confirmed")  # confirmed | undone
    batch: Mapped[str] = mapped_column(String(20), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class PurchaseLine(Base):
    __tablename__ = "purchase_lines"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    purchase_id: Mapped[str] = mapped_column(String(36), ForeignKey("purchases.id", ondelete="CASCADE"), index=True)
    business_id: Mapped[str] = mapped_column(String(36), index=True)
    item_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    raw_text: Mapped[str] = mapped_column(String(200), default="")
    qty: Mapped[float] = mapped_column(Float, default=0.0)
    unit: Mapped[str] = mapped_column(String(20), default="")
    rate: Mapped[float] = mapped_column(Float, default=0.0)
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    confidence: Mapped[float] = mapped_column(Float, default=1.0)


class Scan(Base):
    """An uploaded bill photo / screenshot / PDF and what was read from it. The file is deleted
    after SCAN_RETENTION_DAYS unless the owner saved the result (kept = 1)."""
    __tablename__ = "scans"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    storage_path: Mapped[str] = mapped_column(String(300), default="")
    mime: Mapped[str] = mapped_column(String(60), default="")
    image_hash: Mapped[str] = mapped_column(String(64), default="", index=True)
    source: Mapped[str] = mapped_column(String(20), default="upload")  # upload | share | bubble
    doc_type: Mapped[str] = mapped_column(String(30), default="")
    extraction_json: Mapped[dict] = mapped_column(Json, default=dict)
    kept: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Insight(Base):
    """A Home card: facts picked by rules in code, sentence per language (numbers from code)."""
    __tablename__ = "insights"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    type: Mapped[str] = mapped_column(String(40))
    priority: Mapped[int] = mapped_column(Integer, default=50)
    facts_json: Mapped[dict] = mapped_column(Json, default=dict)
    text_by_language_json: Mapped[dict] = mapped_column(Json, default=dict)
    action: Mapped[dict] = mapped_column(Json, default=dict)
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Scheme(Base):
    """A government scheme record, entered only from official sources (source_url)."""
    __tablename__ = "schemes"
    id: Mapped[str] = mapped_column(String(60), primary_key=True)  # stable slug, e.g. "pm-vishwakarma"
    name: Mapped[dict] = mapped_column(Json, default=dict)  # {"en", "hi", "mr"}
    ministry: Mapped[str] = mapped_column(String(200), default="")
    official_url: Mapped[str] = mapped_column(String(300), default="")
    business_types: Mapped[list] = mapped_column(Json, default=list)
    states: Mapped[list] = mapped_column(Json, default=list)  # [] = all India
    who_can_apply: Mapped[dict] = mapped_column(Json, default=dict)  # {"en": [...], "hi": [...]}
    benefit: Mapped[dict] = mapped_column(Json, default=dict)
    documents: Mapped[dict] = mapped_column(Json, default=dict)
    how_to_apply: Mapped[dict] = mapped_column(Json, default=dict)
    eligibility_json: Mapped[dict] = mapped_column(Json, default=dict)  # machine checks: min_age, max_age...
    source_url: Mapped[str] = mapped_column(String(300), default="")
    last_verified_at: Mapped[str] = mapped_column(String(10), default="")  # YYYY-MM-DD
    verified: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class SchemeUpdate(Base):
    __tablename__ = "scheme_updates"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    scheme_id: Mapped[str | None] = mapped_column(String(60), nullable=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    summary_json: Mapped[dict] = mapped_column(Json, default=dict)
    business_types: Mapped[list] = mapped_column(Json, default=list)
    source_url: Mapped[str] = mapped_column(String(300), default="")
    content_hash: Mapped[str] = mapped_column(String(64), default="", index=True)
    found_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class BusinessSchemeStatus(Base):
    __tablename__ = "business_scheme_status"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    scheme_id: Mapped[str] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(20), default="seen")  # seen | saved | applied
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class PaymentInbox(Base):
    """A payment-received alert read (opt-in) from a UPI / bank app notification."""
    __tablename__ = "payment_inbox"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    source_app: Mapped[str] = mapped_column(String(80), default="")
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    payer_name: Mapped[str] = mapped_column(String(120), default="")
    raw_text: Mapped[str] = mapped_column(String(300), default="")
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    matched_person_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="new")  # new | suggested | applied | ignored
    entry_batch: Mapped[str] = mapped_column(String(20), default="")
    fingerprint: Mapped[str] = mapped_column(String(64), default="", index=True)


class Reminder(Base):
    __tablename__ = "reminders"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    person_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    schedule: Mapped[str] = mapped_column(String(40), default="")  # "weekly:0@10:00" | "daily@09:00" | "monthly:1@10:00"
    template: Mapped[str] = mapped_column(String(40), default="payment")
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    active: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(30), default="info")  # scheme | reminder | payment | stock
    title: Mapped[str] = mapped_column(String(200), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    link: Mapped[str] = mapped_column(String(300), default="")  # app route, e.g. /schemes?id=...
    data_json: Mapped[dict] = mapped_column(Json, default=dict)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


# ── Speaky: the AI counter assistant that speaks the customer's language ──────────────────
class SpeakySession(Base):
    """One counter conversation. The backend owns the state machine (services/speaky.py); the
    phone mirrors it. Basket prices and totals always come from the catalog + calc."""
    __tablename__ = "speaky_sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    person_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    owner_lang: Mapped[str] = mapped_column(String(10), default="hi")
    customer_lang: Mapped[str] = mapped_column(String(10), default="")
    mode: Mapped[str] = mapped_column(String(10), default="app")  # bubble | app | counter
    state: Mapped[str] = mapped_column(String(30), default="WELCOME")
    basket_json: Mapped[list] = mapped_column(Json, default=list)
    # Pending owner question, offered substitute, agreed payment split, customer name...
    context_json: Mapped[dict] = mapped_column(Json, default=dict)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    outcome: Mapped[str | None] = mapped_column(String(20), nullable=True)  # bill | cancelled
    document_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class SpeakyTurn(Base):
    """What was said in a Speaky session (deleted after SPEAKY_RETENTION_DAYS unless the session
    ended in a bill). Never written to logs."""
    __tablename__ = "speaky_turns"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("speaky_sessions.id", ondelete="CASCADE"), index=True
    )
    speaker: Mapped[str] = mapped_column(String(10), default="customer")  # customer | owner | ai
    text_original: Mapped[str] = mapped_column(Text, default="")
    lang: Mapped[str] = mapped_column(String(10), default="")
    text_owner_lang: Mapped[str] = mapped_column(Text, default="")
    text_customer_lang: Mapped[str] = mapped_column(Text, default="")
    intents_json: Mapped[list] = mapped_column(Json, default=list)
    facts_json: Mapped[list] = mapped_column(Json, default=list)
    owner_question_json: Mapped[dict | None] = mapped_column(Json, nullable=True)
    owner_answer_json: Mapped[dict | None] = mapped_column(Json, nullable=True)
    latency_ms_json: Mapped[dict] = mapped_column(Json, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
