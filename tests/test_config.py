"""U1 (PLAN M7): the business configuration resolver and GET /v1/config.

Every type resolves; capabilities equal what /v1/capabilities has always said (the U0 snapshots
prove that for the six baseline types); a module the owner turns on adds its capabilities with no
code change; every term resolves in all 23 languages (D44) and the ones still falling back are
reported; the restaurant preset works from data alone."""

import json
import uuid

import pytest

from tests.test_flows import onboard, say

pytestmark = pytest.mark.asyncio

ALL_TYPES = ("kirana", "tailor", "contractor", "dairy", "salon", "tuition", "medical", "household", "restaurant",
             "custom")


def new_auth():
    return {"Authorization": f"Bearer dev:{uuid.uuid4()}"}


async def config(client, auth, lang=""):
    r = await client.get("/v1/config", params={"lang": lang} if lang else None, headers=auth)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("persona", ALL_TYPES)
async def test_every_type_resolves(client, auth, persona):
    await onboard(client, auth, business_type=persona)
    cfg = await config(client, auth)
    cap = (await client.get("/v1/capabilities", headers=auth)).json()
    assert cfg["persona"] == persona and len(cfg["version"]) == 12
    assert cfg["capabilities"] == cap["capabilities"]  # one source of truth
    assert len(cfg["nav"]) == 5 and cfg["nav"][2] == "mic"
    assert cfg["nav"][3] == ((cap.get("business_tab") or {}).get("key") or "registers")
    assert cfg["terms"] and all(v for v in cfg["terms"].values())
    assert cfg["untranslated"] == []  # hi is the onboarding language: everything is written
    assert (await config(client, auth))["version"] == cfg["version"]  # stable


@pytest.mark.parametrize("persona", ("kirana", "tailor", "contractor", "dairy", "restaurant"))
async def test_every_term_in_all_23_languages(client, auth, persona):
    """D44: no empty label in any language; what is not translated yet is listed, never hidden."""
    from app.services.lang import all_packs

    await onboard(client, auth, business_type=persona)
    for code in [p["code"] for p in all_packs()]:
        cfg = await config(client, auth, code)
        assert cfg["language"] == code
        assert all(isinstance(v, str) and v.strip() for v in cfg["terms"].values()), code
        assert all(r["label"] for r in cfg["people_roles"]), code
        if code in ("hi", "mr", "en"):
            assert cfg["untranslated"] == [], code
        else:
            assert set(cfg["untranslated"]) <= set(cfg["terms"]), code
    r = await client.get("/v1/config", params={"lang": "xx"}, headers=auth)
    assert r.status_code == 422


