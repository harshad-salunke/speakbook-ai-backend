"""U5 (PLAN M7): document numbers are unique, never reused, and keep today's format; the
financial-year format is opt-in (billing.fy_numbering)."""

import asyncio
import datetime as dt

import pytest
from sqlalchemy import select

from tests.test_flows import onboard

pytestmark = pytest.mark.asyncio


async def _numbers(biz_id: str, kind: str, n: int, concurrent: bool) -> list[str]:
    from app.db import session_scope
    from app.models import Business
    from app.services import docflow, turnctx

    async def one() -> str:
        async with session_scope() as db:
            biz = (await db.execute(select(Business).where(Business.id == biz_id))).scalar_one()
            c = await turnctx.load(db, biz, "u", None, turnctx.scratch_session())
            no = await docflow._number(c, kind)
            await db.commit()
            return no

    if concurrent:
        return list(await asyncio.gather(*(one() for _ in range(n))))
    return [await one() for _ in range(n)]


async def test_numbers_unique_and_in_todays_format(client, auth):
    biz = await onboard(client, auth, business_type="kirana")
    seq = await _numbers(biz["id"], "sale_bill", 5, concurrent=False)
    assert seq == ["INV-0001", "INV-0002", "INV-0003", "INV-0004", "INV-0005"]
    many = await _numbers(biz["id"], "sale_bill", 40, concurrent=True)
    assert len(set(many)) == 40 and not set(many) & set(seq)
    assert sorted(int(x.split("-")[1]) for x in many) == list(range(6, 46))  # gap-free
    assert (await _numbers(biz["id"], "quotation", 1, concurrent=False)) == ["QT-0001"]


async def test_existing_businesses_continue_their_count(client, auth):
    """A business with bills from before U5 continues after them (seeded, never renumbered)."""
    from app.db import session_scope
    from app.models import Document

    biz = await onboard(client, auth, business_type="kirana")
    async with session_scope() as db:
        for i in range(3):
            db.add(Document(business_id=biz["id"], type="bill", kind="sale_bill", status="final", version=1,
                            lines_json=[], data_json={"number": f"INV-{i + 1:04d}"}, total=0))
        await db.commit()
    assert await _numbers(biz["id"], "sale_bill", 1, concurrent=False) == ["INV-0004"]


async def test_financial_year_numbering_is_opt_in(client, auth):
    from app.db import session_scope
    from app.models import Business
    from app.services import docflow

    assert docflow.financial_year(dt.date(2026, 3, 31)) == "25-26"
    assert docflow.financial_year(dt.date(2026, 4, 1)) == "26-27"
    biz = await onboard(client, auth, business_type="tailor")
    async with session_scope() as db:
        b = (await db.execute(select(Business).where(Business.id == biz["id"]))).scalar_one()
        b.profile_json = {**(b.profile_json or {}), "billing": {"fy_numbering": True}}
        await db.commit()
    no = (await _numbers(biz["id"], "sale_bill", 1, concurrent=False))[0]
    assert no == f"INV/{docflow.financial_year()}/0001" and len(no) <= 16


async def test_bill_payment_status_follows_payments(client, auth):
    """U5: a credit bill is unpaid → partial → paid as the customer pays (derived, never typed)."""
    from tests.test_flows import say

    await onboard(client, auth, business_type="kirana", languages=["en"])
    s = {"id": ""}
    await say(client, auth, "cheeni 10 kilo aayi 42 rupaye kilo", s)
    r = await client.post("/v1/documents/draft", json={"person": "Ramesh", "items": [{"name": "cheeni", "qty": 2}],
                                                         "payment": "credit"}, headers=auth)
    d = r.json()["document"]
    await client.post(f"/v1/documents/{d['id']}/finalize", json={"how": "print"}, headers=auth)

    async def status():
        doc = next(x for x in (await client.get("/v1/documents", headers=auth)).json()["documents"] if x["id"] == d["id"])
        return doc.get("payment_status"), doc.get("balance")

    assert await status() == ("unpaid", 84)
    await say(client, auth, "Ramesh ne 50 diye", s)
    assert await status() == ("partial", 34)
    await say(client, auth, "Ramesh ne 34 diye", s)
    assert await status() == ("paid", 0)


