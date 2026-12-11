"""Bill designs (Bills › Bill designs): built-in layouts, saved designs, the default design used by every
new bill (bill agent, the Kirana cart and voice bills), previews from the real renderer, voice
"modern design lagao", and bills already made never changing when the default changes."""

import uuid

import pytest

from tests.test_flows import onboard, say

pytestmark = pytest.mark.asyncio

ARGS = dict(doc_type="bill", lang="en", rtl=False, business={"name": "Shop"}, person="Ramesh", period="",
            headers=["Item", "Amount"], rows=[["tel", "150"]], gross=150.0, paid=0.0, due=150.0, formula="")


@pytest.fixture
def html_only(monkeypatch):
    from app.services import documents

    monkeypatch.setattr(documents, "_WeasyHTML", None)


async def test_layouts_are_real_alternatives_and_classic_is_unchanged():
    from app.services import documents

    base = documents.render_html(**ARGS)
    assert documents.render_html(**ARGS, layout="classic", font="sans") == base  # rule 7: today's bill, byte for byte
    modern = documents.render_html(**ARGS, layout="modern", color="leaf")
    assert "#2E7D4F" in modern and "margin: -24px -24px 16px" in modern and "__ACCENT" not in modern
    minimal = documents.render_html(**ARGS, layout="minimal", color="sky")
    assert "border-bottom: 1px solid #1565C0" in minimal
    assert "Noto Serif" in documents.render_html(**ARGS, font="serif") and "Noto Serif" not in base
    assert list(documents.LAYOUT_ORDER) == ["classic", "modern", "minimal", "compact", "thermal"]
    assert set(documents.LAYOUT_ORDER) == set(documents.LAYOUTS)


async def test_saved_designs_default_and_delete(client, auth):
    await onboard(client, auth, business_type="kirana", languages=["en"])
    t = (await client.get("/v1/branding/templates", headers=auth)).json()
    assert t["default"] == {"layout": "classic", "color": "turmeric", "font": "sans", "design_id": ""}
    assert t["designs"] == [] and "modern" in t["layouts"]

    r = await client.post("/v1/branding/designs", json={"name": "Diwali", "layout": "modern", "color": "sindoor",
                                                         "font": "serif", "make_default": True}, headers=auth)
    assert r.status_code == 200, r.text
    b = r.json()["branding"]
    did = b["designs"][0]["id"]
    assert (b["layout"], b["color"], b["font"], b["design_id"]) == ("modern", "sindoor", "serif", did)

    # Bad values are refused, nothing saved
    assert (await client.post("/v1/branding/designs", json={"name": "x", "layout": "poster"}, headers=auth)).status_code == 422
    assert (await client.post("/v1/branding/designs", json={"name": "x", "color": "#777777"}, headers=auth)).status_code == 422
    assert (await client.post("/v1/branding/designs", json={"name": "x", "font": "comic"}, headers=auth)).status_code == 422
    assert (await client.put("/v1/branding", json={"design_id": "nope"}, headers=auth)).status_code == 404

    # A colour changed elsewhere (Profile) means the default is no longer that saved design
    b = (await client.put("/v1/branding", json={"color": "leaf"}, headers=auth)).json()["branding"]
    assert "design_id" not in b and b["layout"] == "modern"
    b = (await client.put("/v1/branding", json={"design_id": did}, headers=auth)).json()["branding"]
    assert b["color"] == "sindoor" and b["design_id"] == did

    # Deleting the default design: new bills keep its look, only the reference goes
    b = (await client.delete(f"/v1/branding/designs/{did}", headers=auth)).json()["branding"]
    assert b["designs"] == [] and "design_id" not in b and (b["layout"], b["color"]) == ("modern", "sindoor")
    assert (await client.delete(f"/v1/branding/designs/{did}", headers=auth)).status_code == 404

    # Built-in again ("reset to the original")
    b = (await client.put("/v1/branding", json={"layout": "classic", "color": "turmeric", "font": "sans",
                                                 "design_id": ""}, headers=auth)).json()["branding"]
    assert (b["layout"], b["color"], b["font"]) == ("classic", "turmeric", "sans")


async def test_preview_uses_the_real_renderer_and_saves_nothing(client, auth, html_only):
    await onboard(client, auth, business_type="tailor", languages=["en"])
    before = (await client.get("/v1/branding", headers=auth)).json()
    r = await client.post("/v1/branding/preview", json={"layout": "modern", "color": "plum"}, headers=auth)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert b"#8E24AA" in r.content and b"Stitching bill" in r.content  # the business's own bill kind
    assert (await client.get("/v1/branding", headers=auth)).json() == before
    assert (await client.post("/v1/branding/preview", json={"layout": "poster"}, headers=auth)).status_code == 422
    # With a real bill made, the preview shows its lines
    await client.post("/v1/documents/draft", json={"person": "Rahul", "items": [{"name": "kurta", "price": 700}]},
                      headers=auth)
    r = await client.post("/v1/branding/preview", json={}, headers=auth)
    assert b"kurta" in r.content