async def test_language_pack_fills_a_language(client, auth, tmp_path, monkeypatch):
    """A reviewed pack turns a fallback into the owner's own language, with no code change."""
    from app.services import config as cfgsvc

    (tmp_path / "ta.json").write_text(json.dumps({"status": "draft", "strings": {
        "Customer": "வாடிக்கையாளர்", "Stock": "சரக்கு"}}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(cfgsvc, "LANG_DIR", tmp_path)
    cfgsvc.language_pack.cache_clear()
    try:
        await onboard(client, auth, business_type="kirana", languages=["ta"])
        cfg = await config(client, auth)
        assert cfg["language"] == "ta"
        assert cfg["terms"]["word.customer"] == "வாடிக்கையாளர்"
        assert cfg["business_tab"]["title"] == "சரக்கு"
        assert "word.customer" not in cfg["untranslated"] and "business_tab" not in cfg["untranslated"]
        assert "word.supplier" in cfg["untranslated"]  # not in the pack: falls back, and says so
    finally:
        cfgsvc.language_pack.cache_clear()


async def test_owner_enabled_module_adds_capabilities(client, auth):
    """Multi-category business: a contractor who also books appointments. Owner approval first."""
    await onboard(client, auth, business_type="contractor")
    before = await config(client, auth)
    assert not before["capabilities"]["appointments"]
    r = await client.post("/v1/config/propose", json={"change": {"kind": "enable_module", "module": "appointments"}},
                          headers=auth)
    assert r.status_code == 200, r.text
    ch = r.json()["suggestions"][0]
    assert ch["status"] == "pending" and ch["kind"] == "enable_module"
    assert not (await config(client, auth))["capabilities"]["appointments"]  # nothing until approved
    r = await client.post(f"/v1/config/changes/{ch['id']}/apply", headers=auth)
    assert r.status_code == 200, r.text
    after = await config(client, auth)
    assert after["capabilities"]["appointments"] and after["version"] != before["version"]
    assert "appointments" in [m["key"] for m in after["modules"]]
    assert (await client.get("/v1/capabilities", headers=auth)).json()["capabilities"]["appointments"]
    # Asking again for a module that is on, or for one that does not exist, is refused.
    for module in ("appointments", "spaceships"):
        r = await client.post("/v1/config/propose", json={"change": {"kind": "enable_module", "module": module}},
                              headers=auth)
        assert r.status_code == 422


async def test_restaurant_preset_from_data_only(client, auth):
    r = await client.post("/v1/onboard/parse", json={"field": "business", "text": "Main ek dhaba chalata hoon"},
                          headers=auth)
    assert r.json()["business_type"] == "restaurant"
    types = [t["key"] for t in (await client.get("/v1/business-types")).json()["types"]]
    assert "restaurant" in types and types[-1] == "custom"
    await onboard(client, auth, business_type="restaurant", languages=["en"])
    cfg = await config(client, auth)
    caps = cfg["capabilities"]
    assert caps["stock"] and caps["purchase_scan"] and not caps["sale_deducts_stock"]  # dishes are not stock
    assert cfg["business_tab"]["title"] == "Kitchen stock" and cfg["nav"][3] == "stock"
    assert cfg["terms"]["word.inventory"] == "Raw material"
    assert [r["key"] for r in cfg["people_roles"]] == ["supplier", "customer"]
    await say(client, auth, "10 kilo pyaaz aaya", {"id": ""})
    stock = (await client.get("/v1/stock", headers=auth)).json()["items"]
    assert any(i["key"] == "pyaaz" and i["qty"] == 10 for i in stock), stock


async def test_config_is_per_business(client):
    a, b = new_auth(), new_auth()
    await onboard(client, a, business_type="dairy")
    await onboard(client, b, business_type="tailor")
    assert (await config(client, a))["persona"] == "dairy"
    assert (await config(client, b))["persona"] == "tailor"


async def test_people_contact_types(client, auth):
    """Workers, farmers, clients and buyers are people in the books, not users (D42)."""
    await onboard(client, auth, business_type="dairy", languages=["en"])
    await say(client, auth, "Ramesh 500 udhaar", {"id": ""})
    people = (await client.get("/v1/people", headers=auth)).json()["people"]
    pid = people[0]["id"]
    r = await client.put(f"/v1/people/{pid}", json={"role": "farmer"}, headers=auth)
    assert r.status_code == 200 and r.json()["role"] == "farmer"
    r = await client.put(f"/v1/people/{pid}", json={"role": "manager"}, headers=auth)
    assert r.status_code == 422
    r = await client.put(f"/v1/people/{pid}", json={"role": "farmer"}, headers=new_auth())
    assert r.status_code in (403, 404)  # another owner cannot touch it


async def test_entry_site_and_ref_columns_exist():
    """Additive U1 columns: created on new databases, added by db.sync_columns on old ones."""
    from app.models import Entry

    cols = Entry.__table__.columns
    assert cols["site_id"].nullable and cols["ref_id"].nullable


@pytest.mark.parametrize("persona", ALL_TYPES)
async def test_language_packs_cover_every_term(client, auth, persona):
    """Whatever a business shows, the pack builder translates it (D44): no term is left out."""
    from app.services import config as cfgsvc

    await onboard(client, auth, business_type=persona, languages=["en"])
    terms = (await config(client, auth))["terms"]
    assert set(terms.values()) <= set(cfgsvc.source_strings())


async def test_schemes_match_type_or_enabled_module(client, auth):
    """K11: a kirana that also stitches (tailoring module) is shown the tailor scheme (PM Vishwakarma)."""
    await onboard(client, auth, business_type="kirana", languages=["en"])

    async def mine():
        return {s["id"] for s in (await client.get("/v1/schemes", params={"filter": "mine"}, headers=auth)).json()["schemes"]}

    assert "pm-vishwakarma" not in await mine()
    r = await client.post("/v1/config/propose", json={"change": {"kind": "enable_module", "module": "tailoring"}},
                          headers=auth)
    await client.post(f"/v1/config/changes/{r.json()['suggestions'][0]['id']}/apply", headers=auth)
    assert "pm-vishwakarma" in await mine()
    assert (await config(client, auth))["capabilities"]["orders_with_measurements"]


@pytest.mark.parametrize("persona,entry,galla", [("kirana", "cart", True), ("dairy", "voice", False),
                                                  ("tailor", "voice", False), ("contractor", "voice", False),
                                                  ("restaurant", "voice", True), ("salon", "voice", True)])
async def test_screen_switches_come_from_config(client, auth, persona, entry, galla):
    """U2: New bill (cart vs voice) and the galla section follow config, not persona names."""
    await onboard(client, auth, business_type=persona)
    cfg = await config(client, auth)
    assert cfg["billing"]["entry"] == entry and cfg["money"]["galla"] is galla


@pytest.mark.parametrize("persona", ("kirana", "tailor", "contractor", "dairy", "salon"))
async def test_home_order_from_preset(client, auth, persona):
    """U2: Home is an ordered section list; Kirana keeps today's order, trades show their registers first."""
    from app.services.config import HOME_SECTIONS

    await onboard(client, auth, business_type=persona)
    home = (await config(client, auth))["home"]
    assert sorted(home) == sorted(HOME_SECTIONS)  # nothing lost
    if persona in ("kirana", "salon"):
        assert home == list(HOME_SECTIONS)
    else:
        assert home[:4] == ["shop", "trade", "books", "khata_split"]


async def test_trade_widgets_on_home(client, auth):
    """U2: dairy sees today's milk by shift; tailor sees orders due today and late; kirana sees none."""
    import datetime as dt

    from app.core.clock import now_ist

    await onboard(client, auth, business_type="kirana", languages=["en"])
    assert (await client.get("/v1/home", headers=auth)).json()["trade"] == []

    await onboard(client, auth, business_type="dairy", languages=["en"])
    s = {"id": ""}
    await say(client, auth, "Ramesh 12 litre fat 4.2", s)
    await say(client, auth, "Suresh shaam 8 litre", s)
    trade = (await client.get("/v1/home", headers=auth)).json()["trade"]
    milk = next(w for w in trade if w["key"] == "milk_shift")
    assert [l["value"] for l in milk["lines"]] == ["12 L · 1", "8 L · 1"]

    tailor = await onboard(client, auth, business_type="tailor", languages=["en"])
    today = now_ist().date()
    yesterday = today - dt.timedelta(days=1)
    from app.db import session_scope
    from sqlalchemy import select

    from app.models import Entry, Register

    async with session_scope() as db:
        reg = (await db.execute(select(Register).where(Register.business_id == tailor["id"],
                                                       Register.kind == "order"))).scalar_one()
        for item, due in (("blouse", today.isoformat()), ("kurti", yesterday.isoformat()), ("suit", "")):
            db.add(Entry(business_id=tailor["id"], register_id=reg.id, values_json={"item": item, "qty": 1, "due": due,
                                                                             "status": "pending"}))
        await db.commit()
    trade = (await client.get("/v1/home", headers=auth)).json()["trade"]
    orders = next(w for w in trade if w["key"] == "orders_due")
    assert [(l["value"], l["tone"]) for l in orders["lines"]] == [("1 · blouse", "neutral"), ("1 · kurti", "alert")]


async def test_site_named_in_a_sentence_is_stored_on_the_entry(client, auth):
    """U4: 'Aaj Kothrud pe 12 mazdoor aaye' → the labour entry carries site_id (indexed column);
    a site id of another business is never stored (rule 2)."""
    from sqlalchemy import select

    from app.db import session_scope
    from app.models import Entry, Site

    other = new_auth()
    await onboard(client, other, business_type="contractor")
    r = await client.post("/v1/sites", json={"name": "Baner"}, headers=other)
    foreign_site = r.json()["id"]

    biz = await onboard(client, auth, business_type="contractor")
    await say(client, auth, "Aaj Kothrud pe 12 mazdoor aaye", {"id": ""})
    async with session_scope() as db:
        rows = (await db.execute(select(Entry).where(Entry.business_id == biz["id"]))).scalars().all()
        site = (await db.execute(select(Site).where(Site.business_id == biz["id"]))).scalar_one()
        assert site.name.lower() == "kothrud"
        assert rows and all(e.site_id == site.id for e in rows)

    r = await client.post("/v1/entries", json={"entries": [{"register_key": "expenses", "amount": 300,
                                                               "values": {"site_id": foreign_site}}]},
                          headers=auth)
    assert r.status_code == 200, r.text
    async with session_scope() as db:
        rows = (await db.execute(select(Entry).where(Entry.business_id == biz["id"], Entry.amount == 300))).scalars().all()
        assert rows and all(e.site_id is None and "site_id" not in (e.values_json or {}) for e in rows)


async def test_site_summary_by_voice(client, auth):
    """U4: 'Kothrud ka hisaab' sums only Kothrud's entries (labour days, spending), from calc."""
    await onboard(client, auth, business_type="contractor", languages=["en"])
    s = {"id": ""}
    await say(client, auth, "Aaj Kothrud pe 12 mazdoor aaye", s)
    await say(client, auth, "Aaj Baner pe 5 mazdoor aaye", s)
    out = await say(client, auth, "Kothrud ka hisaab", s)
    assert out["intent"] == "site_summary", out
    lines = {l["label"]: l["value"] for l in out["card"]["lines"]}
    assert lines["Labour days"] == "12" and "Kothrud" in out["speak_text"]
    out = await say(client, auth, "Baner ka hisaab", s)
    assert {l["label"]: l["value"] for l in out["card"]["lines"]}["Labour days"] == "5"


async def test_onboarding_with_optional_modules(client, auth):
    """U2: the owner turns on an optional module at setup; its capability is on from the start."""
    types = {t["key"]: t for t in (await client.get("/v1/business-types")).json()["types"]}
    assert [m["key"] for m in types["tailor"]["optional_modules"]] == ["expenses", "staff"]
    assert all(m["title"]["en"] for t in types.values() for m in t["optional_modules"])
    await onboard(client, auth, business_type="tailor", modules=["staff", "nonsense"])
    cfg = await config(client, auth)
    keys = [m["key"] for m in cfg["modules"]]
    assert "staff" in keys and "nonsense" not in keys and "tailoring" in keys
    assert cfg["capabilities"]["labour_attendance"]
    await onboard(client, auth, business_type="tailor")
    assert not (await config(client, auth))["capabilities"]["labour_attendance"]  # default unchanged


async def test_tailor_order_status_by_voice(client, auth):
    """U4: 'Rahul ka shirt ready hai' → ready; 'Rahul ka shirt de diya' → delivered; nothing left open."""
    from sqlalchemy import select

    from app.db import session_scope
    from app.models import Entry, Register

    biz = await onboard(client, auth, business_type="tailor", languages=["en"])
    s = {"id": ""}
    await say(client, auth, "Rahul ka shirt order Friday tak", s)

    async def status():
        async with session_scope() as db:
            reg = (await db.execute(select(Register).where(Register.business_id == biz["id"],
                                                           Register.kind == "order"))).scalar_one()
            rows = (await db.execute(select(Entry).where(Entry.register_id == reg.id))).scalars().all()
            return [(e.values_json or {}).get("status") for e in rows]

    assert await status() == ["pending"]
    out = await say(client, auth, "Rahul ka shirt ready hai", s)
    assert out["intent"] == "order_status" and "ready" in out["speak_text"], out
    assert await status() == ["ready"]
    out = await say(client, auth, "Rahul ka shirt de diya", s)
    assert out["intent"] == "order_status" and await status() == ["delivered"]
    out = await say(client, auth, "Rahul ka shirt de diya", s)
    assert out["intent"] == "order_status" and out["ok"] is False  # nothing open any more


async def test_ready_words_do_not_touch_kirana(client, auth):
    await onboard(client, auth, business_type="kirana")
    out = await say(client, auth, "Ramesh ka saman ready hai", {"id": ""})
    assert out["intent"] != "order_status"


async def test_feed_given_to_farmer_is_deducted_from_his_slip(client, auth):
    """Dairy: feed out of stock + booked against the farmer; his statement deducts it (not as 'paid')."""
    from app.services import calc

    await onboard(client, auth, business_type="dairy", languages=["en"])
    s = {"id": ""}
    await say(client, auth, "Ramesh 12 litre fat 4.2", s)  # ₹480 owed to Ramesh
    await say(client, auth, "Ramesh ko 2 bori dana diya 400 ka ek", s)
    people = {p["name"]: p for p in (await client.get("/v1/people", headers=auth)).json()["people"]}
    assert people["Ramesh"]["balance"] == -480 + 800  # we owed 480; feed worth 800 → Ramesh owes 320
    await say(client, auth, "Suresh 10 litre fat 4.2", s)  # ₹400 owed to Suresh
    await say(client, auth, "Suresh ko 1 bori dana diya 350", s)  # a total, not per bag
    people = {p["name"]: p for p in (await client.get("/v1/people", headers=auth)).json()["people"]}
    assert people["Suresh"]["balance"] == -400 + 350
    r = calc.milk_statement([], [], [{"amount": 800}])
    assert r.value == -800 and "800 feed" in r.working


async def test_contractor_home_shows_sites_today_and_wages(client, auth):
    """U2: per-site labour + spending today; this week's wages once a daily wage is set."""
    await onboard(client, auth, business_type="contractor", languages=["en"])
    s = {"id": ""}
    await say(client, auth, "Aaj Kothrud pe 12 mazdoor aaye", s)
    await say(client, auth, "Aaj Baner pe 5 mazdoor aaye", s)
    trade = (await client.get("/v1/home", headers=auth)).json()["trade"]
    sites = next(w for w in trade if w["key"] == "sites_today")
    assert {l["label"].lower(): l["value"] for l in sites["lines"]} == {"kothrud": "12 labour", "baner": "5 labour"}
    assert not any(w["key"] == "labour_payable" for w in trade)  # no wage set yet: no ₹0 card
    reg = next(c for c in (await client.get("/v1/home", headers=auth)).json()["cards"] if c["key"] == "labour")
    await client.put(f"/v1/registers/{reg['id']}", json={"settings": {"wage": 600}}, headers=auth)
    trade = (await client.get("/v1/home", headers=auth)).json()["trade"]
    wages = next(w for w in trade if w["key"] == "labour_payable")
    assert wages["lines"][0]["value"] == "₹10,200" and wages["lines"][0]["label"] == "17 × ₹600"


async def test_dairy_milk_delivery_to_a_buyer(client, auth):
    """U4 dairy delivery: the buyer owes litres × rate (said, or his last rate); no rate → ask once;
    a farmer's milk ('ne … diya') is still a collection."""
    await onboard(client, auth, business_type="dairy", languages=["en"])
    s = {"id": ""}
    out = await say(client, auth, "Suresh ko 2 litre doodh diya", s)
    assert out["intent"] == "ask_rate", out  # first delivery, no rate said: ask, never guess
    out = await say(client, auth, "Suresh ko 2 litre doodh diya, 60 rupaye litre", s)
    assert out["intent"] == "milk_delivery" and "₹120" in out["speak_text"], out
    out = await say(client, auth, "Suresh ko 3 litre doodh diya", s)  # his last rate (60) from the books
    assert out["intent"] == "milk_delivery" and "₹180" in out["speak_text"], out
    out = await say(client, auth, "Mahesh ko 2 litre doodh diya 100 ka", s)  # a total → 50 a litre
    assert out["intent"] == "milk_delivery" and "₹100" in out["speak_text"], out
    out = await say(client, auth, "Ramesh ne 12 litre doodh diya", s)
    assert out["intent"] == "entries_saved"  # collected from a farmer, as before
    people = {p["name"]: p for p in (await client.get("/v1/people", headers=auth)).json()["people"]}
    assert people["Suresh"]["balance"] == 300 and people["Mahesh"]["balance"] == 100


async def test_labour_bill_deducts_advance_and_reads_well(client, auth):
    """Contractor: 2 days × 600 − 500 advance = 700 due; the message has no empty name."""
    await onboard(client, auth, business_type="contractor", languages=["en"])
    reg = next(c for c in (await client.get("/v1/home", headers=auth)).json()["cards"] if c["key"] == "labour")
    await client.put(f"/v1/registers/{reg['id']}", json={"settings": {"wage": 600}}, headers=auth)
    s = {"id": ""}
    for line in ("Ramesh aaj aaya", "Ramesh kal aaya tha", "Ramesh ko 500 advance diya"):
        await say(client, auth, line, s)
    out = await say(client, auth, "Ramesh ka labour bill", s)
    assert out["speak_text"].startswith("Labour bill ready") and "₹700" in out["speak_text"], out["speak_text"]


async def test_yesterday_work_is_dated_yesterday(client, auth):
    """'Kothrud pe kal 8 mazdoor aaye the' counts for yesterday, not today; 'kal aayenge' (tomorrow) is not
    moved; Marathi 'काल' is yesterday."""
    from app.services import rules

    assert rules.said_yesterday("Ramesh kal aaya tha") and rules.said_yesterday("काल 12 मजूर आले")
    assert rules.said_yesterday("12 workers came yesterday") and not rules.said_yesterday("Ramesh kal aayega")
    await onboard(client, auth, business_type="contractor", languages=["en"])
    s = {"id": ""}
    await say(client, auth, "Kothrud pe kal 8 mazdoor aaye the", s)
    await say(client, auth, "Aaj Kothrud pe 5 mazdoor aaye", s)
    trade = (await client.get("/v1/home", headers=auth)).json()["trade"]
    sites = next(w for w in trade if w["key"] == "sites_today")
    assert sites["lines"][0]["value"] == "5 labour"  # yesterday's 8 are not today's
    brief = (await client.get("/v1/briefing", headers=auth)).json()
    assert any("8" in l for l in brief["lines"]), brief  # yesterday's labour in the morning briefing


async def test_site_budget_vs_spent(client, auth):
    """U4: 'Kothrud ka budget 5 lakh'; the site summary shows spent / budget (%) and alerts when over."""
    await onboard(client, auth, business_type="contractor", languages=["en"])
    s = {"id": ""}
    await say(client, auth, "Aaj Kothrud pe 5 mazdoor aaye", s)
    out = await say(client, auth, "Kothrud ka budget 1000", s)
    assert out["intent"] == "site_budget" and "₹1,000" in out["speak_text"], out
    await say(client, auth, "Kothrud pe 600 kharcha", s)
    lines = {l["label"]: l for l in (await say(client, auth, "Kothrud ka hisaab", s))["card"]["lines"]}
    assert lines["Budget"]["value"] == "₹600 / ₹1,000 (60%)" and lines["Budget"]["tone"] == "neutral"
    await say(client, auth, "Kothrud pe 500 kharcha", s)
    lines = {l["label"]: l for l in (await say(client, auth, "Kothrud ka hisaab", s))["card"]["lines"]}
    assert lines["Budget"]["value"] == "₹1,100 / ₹1,000 (110%)" and lines["Budget"]["tone"] == "alert"
    site = (await client.get("/v1/sites", headers=auth)).json()["sites"][0]
    r = await client.put(f"/v1/sites/{site['id']}", json={"budget": 5000}, headers={"Authorization": "Bearer dev:00000000-0000-0000-0000-0000000b0d9e"})
    assert r.status_code in (403, 404)  # another owner cannot change it


async def test_dairy_shift_totals(client, auth):
    """U4 shift resolver: 'aaj subah kitna doodh aaya' counts the morning shift only."""
    await onboard(client, auth, business_type="dairy", languages=["en"])
    s = {"id": ""}
    await say(client, auth, "Ramesh subah 12 litre fat 4.2", s)
    await say(client, auth, "Suresh shaam 8 litre", s)
    out = await say(client, auth, "aaj subah kitna doodh aaya", s)
    assert out["intent"] == "totals" and "12 L" in out["card"]["value"] and "morning" in out["card"]["title"], out
    out = await say(client, auth, "aaj shaam kitna doodh aaya", s)
    assert "8 L" in out["card"]["value"], out
    out = await say(client, auth, "aaj kitna doodh aaya", s)
    assert "20 L" in out["card"]["value"], out


async def test_type_colours_come_from_the_server_and_match_the_app(client):
    """U2 (K10): onboarding colours come from /v1/business-types; the app's offline table must agree."""
    import re
    from pathlib import Path

    types = {t["key"]: t for t in (await client.get("/v1/business-types")).json()["types"]}
    # The app's table is only checked where the app sits next to the backend (the monorepo); the backend's
    # own CI checks out the backend alone, so there the server side is checked and the comparison skipped.
    theme = Path(__file__).resolve().parents[2] / "app" / "lib" / "theme" / "app_theme.dart"
    dart = theme.read_text(encoding="utf-8") if theme.is_file() else ""
    app_colors = {k: "#" + v[2:].upper() for k, v in re.findall(r"'(\w+)' => const Color\(0x([0-9A-Fa-f]{8})\)", dart)}
    for key, t in types.items():
        assert re.match(r"^#[0-9A-F]{6}$", t["color"]), key
        if key in app_colors:
            assert t["color"] == app_colors[key], key


async def test_buyer_monthly_milk_bill_lists_deliveries(client, auth, monkeypatch):
    """U5 dairy: the buyer's statement for the month lists each delivery as 'litres × rate'."""
    from app.services import documents

    monkeypatch.setattr(documents, "_WeasyHTML", None)
    await onboard(client, auth, business_type="dairy", languages=["en"])
    s = {"id": ""}
    await say(client, auth, "Suresh ko 2 litre doodh diya, 60 rupaye litre", s)
    await say(client, auth, "Suresh ko 3 litre doodh diya", s)
    people = [p["name"] for p in (await client.get("/v1/people", headers=auth)).json()["people"]]
    assert "Suresh" in people  # as the owner said it
    out = await say(client, auth, "Suresh ka is mahine ka bill", s)
    assert out["intent"] == "statement" and "₹300" in out["speak_text"], out
    doc_id = out["card"]["document_id"] if out.get("card") and out["card"].get("document_id") else \
        (await client.get("/v1/documents", headers=auth)).json()["documents"][0]["id"]
    html = (await client.get(f"/v1/documents/{doc_id}.pdf", headers=auth)).content.decode()
    assert "2 L × ₹60" in html and "3 L × ₹60" in html


async def test_tailor_picks_the_second_order(client, auth):
    """U4 order resolver: 'Rahul ka doosra order ready hai' → his second open order by date."""
    from sqlalchemy import select

    from app.db import session_scope
    from app.models import Entry, Register

    biz = await onboard(client, auth, business_type="tailor", languages=["en"])
    s = {"id": ""}
    await say(client, auth, "Rahul ka shirt order Friday tak", s)
    await say(client, auth, "Rahul ka blouse order Friday tak", s)
    out = await say(client, auth, "Rahul ka doosra order ready hai", s)
    assert out["intent"] == "order_status" and "blouse" in out["speak_text"], out
    out = await say(client, auth, "Rahul ka teesra order ready hai", s)
    assert out["ok"] is False  # he has no third open order
    async with session_scope() as db:
        reg = (await db.execute(select(Register).where(Register.business_id == biz["id"],
                                                       Register.kind == "order"))).scalar_one()
        st = {(e.values_json or {}).get("item"): (e.values_json or {}).get("status")
              for e in (await db.execute(select(Entry).where(Entry.register_id == reg.id))).scalars()}
    assert st == {"shirt": "pending", "blouse": "ready"}


async def test_worker_advance_and_material_issue(client, auth, monkeypatch):
    """U4 contractor (no-AI path): money given to a known worker is an advance the labour bill takes off
    his wages; material used / sent at a site leaves stock and shows in that site's summary; a payment
    to someone who is not a worker keeps today's behaviour."""
    await onboard(client, auth, business_type="contractor", languages=["en"])
    s = {"id": ""}
    await say(client, auth, "Ramesh mazdoor hai", s)
    await say(client, auth, "Aaj Kothrud pe Ramesh aaya", s)
    out = await say(client, auth, "Ramesh ko 2000 advance diya", s)
    assert out["intent"] == "entries_saved" and out["card"]["lines"][0]["label"] == "Ramesh · Advance (off wages)", out
    out = await say(client, auth, "Ramesh ko 500 rupaye payment kiya", s)
    assert out["card"]["lines"][0] == {"label": "Ramesh · Advance (off wages)", "value": "+₹500", "tone": "owed"}, out
    out = await say(client, auth, "Suresh ko 300 diye", s)  # not a worker: credit, as before
    assert "Advance" not in out["card"]["lines"][0]["label"]

    out = await say(client, auth, "Kothrud pe 10 bag cement lagaya", s)
    assert out["card"]["lines"][0]["value"].startswith("−10 bag"), out
    out = await say(client, auth, "Kothrud ka hisaab", s)
    assert {l["label"]: l["value"] for l in out["card"]["lines"]}["cement bag"] == "10", out

    out = await say(client, auth, "labour bill banao", s)
    assert out["intent"] == "document" and out["card"]["document_id"], out
    assert out["card"]["lines"][0]["label"].startswith("Ramesh"), out
    # the ₹2,500 advance comes off the wages, never below ₹0 (the rest stays on his account)
    assert out["card"]["due"] == max(round(out["card"]["gross"] - 2500, 2), 0), out["card"]


async def test_worker_advance_planner_tool(client, auth, monkeypatch):
    """U4 (AI path): the planner's worker_advance books only a number the owner said, and only for a
    known worker; otherwise it asks (never guesses who or how much). Which businesses see the tool
    is pinned by the planner snapshots (contractor yes, Kirana's prompt unchanged)."""
    from app.services import brain, orchestrator

    await onboard(client, auth, business_type="contractor", languages=["en"])
    s = {"id": ""}
    await say(client, auth, "Ramesh mazdoor hai", s)
    plans = iter([brain.Plan("worker_advance", {"person": "Ramesh", "amount": 2000}),
                  brain.Plan("worker_advance", {"person": "Ramesh", "amount": 9000}),
                  brain.Plan("worker_advance", {"person": "Mohan", "amount": 400})])

    async def fake_plan(c, said, skills):
        return next(plans)

    monkeypatch.setattr(orchestrator.brain, "plan", fake_plan)
    out = await say(client, auth, "Ramesh ko 2000 ki uchal di", s)
    assert out["intent"] == "entries_saved" and "Advance" in out["card"]["lines"][0]["label"], out
    out = await say(client, auth, "Ramesh ko 900 diye", s)  # the model said 9000: never booked
    assert out["intent"] == "ask_person", out
    out = await say(client, auth, "Mohan ko 400 diye", s)  # not a worker
    assert out["intent"] == "ask_person", out


async def test_labour_bill_settles_advances(client, auth):
    """2026-12-11: a labour bill takes the worker's outstanding advance off his wages (never below ₹0),
    books it as recovered on his account, and the rest carries to the next bill (not taken twice)."""
    await onboard(client, auth, business_type="contractor", languages=["en"])
    s = {"id": ""}
    await say(client, auth, "Ramesh mazdoor hai", s)
    await say(client, auth, "Ramesh ko 1000 advance diya", s)
    from sqlalchemy import select

    from app.db import session_scope
    from app.models import Register
    async with session_scope() as db:  # a daily wage of 600 for the labour register
        reg = (await db.execute(select(Register).where(Register.key == "labour"))).scalars().all()[-1]
        reg.settings_json = {**(reg.settings_json or {}), "wage": 600}
        await db.commit()
    out = await say(client, auth, "labour bill banao", s)
    assert out["intent"] == "document" and out["card"]["gross"] == 600 and out["card"]["due"] == 0, out["card"]
    out = await say(client, auth, "Ramesh ka hisaab", s)
    assert "400" in out["speak_text"], out  # 1000 − 600 recovered: 400 still due
    out = await say(client, auth, "labour bill banao", s)  # same week again: only the 400 left is taken
    assert out["card"]["due"] == 200, out["card"]
    out = await say(client, auth, "Ramesh ka hisaab", s)
    assert "nothing pending" in out["speak_text"], out


@pytest.mark.parametrize("persona,extra", [("kirana", {}), ("contractor", {"site_name": "Kothrud"})])
async def test_supplier_payment_by_voice(client, auth, persona, extra):
    """2026-12-11: paying a known supplier lowers what we owe him; the card says 'Paid to supplier', not
    'Credit'; 'payment kiya' no longer asks which register. A customer is not treated as a supplier."""
    await onboard(client, auth, business_type=persona, languages=["en"])
    r = await client.post("/v1/purchases", json={"supplier": "Sharma Traders", "bill_no": "77", "bill_total": 8000,
                                                  "lines": [{"item": "cement", "qty": 20, "unit": "bag", "rate": 400}],
                                                  **extra}, headers=auth)
    assert r.status_code == 200, r.text
    s = {"id": ""}
    out = await say(client, auth, "Sharma Traders ko 5000 payment kiya", s)
    assert out["intent"] == "entries_saved", out
    assert out["card"]["lines"][0]["label"] == "Sharma Traders · Paid to supplier", out["card"]
    out = await say(client, auth, "Sharma ka hisaab", s)  # (a two-word name in a balance question: known gap)
    assert "3,000" in out["speak_text"], out  # 8,000 owed − 5,000 paid
    await say(client, auth, "Mohan 300 udhaar", s)  # a customer who owes us: unchanged behaviour
    out = await say(client, auth, "Mohan ko 200 payment kiya", s)
    assert not (out.get("card") or {}).get("lines") or "supplier" not in out["card"]["lines"][0]["label"], out


async def test_credit_limit_and_promised_date(client, auth):
    """C12 (2026-12-11): a customer's udhaar limit warns (never blocks); the day money is promised back is
    saved on the entry, and Home says so once that day has come and he still owes."""
    await onboard(client, auth, business_type="kirana", languages=["en"])
    s = {"id": ""}
    await say(client, auth, "Ramesh 500 udhaar", s)
    out = await say(client, auth, "Ramesh ki limit 2000", s)
    assert out["intent"] == "credit_limit" and "2,000" in out["speak_text"], out
    out = await say(client, auth, "Ramesh 1000 udhaar", s)  # 1,500: within the limit
    assert out["intent"] == "entries_saved" and not any(l.get("tone") == "alert" for l in out["card"]["lines"]), out
    out = await say(client, auth, "Ramesh 800 udhaar", s)  # 2,300: saved, with a warning
    assert out["intent"] == "entries_saved", out
    assert out["card"]["lines"][-1] == {"label": "Ramesh now owes ₹2,300, over the ₹2,000 limit", "value": "",
                                        "tone": "alert"}, out["card"]
    out = await say(client, auth, "Ramesh ki limit hatao", s)
    assert out["intent"] == "credit_limit" and "removed" in out["speak_text"]
    out = await say(client, auth, "Ramesh 100 udhaar", s)
    assert not any(l.get("tone") == "alert" for l in out["card"]["lines"])

    out = await say(client, auth, "Suresh 700 udhaar, 15 tarikh tak dega", s)
    assert out["intent"] == "entries_saved" and " · by " in out["card"]["lines"][0]["label"], out["card"]
    from sqlalchemy import select

    from app.db import session_scope
    from app.models import Entry
    async with session_scope() as db:  # make the promised day yesterday
        from app.services import calc
        e = (await db.execute(select(Entry).where(Entry.amount == 700))).scalars().all()[-1]
        past = (calc.now_ist().date().toordinal() - 1)
        from datetime import date
        e.values_json = {**e.values_json, "due": date.fromordinal(past).isoformat()}
        await db.commit()
    r = await client.post("/v1/insights/rebuild", headers=auth)
    assert r.status_code == 200, r.text
    cards = (await client.get("/v1/home/insights", headers=auth)).json()
    cards = cards.get("insights", cards) if isinstance(cards, dict) else cards
    promised = [x for x in cards if x.get("type") == "promised"]
    assert promised and "Suresh promised to pay ₹700" in promised[0]["text"], cards


async def test_purchase_price_and_margin_by_voice(client, auth):
    """C10 (2026-12-11): a spoken purchase price is the BUY price (was saved as the selling price, so bills
    charged the cost price); 'atta ka rate 35' sets the selling price; the margin comes from calc;
    'becha' takes stock out (was +2 kg)."""
    from app.services import calc

    await onboard(client, auth, business_type="kirana", languages=["en"])
    s = {"id": ""}

    async def atta():
        items = (await client.get("/v1/stock", headers=auth)).json()["items"]
        return next(i for i in items if i["key"] == "aata")

    await say(client, auth, "20 kilo atta 30 rupaye kilo kharida", s)
    it = await atta()
    assert it["buy_price"] == 30 and not it["price"], it
    out = await say(client, auth, "atta pe kitna margin hai", s)
    assert out["intent"] == "margin" and "selling price" in out["speak_text"], out  # asks for what is missing
    out = await say(client, auth, "atta ka rate 35", s)
    assert out["intent"] == "set_price" and (await atta())["price"] == 35
    out = await say(client, auth, "atta pe kitna margin hai", s)
    assert out["speak_text"] == "aata: buy ₹30, sell ₹35, ₹5 per kg (14.3%)", out
    assert calc.margin(35, 30).working == "35 − 30 = 5 (14.3%)"
    await say(client, auth, "2 kilo atta becha", s)
    assert (await atta())["qty"] == 18
    out = await say(client, auth, "Ramesh ka rate 500", s)  # not an item: no item is created
    assert out["intent"] != "set_price"


async def test_price_question_and_react_prices(client, auth):
    """F12 (2026-12-11): 'cheeni ka rate kya hai' answers the selling price (was the stock quantity); the buy
    price is shown on the card, never spoken. ReAct's stock results carry the selling price for quotes."""
    from app.services import react, turnctx
    from app.services.react import Step

    await onboard(client, auth, business_type="kirana", languages=["en"])
    s = {"id": ""}
    await say(client, auth, "20 kilo cheeni 40 rupaye kilo kharida", s)
    await say(client, auth, "cheeni ka rate 45", s)
    for q in ("cheeni ka rate kya hai", "cheeni kitne ki hai", "cheeni ka bhav batao"):
        out = await say(client, auth, q, s)
        assert out["intent"] == "price" and out["speak_text"] == "cheeni: ₹45 per kg", out
        assert "40" not in out["speak_text"] and "₹40" in out["card"]["title"]
    out = await say(client, auth, "cheeni kitni bachi", s)  # a stock question stays a stock question
    assert out["intent"] == "stock", out

    from sqlalchemy import select

    from app.db import session_scope
    from app.models import Business
    async with session_scope() as db:
        biz = (await db.execute(select(Business))).scalars().all()[-1]
        _, sess = await turnctx.open_session(db, biz.id, "")
        c = await turnctx.load(db, biz, biz.owner_id, {"surface": "app"}, sess)
        obs = await react._act(c, Step("", "check_stock", {"items": [{"name": "cheeni"}]}), "cheeni hai?", [])
        assert obs[0]["price_per_unit"] == 45, obs
        rows = await react._act(c, Step("", "stock_list", {}), "", [])
        assert next(r for r in rows if r["item"] == "cheeni")["price_per_unit"] == 45, rows