async def test_rahul_example_by_voice_without_ai(client, auth):
    """U5 acceptance (no-AI path): 2 shirts × 800 + 1 trouser × 1200, 5% discount → 2,660; shirt 3 →
    3,420 (the % re-applies); discount removed → 3,600; + 500 delivery → 4,100."""
    await onboard(client, auth, business_type="tailor", languages=["en"])
    r = await client.post("/v1/documents/draft", json={"person": "Rahul", "items": [
        {"name": "shirt", "qty": 2, "price": 800}, {"name": "trouser", "qty": 1, "price": 1200}]}, headers=auth)
    d = r.json()["document"]

    async def edit(text):
        r = await client.patch(f"/v1/documents/{d['id']}", json={"text": text}, headers=auth)
        assert r.status_code == 200, r.text
        return r.json()["document"]

    doc = await edit("5% discount do")
    assert doc["due"] == 2660 and doc["discount_pct"] == 5
    doc = await edit("shirt 3 karo")
    assert doc["due"] == 3420 and doc["discount"] == 180
    doc = await edit("discount hata do")
    assert doc["due"] == 3600 and doc["discount"] == 0
    doc = await edit("500 delivery charge add karo")
    assert doc["due"] == 4100 and doc["charges"] == [{"label": "Delivery", "amount": 500.0, "taxable": False}]
    assert [l["name"] for l in doc["lines"]] == ["shirt", "trouser"]  # the charge is not an item


async def test_plain_bills_total_exactly_as_before(client, auth):
    """Rule 7: a bill with no % discount or charge is still totalled by calc.doc_totals (no rounding)."""
    await onboard(client, auth, business_type="kirana", languages=["en"])
    r = await client.post("/v1/documents/draft", json={"person": "Ramesh", "items": [
        {"name": "tel", "qty": 1.5, "price": 145.5}]}, headers=auth)
    assert r.json()["document"]["due"] == 218.25


async def test_speakbook_footer_switch_and_branding_snapshot(client, auth, monkeypatch):
    """D43: the footer is on by default; the owner can turn it off; a final bill keeps the branding
    it was finalized with, even when it is edited later."""
    from app.services import documents

    monkeypatch.setattr(documents, "_WeasyHTML", None)  # HTML output, so the footer text can be read
    await onboard(client, auth, business_type="kirana", languages=["en"])
    assert (await client.get("/v1/branding", headers=auth)).json()["branding"]["show_speakbook_footer"] is True

    async def draft():
        r = await client.post("/v1/documents/draft", json={"person": "Ramesh", "items": [
            {"name": "tel", "qty": 1, "price": 150}]}, headers=auth)
        return r.json()["document"]

    async def page(doc_id):
        return (await client.get(f"/v1/documents/{doc_id}.pdf", headers=auth)).content

    first = await draft()
    await client.post(f"/v1/documents/{first['id']}/finalize", json={"how": "print"}, headers=auth)
    r = await client.put("/v1/branding", json={"show_speakbook_footer": False, "footer_note": "Thank you, visit again"},
                         headers=auth)
    assert r.json()["branding"] == {"show_speakbook_footer": False, "footer_note": "Thank you, visit again",
                                    "color": "turmeric"}
    second = await draft()
    html = await page(second["id"])
    assert b"SpeakBook AI" not in html and "Thank you, visit again".encode() in html
    await client.patch(f"/v1/documents/{first['id']}", json={"text": "tel 2 karo"}, headers=auth)  # re-rendered
    html = await page(first["id"])
    assert b"SpeakBook AI" in html and b"visit again" not in html  # its snapshot, not today's settings
    r = await client.put("/v1/branding", json={"footer_note": "x" * 200}, headers=auth)
    assert r.status_code == 422


async def test_bill_colour_palette_and_contrast():
    from app.services import documents

    assert documents.accent("") == ("#F2A71B", "#14213D")  # today's badge, unchanged
    assert documents.accent("sky")[1] in ("#14213D", "#FFFFFF")
    assert documents.accent("ink") == ("#14213D", "#FFFFFF")  # dark badge gets white text
    assert documents.valid_color("plum") and documents.valid_color("#2E7D4F")
    assert not documents.valid_color("#777777") and not documents.valid_color("blue-ish")  # unreadable / not a colour
    for name, hex_ in documents.PALETTE.items():  # every palette colour shows as itself and reads (WCAG AA)
        bg, fg = documents.accent(name)
        assert bg == hex_ and documents.contrast(bg, fg) >= 4.5, name


async def test_bill_colour_by_voice_and_settings(client, auth, monkeypatch):
    """Rahul example step 'blue': one bill recoloured by voice; the business colour from Bill design;
    a name like 'Ramesh Lal' is never read as a colour."""
    from app.services import documents

    monkeypatch.setattr(documents, "_WeasyHTML", None)
    await onboard(client, auth, business_type="tailor", languages=["en"])
    r = await client.post("/v1/documents/draft", json={"person": "Rahul", "items": [{"name": "shirt", "price": 800}]},
                          headers=auth)
    d = r.json()["document"]
    html = (await client.get(f"/v1/documents/{d['id']}.pdf", headers=auth)).content
    assert b"background: #F2A71B" in html
    r = await client.patch(f"/v1/documents/{d['id']}", json={"text": "bill neela karo"}, headers=auth)
    assert r.status_code == 200
    html = (await client.get(f"/v1/documents/{d['id']}.pdf", headers=auth)).content
    assert b"background: #1565C0" in html
    from app.services import docflow

    assert docflow.parse_edit("Ramesh Lal ka bill", []) == []
    assert docflow.parse_edit("make it green", []) == [{"op": "color", "value": "leaf"}]
    r = await client.put("/v1/branding", json={"color": "#777777"}, headers=auth)
    assert r.status_code == 422
    r = await client.put("/v1/branding", json={"color": "plum"}, headers=auth)
    assert r.json()["branding"]["color"] == "plum"