async def test_cart_and_voice_bills_use_the_default_design_and_keep_it(client, auth, html_only):
    """The Kirana cart (/v1/invoices) and spoken bills (make_bill) now follow the default design; a bill
    already made keeps its look when the default changes later."""
    await onboard(client, auth, business_type="kirana", languages=["en"])
    s = {"id": ""}
    await say(client, auth, "cheeni 10 kilo aayi 42 rupaye kilo", s)

    async def cart():
        r = await client.post("/v1/invoices", json={"customer": "Suresh", "payment": "cash",
                                                    "items": [{"name": "cheeni", "qty": 1, "price": 50}]}, headers=auth)
        assert r.status_code == 200, r.text
        return r.json()["invoice"]["id"]

    async def page(doc_id):
        return (await client.get(f"/v1/documents/{doc_id}.pdf", headers=auth)).content

    plain = await cart()
    assert b"80mm" not in await page(plain) and b"margin: -24px" not in await page(plain)

    await client.put("/v1/branding", json={"layout": "modern", "color": "leaf"}, headers=auth)
    modern = await cart()
    assert b"margin: -24px -24px 16px" in await page(modern) and b"#2E7D4F" in await page(modern)

    out = await say(client, auth, "Ramesh ka bill: cheeni 2 kilo 50 rupaye", s)
    if out["intent"] != "bill":  # the rule path asks cash / credit once
        out = await say(client, auth, "udhaar", s)
    assert out["intent"] == "bill", out
    assert b"margin: -24px -24px 16px" in await page(out["document"]["id"])

    await client.put("/v1/branding", json={"layout": "thermal"}, headers=auth)
    assert b"80mm" in await page(await cart())
    assert b"80mm" not in await page(modern) and b"margin: -24px -24px 16px" in await page(modern)  # unchanged


async def test_voice_changes_the_design_of_one_bill(client, auth, html_only):
    from app.services import docflow

    assert docflow.parse_edit("modern design lagao", []) == [{"op": "layout", "value": "modern"}]
    assert docflow.parse_edit("receipt wala template karo", []) == [{"op": "layout", "value": "thermal"}]
    assert docflow.parse_edit("mera default design lagao", []) == [{"op": "layout", "value": "default"}]
    assert docflow.parse_edit("use my default template", []) == [{"op": "layout", "value": "default"}]
    assert all(op.get("op") != "layout" for op in docflow.parse_edit("chhota packet 2 aur add karo", []))

    await onboard(client, auth, business_type="tailor", languages=["en"])
    r = await client.post("/v1/documents/draft", json={"person": "Rahul", "items": [
        {"name": "shirt", "qty": 2, "price": 800}]}, headers=auth)
    d = r.json()["document"]

    async def edit(text):
        r = await client.patch(f"/v1/documents/{d['id']}", json={"text": text}, headers=auth)
        assert r.status_code == 200, r.text
        return r.json()["document"]

    doc = await edit("modern design lagao")
    assert doc["due"] == 1600  # a design change never moves money
    page = (await client.get(f"/v1/documents/{d['id']}.pdf", headers=auth)).content
    assert b"margin: -24px -24px 16px" in page
    await edit("mera default design lagao")
    page = (await client.get(f"/v1/documents/{d['id']}.pdf", headers=auth)).content
    assert b"margin: -24px -24px 16px" not in page


async def test_designs_belong_to_one_business(client):
    a, b = ({"Authorization": f"Bearer dev:{uuid.uuid4()}"} for _ in range(2))
    await onboard(client, a, business_type="kirana")
    await onboard(client, b, business_type="kirana")
    r = await client.post("/v1/branding/designs", json={"name": "A", "layout": "modern"}, headers=a)
    did = r.json()["branding"]["designs"][0]["id"]
    assert (await client.get("/v1/branding/templates", headers=b)).json()["designs"] == []
    assert (await client.delete(f"/v1/branding/designs/{did}", headers=b)).status_code == 404
    assert (await client.put("/v1/branding", json={"design_id": did}, headers=b)).status_code == 404


PNG = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]) + b"0" * 64


