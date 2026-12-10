"""U6 (PLAN M7): security checks that keep holding as the schema grows (rule 2)."""

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.asyncio
SCHEMA = (Path(__file__).resolve().parents[1] / "supabase" / "schema.sql").read_text(encoding="utf-8")


def _rls_tables() -> set[str]:
    """Tables with row-level security in schema.sql: direct statements and the loops over arrays."""
    found = set(re.findall(r"alter table (\w+) enable row level security", SCHEMA))
    for block in re.findall(r"foreach t in array array\[(.*?)\] loop(.*?)end loop", SCHEMA, flags=re.S):
        if "enable row level security" in block[1] or "own_rows" in block[1]:
            found |= set(re.findall(r"'(\w+)'", block[0]))
    return found


async def test_every_table_has_row_level_security():
    from app.models import Base

    tables = set(Base.metadata.tables)
    missing = sorted(tables - _rls_tables())
    assert not missing, f"add RLS for these tables in supabase/schema.sql: {missing}"


async def test_every_business_table_has_a_business_column():
    """Every table except the shared ones carries business_id, so its policy can be owns_business()."""
    from app.models import Base

    # owned by owner_id / read-only reference data / backend-only counters keyed by a token hash (RLS on, no policy)
    shared = {"businesses", "schemes", "scheme_updates", "rate_limit_hits"}
    no_biz = sorted(t for t, tbl in Base.metadata.tables.items() if t not in shared and "business_id" not in tbl.c)
    assert not no_biz, no_biz


async def test_new_endpoints_are_per_business(client):
    """Branding, config and documents of one owner never show for another (rule 2)."""
    import uuid

    from tests.test_flows import onboard

    a, b = ({"Authorization": f"Bearer dev:{uuid.uuid4()}"} for _ in range(2))
    await onboard(client, a, business_type="kirana")
    await onboard(client, b, business_type="kirana")
    await client.put("/v1/branding", json={"show_speakbook_footer": False, "footer_note": "A only"}, headers=a)
    assert (await client.get("/v1/branding", headers=b)).json()["branding"] == {"show_speakbook_footer": True,
                                                                                "footer_note": "", "color": "turmeric"}
    r = await client.post("/v1/documents/draft", json={"person": "Ramesh", "items": [{"name": "tel", "price": 150}]},
                          headers=a)
    doc_id = r.json()["document"]["id"]
    assert all(d["id"] != doc_id for d in (await client.get("/v1/documents", headers=b)).json()["documents"])
    r = await client.post(f"/v1/documents/{doc_id}/finalize", json={"how": "print"}, headers=b)
    assert r.status_code == 404