async def test_opt_in_gst_by_voice(client, auth, monkeypatch):
    """U5 opt-in GST: off until the owner adds a GSTIN; then '18% GST lagao' adds CGST + SGST (intra-state)
    or IGST; 'GST hata do' removes it. The rate is one the owner said; amounts from calc."""
    from app.services import docflow, documents

    monkeypatch.setattr(documents, "_WeasyHTML", None)
    assert docflow.valid_gstin("27AAPFU0939F1ZV") and not docflow.valid_gstin("27AAPFU0939F1Z")
    assert not docflow.valid_gstin("99AAPFU0939F1ZV")  # no such state code
    await onboard(client, auth, business_type="tailor", languages=["en"])
    r = await client.post("/v1/documents/draft", json={"person": "Rahul", "items": [{"name": "shirt", "price": 1000}]},
                          headers=auth)
    d = r.json()["document"]

    async def edit(text, status=200):
        r = await client.patch(f"/v1/documents/{d['id']}", json={"text": text}, headers=auth)
        assert r.status_code == status, r.text
        return r.json().get("document")

    await edit("18% GST lagao", 422)  # no GSTIN yet: refused, the bill is unchanged
    assert (await client.put("/v1/branding", json={"gstin": "27aapfu0939f1zv"}, headers=auth)).json()[
        "branding"]["gstin"] == "27AAPFU0939F1ZV"
    assert (await client.put("/v1/branding", json={"gstin": "12345"}, headers=auth)).status_code == 422
    doc = await edit("18% GST lagao")
    assert doc["due"] == 1180
    html = (await client.get(f"/v1/documents/{d['id']}.pdf", headers=auth)).content.decode()
    assert "CGST (9%)" in html and "SGST (9%)" in html and "GSTIN: 27AAPFU0939F1ZV" in html
    doc = await edit("IGST 18%")
    html = (await client.get(f"/v1/documents/{d['id']}.pdf", headers=auth)).content.decode()
    assert doc["due"] == 1180 and "IGST (18%)" in html and "CGST" not in html
    doc = await edit("GST 7%")  # not a GST rate: ignored
    assert doc["due"] == 1180
    doc = await edit("GST hata do")
    assert doc["due"] == 1000


async def test_bill_layouts_classic_unchanged(client, auth, monkeypatch):
    """U5 layouts: classic (default) adds no CSS, so bills render as before; compact / thermal are opt-in."""
    from app.services import documents

    args = dict(doc_type="bill", lang="en", rtl=False, business={"name": "Shop"}, person="Ramesh", period="",
                headers=["Item", "Amount"], rows=[["tel", "150"]], gross=150.0, paid=0.0, due=150.0, formula="")
    base = documents.render_html(**args)
    assert documents.render_html(**args, layout="classic") == base
    assert "80mm" in documents.render_html(**args, layout="thermal") and "80mm" not in base
    assert "size: A6" in documents.render_html(**args, layout="compact")

    monkeypatch.setattr(documents, "_WeasyHTML", None)
    await onboard(client, auth, business_type="kirana", languages=["en"])
    assert (await client.put("/v1/branding", json={"layout": "poster"}, headers=auth)).status_code == 422
    await client.put("/v1/branding", json={"layout": "thermal"}, headers=auth)
    r = await client.post("/v1/documents/draft", json={"person": "Ramesh", "items": [{"name": "tel", "price": 150}]},
                          headers=auth)
    html = (await client.get(f"/v1/documents/{r.json()['document']['id']}.pdf", headers=auth)).content
    assert b"80mm" in html


PNG_HEAD = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A])