async def test_a_design_keeps_its_whole_look(client, auth, html_only):
    """A saved design holds layout, colour, font, note, footer switch and logo; choosing it brings all back.
    GSTIN stays the business's."""
    await onboard(client, auth, business_type="kirana", languages=["en"])
    await client.put("/v1/branding", json={"gstin": "27AAPFU0939F1ZV"}, headers=auth)
    await client.post("/v1/branding/logo", files={"file": ("logo.png", PNG, "image/png")}, headers=auth)
    r = await client.post("/v1/branding/designs", json={"name": "Shop", "layout": "modern", "color": "leaf",
                                                         "footer_note": "Thank you", "show_speakbook_footer": False},
                          headers=auth)
    shop = r.json()["branding"]["designs"][0]
    assert shop["footer_note"] == "Thank you" and shop["show_speakbook_footer"] is False and shop["logo_path"]
    # The business's own note / footer did not change ("Save as my design" is not "make default")
    b = r.json()["branding"]
    assert b["footer_note"] == "" and b["show_speakbook_footer"] is True
    t = (await client.get("/v1/branding/templates", headers=auth)).json()
    assert t["designs"][0]["has_logo"] is True and "logo_path" not in t["designs"][0]

    # A second design without a logo
    await client.delete("/v1/branding/logo", headers=auth)
    r = await client.post("/v1/branding/designs", json={"name": "Plain", "layout": "minimal"}, headers=auth)
    plain = r.json()["branding"]["designs"][1]
    assert plain["logo_path"] == ""

    b = (await client.put("/v1/branding", json={"design_id": shop["id"]}, headers=auth)).json()["branding"]
    assert (b["layout"], b["footer_note"], b["show_speakbook_footer"], b["gstin"]) == ("modern", "Thank you", False,
                                                                                        "27AAPFU0939F1ZV")
    assert b["logo_path"] == shop["logo_path"]  # the logo came back with the design
    d = (await client.post("/v1/documents/draft", json={"person": "Ramesh", "items": [{"name": "tel", "price": 150}]},
                           headers=auth)).json()["document"]
    page = (await client.get(f"/v1/documents/{d['id']}.pdf", headers=auth)).content
    assert b"Thank you" in page and b"data:image/png;base64," in page and b"SpeakBook AI</div>" not in page

    b = (await client.put("/v1/branding", json={"design_id": plain["id"]}, headers=auth)).json()["branding"]
    assert "logo_path" not in b and b["layout"] == "minimal" and b["footer_note"] == ""

    # Editing a saved design without touching its logo keeps that design's logo
    r = await client.put(f"/v1/branding/designs/{shop['id']}", json={"name": "Shop 2", "layout": "modern",
                                                                     "color": "sky", "keep_logo": True}, headers=auth)
    again = next(x for x in r.json()["branding"]["designs"] if x["id"] == shop["id"])
    assert again["logo_path"] == shop["logo_path"] and again["name"] == "Shop 2"
    # ... and its preview shows that logo although the business has none now
    r = await client.post("/v1/branding/preview", json={"design_id": shop["id"]}, headers=auth)
    assert b"data:image/png;base64," in r.content
    assert b"data:image/png;base64," not in (await client.post("/v1/branding/preview", json={}, headers=auth)).content
    assert (await client.post("/v1/branding/preview", json={"design_id": "nope"}, headers=auth)).status_code == 404


async def test_logo_change_ends_the_default_design_link(client, auth):
    await onboard(client, auth, business_type="kirana", languages=["en"])
    r = await client.post("/v1/branding/designs", json={"name": "A", "layout": "modern", "make_default": True},
                          headers=auth)
    assert r.json()["branding"]["design_id"]
    b = (await client.post("/v1/branding/logo", files={"file": ("logo.png", PNG, "image/png")}, headers=auth)).json()
    assert "design_id" not in b["branding"]  # the bills no longer look like design A


async def test_cart_bill_opens_in_the_in_app_preview(client, auth):
    """Bills list rows open the in-app preview: it reads /v1/documents/{id}/info for a cart bill."""
    await onboard(client, auth, business_type="kirana", languages=["en"])
    r = await client.post("/v1/invoices", json={"customer": "Suresh", "payment": "cash",
                                                "items": [{"name": "cheeni", "qty": 1, "price": 50}]}, headers=auth)
    inv = (await client.get("/v1/invoices", headers=auth)).json()["invoices"][0]
    assert inv["id"] == r.json()["invoice"]["id"]
    info = await client.get(f"/v1/documents/{inv['id']}/info", headers=auth)
    assert info.status_code == 200 and info.json()["document"]["kind"] == "sale_bill"
    assert info.json()["document"]["due"] == 50 or info.json()["document"]["gross"] == 50


async def test_preview_version_changes_only_when_a_bill_would_look_different(client, auth):
    """The app keeps previews on the phone under this version: same inputs → same version; a design,
    logo, profile or new bill → a new one (an old picture is never shown)."""
    await onboard(client, auth, business_type="kirana", languages=["en"])

    async def version():
        return (await client.get("/v1/branding/templates", headers=auth)).json()["version"]

    v1 = await version()
    assert v1 and v1 == await version()
    await client.put("/v1/branding", json={"footer_note": "Visit again"}, headers=auth)
    v2 = await version()
    assert v2 != v1
    await client.post("/v1/branding/logo", files={"file": ("logo.png", PNG, "image/png")}, headers=auth)
    v3 = await version()
    assert v3 != v2
    await client.post("/v1/documents/draft", json={"person": "Ramesh", "items": [{"name": "tel", "price": 150}]},
                      headers=auth)
    assert await version() != v3
