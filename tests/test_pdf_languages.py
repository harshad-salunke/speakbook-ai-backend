"""Bill PDFs in the 7 main Indian languages (owner decision 2026-12-11): hi, mr, bn, ta, te, gu, kn (+ en).
Other languages print their base language's words, as before; the app itself keeps all 23."""

import re

import pytest

from tests.test_flows import onboard

pytestmark = pytest.mark.asyncio

SCRIPT = {"bn": r"[ঀ-৿]", "ta": r"[஀-௿]", "te": r"[ఀ-౿]", "gu": r"[઀-૿]",
          "kn": r"[ಀ-೿]"}


async def test_every_pdf_word_in_every_pdf_language():
    """Each extra language covers every title, label, bill word and period, each in its own script."""
    from app.services import docflow, documents, tools
    from app.services.pdf_words import PDF_LANGS, WORDS

    assert set(WORDS) | {"hi", "mr", "en"} == set(PDF_LANGS)
    for lang, words in WORDS.items():
        for table in (documents.TITLES, documents.LABELS, docflow.W, docflow.PERIOD_WORDS, tools.PDF_HEAD):
            assert all(lang in d for d in table.values()), (lang, [k for k, d in table.items() if lang not in d])
        for key, text in words.items():
            letters = re.sub(r"[\s\d()%.\-,UPI‌‍]", "", text)  # ZWNJ / ZWJ belong to the script
            assert letters and all(re.match(SCRIPT[lang], ch) for ch in letters), (lang, key, text)


async def test_pdf_language_choice():
    from app.services.pdf_words import pdf_lang

    assert [pdf_lang(x) for x in ("ta", "bn", "te", "gu", "kn", "hi", "mr", "en")] == \
        ["ta", "bn", "te", "gu", "kn", "hi", "mr", "en"]
    assert pdf_lang("ml") == "en" and pdf_lang("pa") == "en"  # not a PDF language yet: as before
    assert pdf_lang("mai") == "hi" and pdf_lang("hi_latn") == "hi"


@pytest.mark.parametrize("lang,total,due,title", [
    ("ta", "மொத்தம்", "நிலுவை", "பில்"),
    ("bn", "মোট", "বাকি", "বিল"),
    ("kn", "ಒಟ್ಟು", "ಬಾಕಿ", "ಬಿಲ್"),
    ("hi", "कुल", "बाकी", "बिल"),
    ("ml", "Total", "Due", "Bill"),  # Malayalam is not a PDF language yet: English words, as before
])
async def test_bill_pdf_in_owner_language(client, auth, monkeypatch, lang, total, due, title):
    """A bill made by an owner whose language is Tamil prints Tamil labels; item names stay as said."""
    from app.services import documents

    pages: list[str] = []

    async def keep(doc_id, html):
        pages.append(html)
        return f"local:{doc_id}.html"

    monkeypatch.setattr(documents, "store", keep)
    await onboard(client, auth, business_type="kirana", languages=[lang])
    r = await client.post("/v1/documents/draft", json={"person": "Ramesh", "items": [
        {"name": "tel", "qty": 2, "unit": "L", "price": 150}]}, headers=auth)
    assert r.status_code == 200, r.text
    html = pages[-1]
    assert f">{total}<" in html and f">{due}<" in html and title in html, html[:400]
    assert "tel" in html and "₹300" in html


async def test_voice_statement_pdf_in_tamil(client, auth, monkeypatch):
    """The voice path (tools.make_document: statements, voice bills, labour bills) prints the same words."""
    from app.services import documents
    from tests.test_flows import say

    pages: list[str] = []

    async def keep(doc_id, html):
        pages.append(html)
        return f"local:{doc_id}.html"

    monkeypatch.setattr(documents, "store", keep)
    await onboard(client, auth, business_type="kirana", languages=["ta"])
    s = {"id": ""}
    await say(client, auth, "Ramesh 500 udhaar", s)
    await say(client, auth, "Ramesh ka statement bhejo", s)
    assert pages, "no statement was made"
    html = pages[-1]
    assert ">தேதி<" in html and ">விவரம்<" in html and ">இருப்பு<" in html and "கணக்கு" in html, html[:600]