async def test_bill_logo_upload_and_snapshot(client, auth, monkeypatch):
    """U5 logo: PNG / JPEG ≤ 200 KB by content; inlined in the bill; a final bill keeps its logo."""
    from app.services import documents

    monkeypatch.setattr(documents, "_WeasyHTML", None)
    await onboard(client, auth, business_type="kirana", languages=["en"])

    async def bill():
        r = await client.post("/v1/documents/draft", json={"person": "Ramesh", "items": [{"name": "tel", "price": 150}]},
                              headers=auth)
        return r.json()["document"]["id"]

    async def page(doc_id):
        return (await client.get(f"/v1/documents/{doc_id}.pdf", headers=auth)).content

    plain = await bill()
    assert b"<img src=\"data:image/png" not in await page(plain)
    r = await client.post("/v1/branding/logo", files={"file": ("logo.png", b"not a picture", "image/png")}, headers=auth)
    assert r.status_code == 422  # the content decides, not the name or header
    r = await client.post("/v1/branding/logo", files={"file": ("big.png", PNG_HEAD + b"0" * 200_001, "image/png")},
                          headers=auth)
    assert r.status_code == 413
    r = await client.post("/v1/branding/logo", files={"file": ("logo.png", PNG_HEAD + b"0" * 64, "image/png")},
                          headers=auth)
    assert r.status_code == 200 and r.json()["branding"]["logo_path"]
    first = await bill()
    assert b"data:image/png;base64," in await page(first)
    await client.post(f"/v1/documents/{first}/finalize", json={"how": "print"}, headers=auth)
    r = await client.delete("/v1/branding/logo", headers=auth)
    assert "logo_path" not in r.json()["branding"]
    assert b"data:image/png;base64," not in await page(await bill())  # new bills: no logo
    await client.patch(f"/v1/documents/{first}", json={"text": "tel 2 karo"}, headers=auth)  # re-rendered
    assert b"data:image/png;base64," in await page(first)  # the final bill keeps its snapshot


async def test_retention_by_voice_on_contractor_bill(client, auth, monkeypatch):
    from app.services import documents

    monkeypatch.setattr(documents, "_WeasyHTML", None)
    await onboard(client, auth, business_type="contractor", languages=["en"])
    r = await client.post("/v1/documents/draft", json={"person": "Patil", "kind": "client_bill",
                                                         "items": [{"name": "slab work", "price": 100000}]}, headers=auth)
    d = r.json()["document"]
    r = await client.patch(f"/v1/documents/{d['id']}", json={"text": "5% retention rakho"}, headers=auth)
    doc = r.json()["document"]
    assert doc["due"] == 95000 and doc["retention"] == 5000
    html = (await client.get(f"/v1/documents/{d['id']}.pdf", headers=auth)).content.decode()
    assert "Retention (5%)" in html
    r = await client.patch(f"/v1/documents/{d['id']}", json={"text": "retention hata do"}, headers=auth)
    assert r.json()["document"]["due"] == 100000


async def test_running_bill_shows_previously_billed(client, auth, monkeypatch):
    from app.services import documents

    monkeypatch.setattr(documents, "_WeasyHTML", None)
    await onboard(client, auth, business_type="contractor", languages=["en"])

    async def bill(amount):
        r = await client.post("/v1/documents/draft", json={"person": "Patil", "kind": "client_bill",
                                                             "items": [{"name": "work", "price": amount}]}, headers=auth)
        return r.json()["document"]["id"]

    first = await bill(50000)
    await client.post(f"/v1/documents/{first}/finalize", json={"how": "print"}, headers=auth)
    second = await bill(30000)
    html = (await client.get(f"/v1/documents/{second}.pdf", headers=auth)).content.decode()
    assert "Previously billed: ₹50,000 (1)" in html
    html = (await client.get(f"/v1/documents/{first}.pdf", headers=auth)).content.decode()
    assert "Previously billed" not in html


async def test_hsn_code_by_voice_on_gst_bills(client, auth, monkeypatch):
    from tests.test_flows import say

    from app.services import documents

    monkeypatch.setattr(documents, "_WeasyHTML", None)
    await onboard(client, auth, business_type="kirana", languages=["en"])
    s = {"id": ""}
    await say(client, auth, "cheeni 10 kilo aayi 42 rupaye kilo", s)
    out = await say(client, auth, "cheeni ka HSN 1701", s)
    assert out["intent"] == "hsn" and "1701" in out["speak_text"], out
    out = await say(client, auth, "cheeni ka HSN 17011", s)  # 5 digits: not an HSN code
    assert out["intent"] != "hsn"
    await client.put("/v1/branding", json={"gstin": "27AAPFU0939F1ZV"}, headers=auth)
    r = await client.post("/v1/documents/draft", json={"person": "Ramesh", "items": [{"name": "cheeni", "qty": 2}]},
                          headers=auth)
    d = r.json()["document"]
    html = (await client.get(f"/v1/documents/{d['id']}.pdf", headers=auth)).content.decode()
    assert "HSN 1701" not in html  # no GST on this bill yet
    await client.patch(f"/v1/documents/{d['id']}", json={"text": "5% GST lagao"}, headers=auth)
    html = (await client.get(f"/v1/documents/{d['id']}.pdf", headers=auth)).content.decode()
    assert "cheeni · HSN 1701" in html
