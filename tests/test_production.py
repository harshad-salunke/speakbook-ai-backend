"""Milestone M3 (docs/PLAN.md): production safety and self-learning."""

import logging

import pytest

from app.core import ratelimit
from app.core.config import Settings, get_settings
from app.models import Person
from app.services import store

pytestmark = pytest.mark.filterwarnings("ignore::pytest.PytestWarning")

ORDER = "Bhaiya 5 kilo aata aur 2 litre tel bhej do"
WHATSAPP = {"surface": "bubble", "app": "com.whatsapp", "box_focused": True, "chat_title": "Suresh Patil",
            "last_message": ORDER}


async def onboard(client, auth):
    body = {"owner_name": "Ramesh", "languages": ["hi"], "city": "Pune", "state": "Maharashtra",
            "business_type": "kirana"}
    assert (await client.post("/v1/onboard", json=body, headers=auth)).status_code == 200


# ── P1: unsafe production settings are refused ────────────────────────────────────────────
def test_prod_refuses_unsafe_settings():
    bad = Settings(_env_file=None, app_env="prod", app_secret="dev-secret-change-me",
                   database_url="sqlite+aiosqlite:///x.db", supabase_url="", supabase_jwks_url="")
    problems = " ".join(bad.problems())
    assert "APP_SECRET" in problems and "SUPABASE_URL" in problems and "DATABASE_URL" in problems
    good = Settings(_env_file=None, app_env="prod", app_secret="x" * 40,
                    database_url="postgresql://u:p@host:5432/postgres", supabase_url="https://abc.supabase.co")
    assert good.problems() == []
    assert good.jwks_url == "https://abc.supabase.co/auth/v1/.well-known/jwks.json"
    assert Settings(_env_file=None, app_env="staging").problems()  # unknown env is an error too


# ── P2: logs carry the route template, never ids or signed links ──────────────────────────
@pytest.mark.asyncio
async def test_logs_never_contain_signed_links(client, caplog):
    with caplog.at_level(logging.INFO, logger="speakbook"):
        await client.get("/d/abc123.secretsignature")
    lines = [r.getMessage() for r in caplog.records if r.name == "speakbook"]
    assert any("/d/{token}" in m for m in lines)
    assert not any("secretsignature" in m for m in lines)


# ── P3 + P4: AI routes are rate limited; inputs are bounded ───────────────────────────────
@pytest.mark.asyncio
async def test_ai_routes_are_rate_limited(client, auth, monkeypatch):
    await onboard(client, auth)
    monkeypatch.setattr(get_settings(), "ai_rate_limit_per_min", 2)
    ratelimit._HITS.clear()
    codes = [(await client.post("/v1/turn", json={"transcript": "aaj ki bikri"}, headers=auth)).status_code
             for _ in range(3)]
    assert codes == [200, 200, 429]
    assert (await client.get("/v1/home", headers=auth)).status_code == 200  # non-AI routes are not limited
    ratelimit._HITS.clear()


@pytest.mark.asyncio
async def test_oversized_input_is_rejected(client, auth):
    await onboard(client, auth)
    r = await client.post("/v1/turn", json={"transcript": "a" * 5000}, headers=auth)
    assert r.status_code == 422
    # screen text is clipped, not trusted to be small
    r = await client.post("/v1/turn", json={"transcript": "aaj ki bikri",
                                            "context": {"surface": "bubble", "last_message": "x" * 50000}},
                          headers=auth)
    assert r.status_code == 200


# ── S1: name variants are learned, but only when it is safe ───────────────────────────────
def test_alias_learning_is_conservative():
    p = Person(name="Suresh", aliases=[])
    assert store.learn_alias(p, "सुरेश")  # same name, other script
    assert not store.learn_alias(p, "सुरेश")  # once
    assert not store.learn_alias(p, "Ramesh")  # not the same name
    assert not store.learn_alias(p, "Suresh Kale")  # a first-name match alone is not enough…
    assert store.learn_alias(p, "Suresh Patil", trusted=True)  # …unless the open chat IS this person
    assert p.aliases == ["सुरेश", "Suresh Patil"]
    assert store.match_people("Suresh Patil", [p, Person(name="Suresh Kale", aliases=[])])[0] is p


# ── S3: after the stock check, "haan" logs the order ──────────────────────────────────────
@pytest.mark.asyncio
async def test_stock_check_then_haan_logs_the_order(client, auth):
    await onboard(client, auth)
    stock = [{"register_key": "stock", "values": {"item": "aata", "qty": 12, "unit": "kg"}},
             {"register_key": "stock", "values": {"item": "tel", "qty": 1, "unit": "L"}}]
    await client.post("/v1/entries", json={"entries": stock}, headers=auth)
    r = await client.post("/v1/turn", json={"transcript": "stock hai kya?", "context": WHATSAPP}, headers=auth)
    out = r.json()
    assert out["intent"] == "react" and out["followup"]  # "ये ऑर्डर रजिस्टर में लिख दूँ?"
    r = await client.post("/v1/turn", json={"transcript": "haan", "session_id": out["session_id"],
                                            "context": WHATSAPP}, headers=auth)
    saved = r.json()
    assert saved["intent"] == "entries_saved", saved
    items = sorted((e["values"]["item"], e["values"]["qty"]) for e in saved["entries"])
    assert items == [("aata", 5), ("tel", 2)]
    assert all(e["person_name"] == "Suresh Patil" and e["amount"] == 0 for e in saved["entries"])

    # a second order goes to the same Orders register
    r = await client.post("/v1/turn", json={"transcript": "stock hai kya?", "context": WHATSAPP}, headers=auth)
    r = await client.post("/v1/turn", json={"transcript": "haan", "session_id": r.json()["session_id"],
                                            "context": WHATSAPP}, headers=auth)
    assert len({e["register_id"] for e in r.json()["entries"]} | {saved["entries"][0]["register_id"]}) == 1


def test_ai_route_patterns_cover_path_parameters():
    assert ratelimit.ai_route("/v1/sheets/abc-123/extract") == "/v1/sheets/{sheet_id}/extract"
    assert ratelimit.ai_route("/v1/language-packs/ta") == "/v1/language-packs/{code}"
    assert ratelimit.ai_route("/v1/sheets/abc-123") is None and ratelimit.ai_route("/v1/turnx") is None


@pytest.mark.asyncio
async def test_shared_rate_limit_counts_across_workers(client, auth, monkeypatch):
    """F14: with RATE_LIMIT_STORE=db the count lives in the database, so every worker sees the same
    number; over the limit → 429 with Retry-After. Default stays per worker (memory)."""
    from app.core import ratelimit
    from app.core.config import get_settings
    from tests.test_flows import onboard

    await onboard(client, auth, business_type="kirana")
    s = get_settings()
    monkeypatch.setattr(s, "rate_limit_store", "db")
    monkeypatch.setattr(s, "ai_rate_limit_per_min", 3)
    ratelimit._HITS.clear()  # the memory store must play no part
    codes = []
    for _ in range(4):
        r = await client.post("/v1/turn", json={"transcript": "namaste", "session_id": "", "context": {}}, headers=auth)
        codes.append(r.status_code)
        ratelimit._HITS.clear()  # as if each request hit a different worker
    assert codes[:3] == [200, 200, 200] and codes[3] == 429
    other = {"Authorization": "Bearer dev:00000000-0000-0000-0000-00000000f14f"}
    await onboard(client, other, business_type="kirana")
    r = await client.post("/v1/turn", json={"transcript": "namaste", "session_id": "", "context": {}}, headers=other)
    assert r.status_code == 200  # one user's limit never blocks another
