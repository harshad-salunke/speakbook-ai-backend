"""Voice routes for the finale features (works from speech, Wispr Flow text or typed text).

Called from services/orchestrator.py:
- `before_plan`  — deterministic follow-ups that belong to an open conversation: a voice edit of
  the bill on screen ("tel 2 litre karo") and finalising it. These run before the AI planner
  (like pending confirmations do).
- `rules`        — the no-AI path for every new request (bill agent, stock correction, low-stock
  line, galla, schemes, reminders, payment check, tailor orders, dairy feed sale, screen actions).
- `dispatch`     — the planner's new tools (same functions, chosen by Gemini when AI is on).
- `resolve`      — answers to this module's own questions (pending types starting with "fx_").
- `attach_site` / `apply_rate_chart` — enrich entries before they are proposed.

Rule 1: every number shown or saved comes from calc / the books; rule 2: money and stock are
saved after the owner's yes (or with an Undo card, like every other entry).
"""

import logging
import re
from datetime import timedelta

from app.services import (billing, calc, docflow, finance, inventory, ledger, profiles, prompts, scan, schemes, store,
                          tools)
from app.services.lang import is_no, is_yes
from app.services.messages import base_lang, join_options, say, word
from app.services.numbers import fmt_money, fmt_num, numbers_in
from app.services.rules import CONTEXT_PRONOUNS, has_phrase, is_pure_small_talk, is_small_talk
from app.services.turnctx import C, Out

log = logging.getLogger("speakbook")

BILL_W = ["bill", "बिल", "invoice", "bil", "पावती"]
STATEMENT_W = ["statement", "स्टेटमेंट", "हिसाब पत्र"]
QUOTE_W = ["quotation", "kotation", "quotetion", "कोटेशन", "estimate", "एस्टीमेट", "अंदाजपत्रक"]
LABOUR_W = ["labour bill", "labor bill", "lebar bill", "mazdoori", "majdoori", "मजदूरी", "मज़दूरी", "मजुरी", "labour ka bill",
            "mazdooron ka bill", "मजदूरों का बिल"]
MAKE_W = ["banao", "bana do", "banado", "banaa", "banaiye", "bana", "chahiye", "bhejo", "बनाओ", "बना दो", "बनाइए", "बनवा",
          "बनव", "चाहिए", "भेजो", "make", "create", "prepare"]
FINAL_W = ["final karo", "final kar do", "pakka karo", "pakka kar do", "print karo", "print kar do", "share karo",
           "bhej do", "bhejo", "पक्का करो", "फाइनल करो", "प्रिंट करो", "शेयर करो", "भेज दो", "finalize", "print it", "send it"]
QUOTE_TO_BILL = ["quotation ka bill", "quotation se bill", "कोटेशन का बिल", "कोटेशन से बिल", "quotation to bill"]
STOCK_SET = re.compile(r"^(?P<item>.+?)\s+(?:ka|की|का|ची|चा|चे)?\s*(?:stock|स्टॉक|maal|माल)\s+(?P<qty>\d+(?:\.\d+)?)\s*(?P<unit>[^\s\d]+)?\s*"
                       r"(?:kar\s*do|karo|kar|करो|कर दो|करा|set|hai|है)", re.IGNORECASE)
MIN_RX = re.compile(r"^(?P<item>.+?)\s+(?P<qty>\d+(?:\.\d+)?)\s*(?P<unit>[^\s\d]+)?\s+(?:se\s+kam|से\s+कम|पेक्षा\s+कमी|below)", re.IGNORECASE)
GALLA_W = ["galla", "galle", "gallay", "गल्ला", "गल्ले", "गल्ल्यात", "cash in drawer", "galla milao", "गल्ला मिलाओ"]
SCHEME_W = ["yojana", "yojna", "योजना", "scheme", "loan", "लोन", "सरकारी", "sarkari"]
MINE_W = ["mere liye", "मेरे लिए", "माझ्यासाठी", "for me", "kaunsi", "कौनसी", "कौन सी", "konti"]
REMIND_W = ["yaad dilao", "yaad dila", "याद दिलाओ", "याद दिला", "आठवण", "remind"]
PAYCHECK_W = ["payment aaya", "paisa aaya", "paise aaye", "पेमेंट आया", "पैसे आए", "पैसा आया", "payment aala", "पेमेंट आले",
              "paid kiya kya", "payment came"]
STOCK_IN_W = ["stock mein", "stock me", "स्टॉक में", "स्टॉकमध्ये", "chadha", "चढ़ा", "add to stock", "maal aaya", "माल आया"]
SCREEN_BILL_W = ["iska bill", "is ka bill", "इसका बिल", "याचे बिल", "bill bana do", "bill banao"]
ACCOUNT_W = ["khate mein", "khaate mein", "खाते में", "खात्यात", "account mein", "jama karo", "जमा करो"]
MEASURE_W = ["naap", "naap save", "नाप", "माप", "measurement"]
USE_W = ["laga", "lagi", "lage", "use hua", "lagaya", "लगा", "लगी", "लगे", "वापरले", "लागले"]
GIVE_W = ["diya", "diye", "de diya", "dena", "becha", "bechi", "दिया", "दिए", "बेचा", "दिले", "विकले"]

T = {
    "who": {"hi": "किसका बिल? {options}", "mr": "कोणाचे बिल? {options}", "en": "Whose bill? {options}"},
    "items_q": {"hi": "{name} ने क्या-क्या लिया था?", "mr": "{name} ने काय काय घेतले?", "en": "What did {name} take?"},
    "quote_items_q": {"hi": "कोटेशन में क्या-क्या लिखूँ?", "mr": "कोटेशनमध्ये काय लिहू?", "en": "What goes on the quotation?"},
    # What the customer already took in the period; the owner adds more or makes the bill (chips).
    "found": {"hi": "{name} ने {period} ये लिया है: {list}, कुल {amount}। और कुछ जोड़ना है?",
              "mr": "{name} ने {period} हे घेतले आहे: {list}, एकूण {amount}. अजून काही जोडायचे का?",
              "en": "{name} has already taken these {period}: {list}, total {amount}. Do you want to add anything else?"},
    "add_more": {"hi": "हाँ, और जोड़ें", "mr": "हो, अजून जोडा", "en": "Yes, add more"},
    "make_now": {"hi": "नहीं, बिल बनाओ", "mr": "नाही, बिल बनवा", "en": "No, create bill"},
    "more_q": {"hi": "{name} के बिल में और क्या जोड़ूँ?", "mr": "{name} च्या बिलात अजून काय जोडू?",
               "en": "What else should I add to {name}'s bill?"},
    "adjusted": {"hi": "{item} का स्टॉक अब {qty}।", "mr": "{item} चा स्टॉक आता {qty}.", "en": "{item} stock is now {qty}."},
    "min_set": {"hi": "ठीक है, {item} {qty} से कम होने पर बताऊँगा।", "mr": "ठीक आहे, {item} {qty} पेक्षा कमी झाल्यावर सांगेन.",
                "en": "OK, I will tell you when {item} goes below {qty}."},
    "no_item": {"hi": "{item} स्टॉक में नहीं मिला।", "mr": "{item} स्टॉकमध्ये सापडले नाही.", "en": "{item} is not in stock."},
    "reminder": {"hi": "ठीक है, {name} को {when} याद दिलाऊँगा। WhatsApp तैयार मिलेगा, भेजना आप दबाएँगे।",
                 "mr": "ठीक आहे, {name} ला {when} आठवण करून देईन. WhatsApp तयार असेल, पाठवा तुम्ही दाबायचे.",
                 "en": "OK, I will remind you about {name} {when}. WhatsApp will be ready; you press Send."},
    "pay_yes": {"hi": "हाँ, {name} का {amount} {app} से {when} आया।", "mr": "हो, {name} चे {amount} {app} मधून {when} आले.",
                "en": "Yes, {name} paid {amount} via {app} {when}."},
    "pay_no": {"hi": "पिछले 7 दिन में {name} का कोई पेमेंट अलर्ट नहीं आया।", "mr": "मागील 7 दिवसांत {name} चे कोणतेही पेमेंट आले नाही.",
               "en": "No payment alert from {name} in the last 7 days."},
    "schemes_for_me": {"hi": "आपके काम के लिए {count} योजनाएँ: {list}। किसी का नाम लेकर पूछिए।",
                       "mr": "तुमच्या व्यवसायासाठी {count} योजना: {list}. नाव घेऊन विचारा.",
                       "en": "{count} schemes for your business: {list}. Ask about any by name."},
    "scheme_unverified": {"hi": "{name} की पक्की जानकारी अभी हमारे पास नहीं है। ऑफिशियल साइट देखें: {url}",
                          "mr": "{name} ची खात्रीशीर माहिती सध्या आमच्याकडे नाही. अधिकृत साइट पहा: {url}",
                          "en": "We do not have verified details of {name} yet. See the official site: {url}"},
    "purchase_q": {"hi": "{supplier}{n} चीज़ें, कुल {amount}। स्टॉक में चढ़ा दूँ?", "mr": "{supplier}{n} वस्तू, एकूण {amount}. स्टॉकमध्ये टाकू?",
                   "en": "{supplier}{n} items, total {amount}. Add to stock?"},
    "which_site": {"hi": "किस साइट का माल? {options}", "mr": "कोणत्या साइटचा माल? {options}", "en": "Which site is this for? {options}"},
    "neg_stock": {"hi": "स्टॉक में सिर्फ़ {qty} बचा था। खरीद लिखना रह गया?", "mr": "स्टॉकमध्ये फक्त {qty} शिल्लक होते. खरेदी लिहायची राहिली?",
                  "en": "Only {qty} was in stock. Did you forget to record a purchase?"},
    "feed_price": {"hi": "{item} का रेट?", "mr": "{item} चा दर?", "en": "Rate of {item}?"},
}
USE_SCAN = {"hi": "बिल की फोटो या PDF ऐप के स्कैन में डालिए।", "mr": "बिलाचा फोटो किंवा PDF ॲपच्या स्कॅनमध्ये टाका.",
            "en": "Add the bill photo or PDF with Scan in the app."}
SCAN_LABEL = {"hi": "स्कैन खोलें", "mr": "स्कॅन उघडा", "en": "Open Scan"}
SCREEN_EMPTY = {"hi": "स्क्रीन पर पढ़ने लायक कुछ नहीं मिला।", "mr": "स्क्रीनवर वाचण्यासारखे काही सापडले नाही.",
                "en": "I can't see anything on the screen to work with."}
WHICH_DOC = {"hi": "किसका बिल या कौन-सी रिपोर्ट चाहिए? (जैसे: Ramesh का स्टेटमेंट, आज की बिक्री)",
             "mr": "कोणाचे बिल किंवा कोणता रिपोर्ट हवा? (उदा. Ramesh चे स्टेटमेंट, आजची विक्री)",
             "en": "Whose bill or which report do you need? (e.g. Ramesh's statement, today's sales)"}
WHEN_LABEL = {"daily": {"hi": "रोज़", "mr": "रोज", "en": "every day"}, "monthly": {"hi": "हर महीने", "mr": "दर महिन्याला", "en": "every month"}}


def _t(key: str, lang: str, **kw) -> str:
    return word(T[key], lang).format(**kw).strip()


def _card(text: str, **kw) -> dict:
    return {"title": text, **kw}


# ── enrichers ─────────────────────────────────────────────────────────────────────────────
SITE_RX = re.compile(r"([\wऀ-ॿ]+)\s+(?:pe|par|site|साइट|पर|वर|ला|pe\s+aaj)\b", re.IGNORECASE)
NOT_SITE = {"aaj", "site", "kal", "yahan", "wahan", "is", "us", "आज", "साइट", "इस", "काम", "kaam", "cement", "maal"}


async def attach_site(c: C, text: str, items: list[dict]) -> None:
    """Contractor: 'Aaj Kothrud pe 12 mazdoor aaye, cement 10 bori laga' → every entry of the
    sentence belongs to site Kothrud (created the first time it is named)."""
    if not profiles.can(c.biz, "sites") or not items:
        return
    sites = await ledger.all_sites(c)
    site = ledger.find_site_in(text, sites)
    if site is None:
        m = SITE_RX.search(text or "")
        if m and m.group(1).lower() not in NOT_SITE and not m.group(1).isdigit():
            site = await ledger.get_or_create_site(c, m.group(1))
    if site is None:
        return
    for it in items:
        it["values"] = {**(it.get("values") or {}), "site_id": site.id, "site": site.name}


HSN_RX = re.compile(r"^\s*(.+?)\s+(?:ka|ki|ke|का|की|के|चा|ची|चे)\s+hsn\s*(?:code|कोड)?\s+(\d{4}|\d{6}|\d{8})\s*$",
                    re.IGNORECASE)


async def set_hsn(c: C, name: str, code: str) -> Out:
    from app.models import Item

    await ledger.sync(c)
    hit = inventory.match(await inventory.items(c), name)
    if hit is None:
        msg = _t("no_item", c.lang, item=name)
        return Out("hsn", speak_text=msg, card=_card(msg), ok=False)
    item = await c.db.get(Item, hit["id"])
    if item is None or item.business_id != c.biz.id:
        msg = _t("no_item", c.lang, item=name)
        return Out("hsn", speak_text=msg, card=_card(msg), ok=False)
    item.hsn = code
    await c.db.commit()
    msg = f"{item.name} · HSN {code}"
    return Out("hsn", speak_text=msg, card=_card(msg), chime=True)


GIVE_MARK = ("ko", "को", "ला")
_LITRE = r"(?:litre|liter|ltr|लीटर|लिटर)"
_LITRES_RX = re.compile(r"(\d+(?:\.\d+)?)\s*" + _LITRE)
_RATE_RX = re.compile(r"(\d+(?:\.\d+)?)\s*(?:(?:rupaye|rupees|rs|₹|रुपये|रुपए)\s*(?:per|prati|प्रति|ka|का|चा|/)?"
                      r"|(?:per|prati|प्रति|ka|का|चा|/))\s*" + _LITRE)
_TOTAL_RX = re.compile(r"(\d+(?:\.\d+)?)\s*(?:rupaye|rupees|rs|₹|रुपये|रुपए|ka|का|चे)(?!\s*(?:per|prati|प्रति|/)?\s*" + _LITRE + ")")


async def milk_delivery(c: C, text: str) -> Out | None:
    """Dairy (U4): 'Ramesh ko 2 litre doodh diya, 60 rupaye litre' → the buyer owes 2 × 60 = ₹120
    (his account, marked as a delivery; he is tagged a buyer). Rate: said now, else his last
    delivery's rate; else ask once. Never booked as a collection (money direction)."""
    if not profiles.can(c.biz, "milk_collection"):
        return None
    low = " ".join(text.lower().split())
    words = low.split(" ")
    i = next((k for k, w in enumerate(words) if w in GIVE_MARK), None)
    m = _LITRES_RX.search(low)
    ledger_reg = next(iter(c.kinds("ledger")), None)
    if not i or not m or ledger_reg is None:
        return None
    raw = " ".join(text.split()).split(" ")  # the name as the owner wrote it ("Suresh", not "suresh")
    src = raw if len(raw) == len(words) else words
    name = " ".join(src[max(0, i - 2):i]).strip(" ,")
    litres = float(m.group(1))
    rate = None
    r = _RATE_RX.search(low, m.end())
    if r:
        rate = float(r.group(1))
    else:
        t = next((x for x in _TOTAL_RX.finditer(low) if float(x.group(1)) != litres), None)
        if t:
            rate = round(float(t.group(1)) / litres, 2)
    person = next(iter(store.match_people(name, c.people)), None)
    if rate is None and person is not None:  # the rate this buyer was last charged (from the books)
        past = [e for e in await store.entries(c.db, c.biz.id, [ledger_reg.id], person_id=person.id)
                if (e.values_json or {}).get("delivery")]
        if past:
            rate = float((max(past, key=lambda e: e.occurred_at).values_json or {}).get("rate") or 0) or None
    if rate is None:
        msg = word({"hi": "किस रेट से? ऐसे बोलिए: '{n} को {l} लीटर, 60 रुपये लीटर'",
                    "mr": "कोणत्या दराने? असे सांगा: '{n} ला {l} लिटर, 60 रुपये लिटर'",
                    "en": "At what rate? Say: '{n} ko {l} litre, 60 rupees a litre'"}, c.lang).format(
            n=name, l=fmt_num(litres))
        return Out("ask_rate", speak_text=msg, card=_card(msg), reopen_mic=8)
    amount = calc.total([{"amount": litres * rate, "values": {}}], "amount").value
    out = await tools.save_entries(c, [{"register_id": ledger_reg.id, "person": name, "amount": amount, "delta": amount,
                                        "values": {"flow": "credit", "delivery": True, "litres": litres, "rate": rate},
                                        "confidence": 1.0}])
    buyer = next(iter(store.match_people(name, c.people)), None)
    if buyer is not None and not buyer.role:
        buyer.role = "buyer"
        await c.db.commit()
    msg = word({"hi": "{n} को {l} लीटर × {r} = {a} (उधार में)", "mr": "{n} ला {l} लिटर × {r} = {a} (उधारीत)",
                "en": "{n}: {l} L × {r} = {a} (on account)"}, c.lang).format(
        n=name, l=fmt_num(litres), r=fmt_money(rate), a=fmt_money(amount))
    out.speak_text, out.intent = msg, "milk_delivery"
    out.card = {**(out.card or {}), "title": msg}
    return out


def feed_to_farmer(c: C, text: str, items: list[dict]) -> None:
    """Dairy (U4/U5): 'Ramesh ko 2 bori dana diya 800' takes the feed out of stock AND books ₹800
    against Ramesh, so his milk slip deducts it. Only with a named person and a price the owner said."""
    if not profiles.can(c.biz, "milk_collection") or not text:
        return
    words = " ".join(text.split()).split(" ")
    i = next((k for k, w in enumerate(words) if w.lower() in GIVE_MARK), None)
    ledger = next(iter(c.kinds("ledger")), None)
    if not i or ledger is None or any(it.get("person") for it in items if c.reg_by_id(it.get("register_id", "")) and
                                       c.reg_by_id(it["register_id"]).kind == "ledger"):
        return
    name = " ".join(words[max(0, i - 2):i]).strip(" ,")
    extra = []
    for it in items:
        reg = c.reg_by_id(it.get("register_id", ""))
        v = it.get("values") or {}
        try:
            qty = float(v.get("qty") or 0)
        except (TypeError, ValueError):
            continue
        if not reg or reg.kind != "quantity" or qty >= 0:
            continue
        amount = float(it.get("amount") or 0) or abs(qty) * float(v.get("rate") or 0)
        if not amount:  # the price the owner said: the number that is not the quantity
            said = [n for n in numbers_in(text) if n != abs(qty)]
            if said:
                each = has_phrase(text.lower(), ("ka ek", "ki ek", "each", "per", "प्रति", "का एक", "एक का", "har ek"))
                amount = said[-1] * abs(qty) if each else said[-1]
        if amount > 0 and name:
            extra.append({"register_id": ledger.id, "person": name, "amount": round(amount, 2),
                          "delta": round(amount, 2), "values": {"flow": "credit", "deduction": "feed",
                                                                 "item": v.get("item", "")}})
    items.extend(extra)


def apply_rate_chart(c: C, items: list[dict]) -> None:
    """Dairy: 'Shankar subah 6 litre, fat 4.2' → rate from the fat chart, amount = litres × rate."""
    for it in items:
        reg = c.reg_by_id(it.get("register_id", ""))
        if not reg or reg.kind != "collection":
            continue
        v = it.get("values") or {}
        fat = v.get("fat")
        try:
            fat = float(fat) if fat not in (None, "") else None
        except (TypeError, ValueError):
            fat = None
        chart = profiles.rate_chart(c.biz, (reg.settings or {}).get("rate_chart"))
        if fat is None or not chart:
            continue
        rate = calc.milk_rate(chart, fat, float((reg.settings or {}).get("rate") or 0))
        litres = float(v.get("litres") or 0)
        it["values"] = {**v, "rate": rate, "rate_from": "chart"}
        it["amount"] = round(litres * rate, 2)
        if it.get("delta"):
            it["delta"] = -it["amount"]


async def negative_stock_note(c: C, items: list[dict]) -> dict | None:
    """After stock goes out: a level below zero means a purchase was probably not written."""
    outs = [it for it in items if (it.get("values") or {}).get("item") and float((it.get("values") or {}).get("qty") or 0) < 0]
    if not outs or not ledger.stock_regs(c):
        return None
    levels = {i["key"]: i for i in await ledger.levels(c)}
    for it in outs:
        m = inventory.match(list(levels.values()), str(it["values"]["item"]))
        if m and m["qty"] < 0:
            before = m["qty"] + abs(float(it["values"]["qty"]))
            return {"label": _t("neg_stock", c.lang, qty=f"{fmt_num(max(before, 0))} {m['unit']}".strip()), "value": "",
                    "tone": "alert", "action": "scan"}
    return None


# ── the bill agent ────────────────────────────────────────────────────────────────────────
def _doc_kind(c: C, low: str) -> str | None:
    if has_phrase(low, LABOUR_W) and profiles.can(c.biz, "labour_attendance"):
        return "labour_bill"
    if has_phrase(low, QUOTE_W) and profiles.can(c.biz, "quotation"):
        return "quotation"
    if has_phrase(low, STATEMENT_W):
        return "statement"
    if has_phrase(low, BILL_W):
        return docflow.default_kind(c)
    return None


NAME_RX = re.compile(r"^(?:(?:ab|abhi|zara|please|ek)\s+)?(?P<name>.+?)\s+(?:ka|ki|ke|का|की|के|चे|चा|ची|साठी|ला|for)\s", re.IGNORECASE)
EN_NAME_RX = re.compile(r"\b(?:bill|invoice|statement|quotation|receipt)\s+(?:for|of)\s+(?P<name>[^\d,.!?]+?)[\s.!?]*$",
                        re.IGNORECASE)
NOT_NAMES = {"is","iss", "aaj", "kal", "is hafte", "is week", "is month", "is mahine", "इस", "आज", "कल", "इस हफ्ते",
             "इस महीने", "this", "this week", "today", "mera", "apna", "sab", "sabka", "sabhi", "is quotation"}


def _name(c: C, text: str) -> tuple[str | None, bool]:
    low = text.strip().lower()
    words = set(re.findall(r"[\wऀ-ॿ]+", low))
    if words & CONTEXT_PRONOUNS:
        return None, True
    # English puts the name last: "create the bill for Harshad", "make an invoice for Ramesh Patil".
    m = EN_NAME_RX.search(text.strip()) or NAME_RX.search(text.strip())
    if not m:
        return None, False
    name = m.group("name").strip(" ,.")
    name = re.sub(r"\b(ji|जी|bhai|भाई|saheb|साहेब)$", "", name, flags=re.IGNORECASE).strip()
    for mon in calc.MONTHS:
        name = re.sub(rf"\s+{re.escape(mon)}$", "", name, flags=re.IGNORECASE)
    if not name or name.lower() in NOT_NAMES or any(ch.isdigit() for ch in name) or len(name.split()) > 3:
        return None, False
    return name, False


async def _who(c: C, pending: dict) -> Out:
    people = await tools.recent_people(c, None, 3)
    opts = [p.name for p in people]
    c.session["pending"] = {**pending, "type": "fx_doc", "slot": "fx_person", "options": opts}
    q = _t("who", c.lang, options=join_options(opts, c.lang) if opts else "")
    return tools.followup(c, "ask_person", q, opts)


async def doc_start(c: C, name: str | None, is_ctx: bool, kind: str, period_text: str = "") -> Out:
    """'Ramesh ka bill banao' / 'Meena ka bill' / 'Patil ji ka quotation' / 'is hafte ka labour bill'."""
    period = docflow.parse_period(period_text, "week" if kind == "labour_bill" else "today")
    if kind == "labour_bill":
        doc = await docflow.labour_week(c, period, period_text)
        if doc is None:
            msg = docflow._s("labour_none", c.lang, period=docflow.period_label(period, c.lang))
            return Out("labour_bill", speak_text=msg, card=_card(msg))
        return docflow.doc_card(c, doc, docflow.ready_text(c, doc))
    if kind == "statement":
        pname = name or (c.ctx.chat_title if is_ctx else None)
        return await tools.statement(c, pname, False, period["key"].split(":")[0] if period["key"] != "range" else "month",
                                     int(period["key"].split(":")[1]) if period["key"].startswith("month:") else None)
    pending = {"type": "fx_doc", "kind": kind, "period_text": period_text}
    if not name and is_ctx:
        name = c.ctx.chat_title or None
    if not name:
        if kind == "quotation":
            c.session["pending"] = {**pending, "slot": "fx_items", "person": None}
            q = _t("quote_items_q", c.lang)
            return tools.followup(c, "ask_items", q, [])
        return await _who(c, pending)
    found = store.match_people(name, c.people)
    if len(found) > 1 and found[0].name.lower() != name.lower():
        opts = [p.name for p in found[:3]]
        c.session["pending"] = {**pending, "slot": "fx_person", "options": opts}
        q = say("ask_person", c.lang, options=join_options(opts, c.lang))
        return tools.followup(c, "ask_person", q, opts)
    person = found[0] if found else await store.get_or_create_person(c.db, c.biz, name, c.people)
    return await _doc_for(c, person, kind, period, pending)


async def _doc_for(c: C, person, kind: str, period: dict, pending: dict) -> Out:
    if kind == "quotation":
        c.session["pending"] = {**pending, "slot": "fx_items", "person": person.name}
        return tools.followup(c, "ask_items", _t("quote_items_q", c.lang), [])
    act = await docflow.find_activity(c, person, period, kind)
    if act["lines"]:
        missing = [l["name"] for l in act["lines"] if l.get("rate") is None]
        if missing:
            c.session["pending"] = {**pending, "slot": "fx_price", "person": person.name, "lines": act["lines"],
                                    "advance": act["advance"], "notes": act["notes"], "item": missing[0]}
            return tools.followup(c, "ask_price", say("ask_rate", c.lang, item=missing[0]), [])
        if kind in ("tailor_bill", "order_slip"):
            return await _make_from_lines(c, kind, person, act["lines"], act["advance"], act["notes"], period)
        res = calc.doc_totals(act["lines"], 0, 0, 0)
        listing = ", ".join(f"{l['name']} {fmt_num(l['qty'])} {l.get('unit') or ''}".strip() for l in act["lines"][:4])
        opts = [_t("add_more", c.lang), _t("make_now", c.lang)]
        c.session["pending"] = {**pending, "slot": "fx_confirm", "person": person.name, "lines": act["lines"],
                                "advance": act["advance"], "notes": act["notes"], "options": opts}
        q = _t("found", c.lang, name=person.name, period=docflow.period_label(period, c.lang), list=listing,
               amount=fmt_money(res.lines[-1]["gross"]))
        return tools.followup(c, "confirm_activity", q, opts,
                              card={"title": q, "lines": [{"label": f"{fmt_num(l['qty'])} × {l['name']}",
                                                           "value": fmt_money(l["amount"])} for l in res.lines if "name" in l]})
    if kind in ("tailor_bill", "order_slip"):
        c.session["pending"] = {**pending, "slot": "fx_items", "person": person.name}
        q = docflow._s("no_orders", c.lang, name=person.name)
        return tools.followup(c, "ask_items", q, [])
    c.session["pending"] = {**pending, "slot": "fx_items", "person": person.name}
    return tools.followup(c, "ask_items", _t("items_q", c.lang, name=person.name), [])


async def _make_from_lines(c: C, kind: str, person, lines: list[dict], advance: float, notes: list, period: dict,
                           book: bool = False) -> Out:
    doc = await docflow.create(c, kind, person, lines, "quotation" if kind == "quotation" else "draft", advance=advance,
                               data={"notes": notes, "period_label": docflow.period_label(period, c.lang)})
    if kind not in docflow.BOOKABLE and kind != "quotation":
        doc.status = "final"  # made from entries that are already in the books
    elif book and person and any(not l.get("source_entry_id") for l in lines):
        # Items added to what the customer already took: booked now (on their account, the new
        # goods leave the stock); the lines already in the books are not booked again.
        doc = await docflow.finalize(c, doc, "voice", payment="credit")
    await c.db.commit()
    c.session["pending"] = None
    return docflow.doc_card(c, doc, docflow.ready_text(c, doc))


async def _items_answer(c: C, p: dict, text: str) -> Out | None:
    """'aata 5 kilo, tel 1 litre' as the answer to 'kya-kya liya tha?'."""
    # The answer names no customer: put the bill's own customer in front so a quantity is never read
    # as part of a name ("3 biscuit" with a dummy "x ko" became an item "x biscuit" at ₹3).
    who = (p.get("person") or "grahak").strip()
    _, raw = billing._rules_items(c, f"{who} ko {text}") if not text.lower().startswith(("bill", "बिल")) else billing._rules_items(c, text)
    if not raw:
        got = await billing._ai_items(c, text, await inventory.items(c)) if billing.settings.ai_enabled else None
        raw = got[1] if got else []
    if not raw:
        return None
    said = set(numbers_in(text))
    items = []
    for it in raw:
        q = it.get("qty")
        try:
            q = float(q) if q not in (None, "") else 1.0
        except (TypeError, ValueError):
            q = 1.0
        if q != 1.0 and q not in said:
            q = 1.0
        price = it.get("price")
        price = float(price) if isinstance(price, (int, float)) and float(price) in said else None
        items.append({"name": it["name"], "qty": q, "unit": it.get("unit") or "", "price": price})
    kind = p.get("kind") or docflow.default_kind(c)
    c.session["pending"] = None
    if p.get("base") is not None:
        return await _add_to_activity(c, p, kind, items)
    if kind in ("sale_bill", "buyer_bill"):
        # The existing bill path: prices from stock (asked once), then "udhaar ya paise mile?".
        return await tools.make_bill(c, p.get("person"), False, items, 0.0)
    lines = [{"name": i["name"], "qty": i["qty"], "unit": i["unit"], "rate": i["price"]} for i in items]
    person = None
    if p.get("person"):
        found = store.match_people(p["person"], c.people)
        person = found[0] if found else await store.get_or_create_person(c.db, c.biz, p["person"], c.people)
    stock = await inventory.items(c)
    for l in lines:
        if l["rate"] is None:
            l["rate"] = await docflow.price_for(c, kind, l["name"], stock)
    missing = [l["name"] for l in lines if l["rate"] is None]
    if missing:
        c.session["pending"] = {**p, "slot": "fx_price", "person": person.name if person else None, "lines": lines,
                                "advance": 0, "notes": [], "item": missing[0], "fresh": True}
        return tools.followup(c, "ask_price", say("ask_rate", c.lang, item=missing[0]), [])
    return await _make_from_lines(c, kind, person, lines, 0.0, [], docflow.parse_period(p.get("period_text", "")))


async def _add_to_activity(c: C, p: dict, kind: str, items: list[dict]) -> Out:
    """Today's lines already in the books + the items the owner added → one bill."""
    found = store.match_people(p.get("person") or "", c.people)
    person = found[0] if found else None
    stock = await inventory.items(c)
    lines = [dict(l) for l in p["base"]]
    for i in items:
        rate = i["price"] if i["price"] is not None else await docflow.price_for(c, kind, i["name"], stock)
        lines.append({"name": i["name"], "qty": i["qty"], "unit": i["unit"], "rate": rate})
    missing = [l["name"] for l in lines if l.get("rate") is None]
    if missing:
        c.session["pending"] = {**p, "slot": "fx_price", "lines": lines, "item": missing[0], "book": True}
        c.session["pending"].pop("base", None)
        return tools.followup(c, "ask_price", say("ask_rate", c.lang, item=missing[0]), [])
    return await _make_from_lines(c, kind, person, lines, p.get("advance", 0), p.get("notes") or [],
                                  docflow.parse_period(p.get("period_text", "")), book=True)


async def resolve(c: C, p: dict, text: str) -> Out | None:
    """Answers to this module's questions. None = not an answer (treated as a new request).

    A greeting, thanks or "how are you" never answers a question: "kiska bill?" → "how are
    you" must not create a customer called "how are you"."""
    slot = p.get("slot")
    low = text.lower()
    chat = is_small_talk(text) and not is_yes(text) and not is_no(text)
    if slot == "fx_person":
        idx = _match_opt(text, p.get("options") or [])
        name = (p.get("options") or [])[idx] if idx >= 0 else (
            text.strip() if len(text.split()) <= 3 and not numbers_in(text) and not chat else None)
        if not name:
            return None
        c.session["pending"] = None
        return await doc_start(c, name, False, p.get("kind") or docflow.default_kind(c), p.get("period_text", ""))
    if slot == "fx_confirm":
        # "Harshad already took these today. Add anything else?" Yes / add more → what else; No /
        # "bill banao" → the bill from what is in the books; items said straight away are added.
        idx = _match_opt(text, p.get("options") or []) if p.get("options") else -1
        make = idx == 1 or (has_phrase(low, BILL_W) and has_phrase(low, MAKE_W)) or (idx < 0 and is_no(text))
        if not make and (idx == 0 or is_yes(text)):
            if idx < 0 and numbers_in(text):  # "haan, 2 Maggi bhi": the items came with the yes
                out = await _items_answer(c, {**p, "base": p["lines"]}, text)
                if out is not None:
                    return out
            c.session["pending"] = {**p, "slot": "fx_items", "base": p["lines"]}
            return tools.followup(c, "ask_items", _t("more_q", c.lang, name=p.get("person") or ""), [])
        if not make:
            return None if chat else await _items_answer(c, {**p, "base": p["lines"]}, text)
        found = store.match_people(p["person"], c.people)
        person = found[0] if found else None
        return await _make_from_lines(c, p.get("kind") or docflow.default_kind(c), person, p["lines"], p.get("advance", 0),
                                      p.get("notes") or [], docflow.parse_period(p.get("period_text", "")))
    if slot == "fx_items":
        return None if chat else await _items_answer(c, p, text)
    if slot == "fx_price":
        nums = numbers_in(text)
        if not nums:
            return None
        kind = p.get("kind") or docflow.default_kind(c)
        await docflow.remember_price(c, kind, p["item"], nums[0])
        lines = p["lines"]
        for l in lines:
            if l["name"] == p["item"] and l.get("rate") is None:
                l["rate"] = nums[0]
        missing = [l["name"] for l in lines if l.get("rate") is None]
        if missing:
            c.session["pending"] = {**p, "lines": lines, "item": missing[0]}
            return tools.followup(c, "ask_price", say("ask_rate", c.lang, item=missing[0]), [])
        person = None
        if p.get("person"):
            found = store.match_people(p["person"], c.people)
            person = found[0] if found else None
        c.session["pending"] = None
        return await _make_from_lines(c, kind, person, lines, p.get("advance", 0), p.get("notes") or [],
                                      docflow.parse_period(p.get("period_text", "")), book=bool(p.get("book")))
    if slot == "fx_doc_price":
        nums = numbers_in(text)
        if not nums:
            return None
        doc = await docflow.get(c, p["doc_id"])
        await docflow.remember_price(c, doc.kind or "sale_bill", p["item"], nums[0])
        c.session["pending"] = None
        idx = next((i for i, l in enumerate(doc.lines_json or []) if l["name"] == p["item"]), -1)
        return await _edit(c, doc, ops=[{"op": "set_rate", "index": idx, "value": nums[0]}])
    if slot == "fx_purchase":
        if is_no(text):
            c.session["pending"] = None
            return Out("cancelled", speak_text=say("cancelled", c.lang), card=_card(say("cancelled", c.lang)))
        site_name = None
        if p.get("ask_site"):
            sites = await ledger.all_sites(c)
            s = ledger.find_site_in(text, sites)
            idx = _match_opt(text, p.get("options") or [])
            site_name = s.name if s else ((p.get("options") or [])[idx] if idx >= 0 else None)
            if not site_name and not is_yes(text) and len(text.split()) <= 3 and not chat:
                site_name = text.strip()
            if not site_name:
                return None
        elif not is_yes(text):
            return None
        c.session["pending"] = None
        body = {**p["body"], **({"site_name": site_name} if site_name else {})}
        try:
            res = await scan.confirm_purchase(c, body)
        except scan.SheetError as e:
            return Out("purchase", speak_text=str(e), card=_card(str(e), tone="alert"), ok=False)
        return Out("purchase_saved", output_mode="card", speak_text=res["speak_text"],
                   card=_card(res["speak_text"], value=res["total_display"], working=res["working"], tone="owed",
                              purchase_id=res["purchase_id"]),
                   actions=[tools.action(c, "undo")], chime=True)
    return None


def _match_opt(text: str, opts: list[str]) -> int:
    from app.services.orchestrator import match_option
    return match_option(text, opts)


async def _edit(c: C, doc, text: str = "", ops: list[dict] | None = None) -> Out:
    doc, missing = await docflow.edit(c, doc, text, ops)
    if missing:
        c.session["pending"] = {"type": "fx_doc", "slot": "fx_doc_price", "doc_id": doc.id, "item": missing[0]}
        return tools.followup(c, "ask_price", say("ask_rate", c.lang, item=missing[0]), [])
    return docflow.doc_card(c, doc, docflow.edited_text(c, doc))


# ── screen (bubble) ───────────────────────────────────────────────────────────────────────
async def screen_doc(c: C) -> dict | None:
    """What is on the screen, read as TEXT at the bubble tap. The bubble takes no screenshots:
    bill photos and PDFs go through Scan in the app."""
    text = c.ctx.visible_text or c.ctx.selected_text or c.ctx.last_message or ""
    if text.strip():
        return await scan.extract(c, None, text)
    return None


async def screen_action(c: C, action: str, said: str) -> Out:
    ext = await screen_doc(c)
    if ext is None:
        # Nothing on screen to work with: say so, and what would help (not "didn't understand").
        if action == "stock":  # a bill photo / PDF: the app's Scan reads it, with a review step
            msg = word(SCREEN_EMPTY, c.lang) + " " + word(USE_SCAN, c.lang)
            return Out("screen_empty", speak_text=msg, card=_card(msg),
                       actions=[{"id": "open_route", "route": "/scan", "label": word(SCAN_LABEL, c.lang)}])
        msg = word(SCREEN_EMPTY, c.lang) + " " + word(WHICH_DOC, c.lang)
        return Out("screen_empty", speak_text=msg, card=_card(msg), reopen_mic=6)
    if action == "stock":
        if ext.get("needs_ai"):
            msg = say("ai_off", c.lang)
            return Out("ai_off", speak_text=msg, card=_card(msg), ok=False,
                       actions=[{"id": "open_route", "route": "/scan",
                                 "label": word({"hi": "हाथ से भरें", "mr": "हाताने भरा", "en": "Fill by hand"}, c.lang)}])
        return await purchase_from(c, ext, said)
    if action == "bill":
        text = ext.get("text") or c.ctx.visible_text or c.ctx.last_message or ""
        name = c.ctx.chat_title or None
        _, raw = billing._rules_items(c, text)
        if not raw and billing.settings.ai_enabled:
            got = await billing._ai_items(c, text, await inventory.items(c))
            raw = got[1] if got else []
        lines = [{"name": l.get("item") or l.get("name"), "qty": l.get("qty") or 1, "unit": l.get("unit") or "",
                  "price": None} for l in (ext.get("lines") or [])] or \
                [{"name": r["name"], "qty": r.get("qty") or 1, "unit": r.get("unit") or "", "price": None} for r in raw]
        lines = [l for l in lines if l["name"]]
        if not lines:
            return await doc_start(c, name, False, docflow.default_kind(c))
        return await tools.make_bill(c, name, False, lines, 0.0)
    from app.services import skills_engine
    return await skills_engine.explain_text(c)


async def purchase_from(c: C, ext: dict, said: str) -> Out:
    """A supplier bill read from the screen text → the purchase summary, saved after haan."""
    rev = await scan.review(c, ext, "")
    if rev["duplicate"]:
        msg = word({"hi": "ये बिल पहले से डाला हुआ है।", "mr": "हे बिल आधीच टाकले आहे.", "en": "This bill is already entered."}, c.lang)
        return Out("purchase_duplicate", speak_text=msg, card=_card(msg, tone="alert"))
    if not rev["lines"]:
        msg = word({"hi": "बिल में कोई लाइन नहीं पढ़ पाया। हाथ से भर दीजिए।", "mr": "बिलातील ओळी वाचता आल्या नाहीत. हाताने भरा.",
                    "en": "Could not read any line on the bill. Please fill it in."}, c.lang)
        return Out("purchase", speak_text=msg, card=_card(msg),
                   actions=[{"id": "open_route", "route": "/scan", "label": "OK"}])
    body = {"scan_id": "", "supplier": rev["supplier"].get("name") or "", "bill_no": rev["bill_no"],
            "bill_date": rev["bill_date"], "bill_total": rev["bill_total"], "paid": rev["paid"],
            "lines": [{"item": l["match"] or l["item"], "qty": l["qty"], "unit": l["unit"], "rate": l["rate"],
                       "amount": l["printed_amount"], "raw_text": l["raw_text"], "confidence": l["confidence"]}
                      for l in rev["lines"]]}
    sup = f"{rev['supplier'].get('name')} से " if rev["supplier"].get("name") and base_lang(c.lang) == "hi" else \
        (f"{rev['supplier'].get('name')}: " if rev["supplier"].get("name") else "")
    lines = [{"label": f"{fmt_num(l['qty'])} {l['unit']} {l['match'] or l['item']}".strip(), "value": fmt_money(l["amount"]),
              "tone": "alert" if l["uncertain"] else "neutral"} for l in rev["lines"][:15]]
    uncertain = [l for l in rev["lines"] if l["uncertain"]]
    q = _t("purchase_q", c.lang, supplier=sup, n=len(rev["lines"]), amount=rev["total_display"])
    if uncertain:
        q += " " + word({"hi": "{n} लाइन पक्की नहीं: {names}।", "mr": "{n} ओळी खात्रीच्या नाहीत: {names}.",
                         "en": "{n} lines are unsure: {names}."}, c.lang).format(
            n=len(uncertain), names=", ".join(l["item"] for l in uncertain[:3]))
    site_in_text = ledger.find_site_in(said, await ledger.all_sites(c)) if rev["ask_site"] else None
    ask_site = rev["ask_site"] and site_in_text is None
    if site_in_text:
        body["site_id"] = site_in_text.id
    opts = [x["name"] for x in rev["sites"]][:4] if ask_site else [word(tools.ACTION_LABELS["confirm"], c.lang),
                                                                   word(tools.ACTION_LABELS["cancel"], c.lang)]
    if ask_site:
        q = f"{q} {_t('which_site', c.lang, options=join_options(opts, c.lang) if opts else '')}"
    c.session["pending"] = {"type": "fx_purchase", "slot": "fx_purchase", "body": body, "ask_site": ask_site, "options": opts}
    out = tools.followup(c, "purchase_review", q, opts,
                         card={"title": q, "value": rev["total_display"], "lines": lines, "tone": "neutral"})
    out.actions = [{"id": "open_route", "route": "/scan",
                    "label": word({"hi": "देखें / बदलें", "mr": "पहा / बदला", "en": "Review / edit"}, c.lang)}]
    return out


# ── entry points ──────────────────────────────────────────────────────────────────────────
async def before_plan(c: C, text: str) -> Out | None:
    """Short, unambiguous voice edits of the bill that is open ("tel 2 litre karo", "pakka karo").

    Only this conversation's open bill is handled here; requests about the screen are decided by
    the planner (read_screen) or, without AI, by `rules`. With AI on, a longer sentence is left to the planner even when a bill is open: "Ramesh ko
    message bhej do" must not finalise the bill, "Ramesh ka udhaar kitna hai" must not set the
    payment to credit."""
    low = text.lower().strip()
    doc_id = c.session.get("doc")
    if not doc_id or is_pure_small_talk(text):
        return None
    try:
        doc = await docflow.get(c, doc_id)
    except Exception:
        doc = None
        c.session["doc"] = None
    if doc is None or doc.status == "cancelled":
        return None
    short = len(low.split()) <= (6 if billing.settings.ai_enabled else 12)
    if has_phrase(low, FINAL_W) and not numbers_in(low) and short:
        doc = await docflow.finalize(c, doc, "voice")
        return docflow.doc_card(c, doc, word({"hi": "बिल पक्का। भेजने के लिए Share दबाइए।",
                                              "mr": "बिल पक्के. पाठवण्यासाठी Share दाबा.",
                                              "en": "Bill final. Press Share to send it."}, c.lang))
    ops = docflow.parse_edit(text, doc.lines_json or []) if short else []
    if ops and doc.kind != "labour_bill":
        return await _edit(c, doc, ops=ops)
    return None


def recurring_reminder(text: str) -> bool:
    """'Har Monday Ramesh ko yaad dilao' (a payment reminder to a customer), not an owner to-do."""
    low = text.lower()
    return bool(re.search(r"\b(har|हर|every|roz|रोज|दर)\b", low)) and bool(re.search(r"\s(?:ko|को|ला)\s", f" {low} "))


async def screen_route(c: C, text: str) -> Out | None:
    """Spoken command + the screen text → one action. None when the words name none of them."""
    low = text.lower()
    if has_phrase(low, STOCK_IN_W) or "site ka maal" in low or "साइट का माल" in low:
        return await screen_action(c, "stock", text)
    if has_phrase(low, SCREEN_BILL_W):
        return await screen_action(c, "bill", text)
    if has_phrase(low, ["samjhao", "samjha", "explain", "समझाओ", "समजाव", "kya likha", "padh ke sunao"]):
        return await screen_action(c, "explain", text)
    if has_phrase(low, ACCOUNT_W):
        return await payment_to_account(c, text)
    if has_phrase(low, MEASURE_W) and profiles.can(c.biz, "orders_with_measurements"):
        return await measurements_from_screen(c, text)
    return None


async def payment_to_account(c: C, text: str) -> Out:
    """'Ise Ramesh ke khate mein daalo' on a payment message: amount from the screen text, saved after haan."""
    ext = await screen_doc(c)
    amount = None
    payer = ""
    if ext and ext.get("payment") and ext["payment"].get("amount"):
        amount, payer = ext["payment"]["amount"], ext["payment"].get("payer") or ""
    else:
        parsed = finance.parse_upi((ext or {}).get("text") or c.ctx.visible_text or "")
        if parsed:
            amount, payer = parsed["amount"], parsed["payer"]
    name, is_ctx = _name(c, text)
    m = re.search(r"(?:ise|isko|ye|इसे)?\s*([\wऀ-ॿ]+(?:\s+[\wऀ-ॿ]+)?)\s+(?:ke|के|च्या)\s+(?:khate|khaate|खाते|खात्यात)", text, re.I)
    if m:
        name = m.group(1).strip()
    name = name or payer or (c.ctx.chat_title if is_ctx else None)
    if not amount:
        msg = word({"hi": "स्क्रीन पर रकम नहीं मिली।", "mr": "स्क्रीनवर रक्कम सापडली नाही.", "en": "No amount found on the screen."}, c.lang)
        return Out("not_understood", speak_text=msg, card=_card(msg))
    reg = c.reg("udhaar") or next(iter(c.kinds("ledger")), None)
    if reg is None or not name:
        return Out("not_understood", speak_text=say("not_understood", c.lang))
    item = {"register_id": reg.id, "person": name, "amount": amount, "delta": -amount,
            "values": {"flow": "in", "payment": "upi", "note": "UPI screenshot"}, "confidence": 0.5}
    return await tools.propose_entries(c, [item], spoken_check=True)  # always asks haan first


async def measurements_from_screen(c: C, text: str) -> Out:
    ext = await screen_doc(c)
    meas = (ext or {}).get("measurements") or {}
    reg = next(iter(c.kinds("measure")), None)
    if reg is None or not any(isinstance(v, (int, float)) for v in meas.values()):
        return Out("not_understood", speak_text=say("not_understood", c.lang))
    name, _ = _name(c, text)
    m = re.search(r"([\wऀ-ॿ]+)\s+(?:ke|के|का|चे|चा)\s+(?:naap|नाप|माप)", text, re.I)
    name = (m.group(1) if m else name) or meas.get("name") or c.ctx.chat_title
    values = {k: v for k, v in meas.items() if k != "name" and isinstance(v, (int, float))}
    item = {"register_id": reg.id, "person": name, "amount": 0, "delta": 0, "values": values, "confidence": 0.5}
    return await tools.propose_entries(c, [item], spoken_check=True)


BUDGET_RX = re.compile(r"^\s*(.+?)\s+(?:ka|ki|का|की|चा|चे)\s+(?:budget|बजट|बजेट)")
SITE_SUMMARY_W = ("ka hisaab", "ka hisab", "ka kharcha", "ki report", "ka summary", "का हिसाब", "का खर्चा",
                  "की रिपोर्ट", "चा हिशोब", "चा खर्च", "site summary", "site report")
SITE_PERIODS = {"today": {"hi": "आज", "mr": "आज", "en": "today"}, "yesterday": {"hi": "कल", "mr": "काल", "en": "yesterday"},
                "week": {"hi": "इस हफ्ते", "mr": "या आठवड्यात", "en": "this week"},
                "month": {"hi": "इस महीने", "mr": "या महिन्यात", "en": "this month"},
                "all": {"hi": "अब तक", "mr": "आतापर्यंत", "en": "so far"}}


MEASURE_ASK_W = ("measurement", "measurements", "naap", "nap", "नाप", "माप", "maap")


def _named_person(c: C, low: str) -> bool:
    return any(p.name.lower() in low for p in c.people if p.name)


MILK_GIVE_W = ("deliver", "delivery", "diya", "diye", "di", "दिया", "दिए", "दिले", "becha", "बेचा", "विकले", "bheja", "भेजा")
ORDER_READY_W = ("ready", "taiyar", "tayyar", "taiyaar", "तैयार", "तयार", "ban gaya", "ban gayi", "बन गया", "बन गई",
                 "silai ho gayi", "सिलाई हो गई")
ORDER_DELIVERED_W = ("delivered", "de diya", "de diye", "de di", "दे दिया", "दे दिए", "दे दी", "dilivar", "le gaya",
                     "le gayi", "ले गया", "ले गई", "दिला", "दिले", "नेला", "नेले")
OWNER_MARK = ("ka", "ki", "ke", "का", "की", "के", "चा", "ची", "चे", "चं")
STATUS_WORD = {"ready": {"hi": "तैयार", "mr": "तयार", "en": "ready"},
               "delivered": {"hi": "दे दिया", "mr": "दिले", "en": "delivered"}}


ORDINALS = {"pehla": 1, "pahla": 1, "first": 1, "पहला": 1, "पहिला": 1, "doosra": 2, "dusra": 2, "second": 2,
            "दूसरा": 2, "दुसरा": 2, "teesra": 3, "tisra": 3, "third": 3, "तीसरा": 3, "तिसरा": 3,
            "last": -1, "aakhri": -1, "आखिरी": -1, "शेवटचा": -1}


async def order_status(c: C, name: str, item: str, status: str, nth: int = 0) -> Out | None:
    """Tailor (U4): 'Rahul ka shirt ready hai' / 'Rahul ka blouse de diya' marks that customer's latest
    open order (of that item, when named) ready or delivered. None = not an order of this business."""
    regs = [r.id for r in c.kinds("order")]
    if not regs or status not in STATUS_WORD:
        return None
    people = store.match_people(name, c.people) if name else []
    if len(people) != 1:
        return None
    rows = [e for e in await store.entries(c.db, c.biz.id, regs, person_id=people[0].id)]
    open_rank = {"pending": 0, "ready": 1}
    rows = [e for e in rows if (e.values_json or {}).get("status", "pending") in open_rank
            and open_rank[(e.values_json or {}).get("status", "pending")] < open_rank.get(status, 2)
            and (not item or str((e.values_json or {}).get("item", "")).lower() == item.lower())]
    if not rows:
        msg = word({"hi": "{p} का कोई खुला ऑर्डर नहीं मिला", "mr": "{p} ची कोणतीही बाकी ऑर्डर सापडली नाही",
                    "en": "No open order of {p}"}, c.lang).format(p=people[0].name)
        return Out("order_status", speak_text=msg, card=_card(msg), ok=False)
    rows = sorted(rows, key=lambda x: x.occurred_at)
    if nth and not (-len(rows) <= (nth - 1 if nth > 0 else nth) < len(rows)):
        msg = word({"hi": "{p} के इतने खुले ऑर्डर नहीं हैं ({n})", "mr": "{p} च्या इतक्या बाकी ऑर्डर नाहीत ({n})",
                    "en": "{p} has only {n} open order(s)"}, c.lang).format(p=people[0].name, n=len(rows))
        return Out("order_status", speak_text=msg, card=_card(msg), ok=False)
    # "doosra order" = the second open order by date; none said = the newest
    e = rows[(nth - 1 if nth > 0 else nth)] if nth else rows[-1]
    e.values_json = {**(e.values_json or {}), "status": status}
    await c.db.commit()
    msg = f"{people[0].name} · {(e.values_json or {}).get('item', '')} · {word(STATUS_WORD[status], c.lang)}"
    return Out("order_status", speak_text=msg, card=_card(msg), chime=True)


def _order_said(c: C, text: str) -> tuple[str, str, str, int] | None:
    """(person, item, status, nth) from 'Rahul ka shirt ready hai' / 'Rahul ka doosra order de diya';
    None when it is not an order update."""
    low = " ".join(text.lower().split())
    status = "delivered" if has_phrase(low, ORDER_DELIVERED_W) else "ready" if has_phrase(low, ORDER_READY_W) else ""
    if not status or numbers_in(low):
        return None
    words = low.replace(",", " ").split()
    i = next((k for k, w in enumerate(words) if w in OWNER_MARK), None)
    if not i:
        return None
    items = {str(x).lower() for r in c.kinds("order") for x in r.spec.get("items", [])}
    item = next((w for w in words[i + 1:] if w in items), "")
    nth = next((ORDINALS[w] for w in words[i + 1:] if w in ORDINALS), 0)
    return " ".join(words[:i]), item, status, nth


async def site_summary(c: C, text: str, period: str = "month") -> Out | None:
    """Contractor (U4): one site's labour days, expenses, client payments received and material used
    in a period, from the entries that carry the site (entries.site_id). Every figure from calc."""
    if not profiles.can(c.biz, "sites"):
        return None
    site = ledger.find_site_in(text, await ledger.all_sites(c))
    if site is None:
        return None
    start, end = calc.period_range(period)
    rows = [e for e in await store.entries(c.db, c.biz.id, start=start, end=end)
            if e.site_id == site.id or (e.values_json or {}).get("site_id") == site.id]
    by_kind: dict[str, list[dict]] = {}
    for e in rows:
        reg = c.reg_by_id(e.register_id)
        if reg:
            by_kind.setdefault(reg.kind, []).append(store.as_dict(e))
    days = calc.person_days(by_kind.get("attendance", []))
    spent = calc.total(by_kind.get("money", []), "amount")
    received = calc.total([{**r, "amount": -r["delta"]} for r in by_kind.get("ledger", []) if r["delta"] < 0], "amount")
    used: dict[str, float] = {}
    for r in by_kind.get("quantity", []):
        q = float(r["values"].get("qty") or 0)
        if q < 0:
            key = f"{r['values'].get('item', '')} {r['values'].get('unit', '')}".strip()
            used[key] = used.get(key, 0.0) + -q
    L = c.lang
    lines = [{"label": word({"hi": "मजदूर दिन", "mr": "मजूर दिवस", "en": "Labour days"}, L), "value": fmt_num(days)},
             {"label": word({"hi": "खर्चा", "mr": "खर्च", "en": "Spent"}, L), "value": fmt_money(spent.value)},
             {"label": word({"hi": "क्लाइंट से मिला", "mr": "क्लायंटकडून मिळाले", "en": "Received from client"}, L),
              "value": fmt_money(received.value)}]
    lines += [{"label": k, "value": fmt_num(v)} for k, v in list(used.items())[:4]]
    if site.budget:  # budget vs everything spent on this site so far (not only this period)
        all_money = [store.as_dict(e) for e in await store.entries(c.db, c.biz.id)
                     if (e.site_id == site.id or (e.values_json or {}).get("site_id") == site.id)
                     and getattr(c.reg_by_id(e.register_id), "kind", "") == "money"]
        so_far = calc.total(all_money, "amount").value
        pct = round(100 * so_far / site.budget)
        lines.append({"label": word({"hi": "बजट", "mr": "बजेट", "en": "Budget"}, L),
                      "value": f"{fmt_money(so_far)} / {fmt_money(site.budget)} ({pct}%)",
                      "tone": "alert" if so_far > site.budget else "neutral"})
    per = word(SITE_PERIODS.get(period, SITE_PERIODS["month"]), L)
    msg = word({"hi": "{s} ({p}): {d} मजदूर दिन, खर्चा {x}, मिला {r}", "mr": "{s} ({p}): {d} मजूर दिवस, खर्च {x}, मिळाले {r}",
                "en": "{s} ({p}): {d} labour days, spent {x}, received {r}"}, L).format(
        s=site.name, p=per, d=fmt_num(days), x=fmt_money(spent.value), r=fmt_money(received.value))
    return Out("site_summary", speak_text=msg, card=_card(f"{site.name} · {per}", lines=lines, working=spent.working))


async def rules(c: C, text: str) -> Out | None:
    """The no-AI path for the finale requests. None = not one of them."""
    low = " ".join(text.lower().split())
    if c.kinds("measure") and has_phrase(low, MEASURE_ASK_W) and not numbers_in(low) and not _named_person(c, low):
        # "Customer ki measurement save karo": whose, and which sizes? (one question, no guessing)
        q = word({"hi": "किसका नाप? नाम और नाप बोलिए, जैसे 'राहुल छाती 38 लंबाई 28'",
                  "mr": "कोणाचे माप? नाव आणि माप सांगा, उदा. 'राहुल छाती 38 लांबी 28'",
                  "en": "Whose measurements? Say the name and sizes, like 'Rahul chest 38 length 28'"}, c.lang)
        return Out("ask_person", speak_text=q, card=_card(q), reopen_mic=8)
    m = HSN_RX.search(text)
    if m and ledger.stock_regs(c):  # "cheeni ka HSN 1701": the code printed on GST bills
        return await set_hsn(c, m.group(1).strip(), m.group(2))
    if c.kinds("collection") and has_phrase(low, MILK_GIVE_W):  # dairy: milk delivered to a buyer
        out = await milk_delivery(c, text)
        if out is not None:
            return out
    said = _order_said(c, text) if c.kinds("order") else None
    if said:
        out = await order_status(c, *said)
        if out is not None:
            return out
    mb = BUDGET_RX.search(low)
    if mb and profiles.can(c.biz, "sites") and numbers_in(low):  # "Kothrud ka budget 5 lakh"
        site = ledger.find_site_in(mb.group(1), await ledger.all_sites(c))
        if site is not None:
            site.budget = numbers_in(low)[-1]
            await c.db.commit()
            msg = f"{site.name} · " + word({"hi": "बजट", "mr": "बजेट", "en": "budget"}, c.lang) + f" {fmt_money(site.budget)}"
            return Out("site_budget", speak_text=msg, card=_card(msg), chime=True)
    if has_phrase(low, SITE_SUMMARY_W) and profiles.can(c.biz, "sites"):
        from app.services.rules import detect_period

        period, _ = detect_period(low)
        out = await site_summary(c, text, period or "month")
        if out is not None:
            return out
    if c.ctx.surface == "bubble" and c.ctx.visible_text:
        out = await screen_route(c, text)
        if out is not None:
            return out
    # quotation -> bill
    if has_phrase(low, QUOTE_TO_BILL):
        return await quote_to_bill(c, text)
    # bill agent (no items said: items go through the existing bill path)
    kind = _doc_kind(c, low)
    if kind and (has_phrase(low, MAKE_W) or kind in ("quotation", "labour_bill")) and \
            (not numbers_in(low) or kind == "labour_bill" or re.search(r"\d+\s*(?:se|से)\s*\d+", low)):
        if not (kind == "statement"):
            name, is_ctx = _name(c, text)
            if kind == "labour_bill" or name or is_ctx or kind == "quotation" or re.match(r"^(bill|बिल)\s", low):
                return await doc_start(c, name, is_ctx, kind, text)
    m = STOCK_SET.search(text.strip())
    if m and ledger.stock_regs(c):
        item = m.group("item").strip()
        out = await ledger.adjust(c, item, set_to=float(m.group("qty")), unit=m.group("unit") or "",
                                  reason="voice correction")
        it = out["item"]
        msg = _t("adjusted", c.lang, item=it["name"] if it else item,
                 qty=f"{fmt_num(it['qty'])} {it['unit']}".strip() if it else m.group("qty"))
        res = out["out"]
        res.speak_text, res.card["title"] = msg, msg
        return res
    m = MIN_RX.search(text.strip())
    if m and has_phrase(low, ["batana", "बताना", "bata dena", "सांगा", "alert", "tell me"]) and ledger.stock_regs(c):
        await ledger.sync(c)
        it = await ledger.set_min(c, m.group("item").strip(), float(m.group("qty")))
        if it is None:
            msg = _t("no_item", c.lang, item=m.group("item").strip())
            return Out("min_stock", speak_text=msg, card=_card(msg))
        msg = _t("min_set", c.lang, item=it.name, qty=f"{fmt_num(it.min_qty)} {it.unit}".strip())
        return Out("min_stock", speak_text=msg, card=_card(msg))
    if has_phrase(low, GALLA_W) and numbers_in(low):
        g = await finance.galla(c, numbers_in(low)[0])
        return Out("galla", speak_text=g["speak_text"],
                   card=_card(g["speak_text"], value=fmt_money(g["difference"]), working=g["working"],
                              tone="alert" if g["status"] == "short" else "received"))
    if has_phrase(low, REMIND_W) and (re.search(r"\b(har|हर|every|roz|रोज|दर)\b", low) or any(d in low for d in finance.WEEKDAYS)):
        m2 = re.search(r"([\wऀ-ॿ]+)\s+(?:ko|को|ला)\s", text)
        name = m2.group(1) if m2 else None
        if name:
            try:
                r = await finance.reminder_add(c, name, text)
            except scan.SheetError as e:
                return Out("reminder", speak_text=str(e), card=_card(str(e)))
            when = r.schedule.split("@")[0]
            if when.startswith("weekly"):
                wd = int(when.split(":")[1])
                label = next(k for k, v in finance.WEEKDAYS.items() if v == wd and k.isascii() and k.endswith("day")).title()
            else:
                label = word(WHEN_LABEL["daily" if when.startswith("daily") else "monthly"], c.lang)
            msg = _t("reminder", c.lang, name=(c.person_by_id(r.person_id).name if c.person_by_id(r.person_id) else name), when=label)
            return Out("reminder", speak_text=msg, card=_card(msg))
    if has_phrase(low, PAYCHECK_W):
        name, is_ctx = _name(c, text)
        name = name or (c.ctx.chat_title if is_ctx else None)
        if name:
            r = await finance.payment_came(c, name)
            if r["found"]:
                p = r["payments"][0]
                msg = _t("pay_yes", c.lang, name=p["matched_name"] or p["payer_name"], amount=p["amount_display"],
                         app=p["source_app"] or "UPI", when=p["received_at"][:10])
            else:
                msg = _t("pay_no", c.lang, name=name)
            return Out("payment_check", speak_text=msg, card=_card(msg))
    if has_phrase(low, SCHEME_W) or any(a in low for al in schemes.ALIASES.values() for a in al if len(a) > 4):
        out = await scheme_answer(c, text)
        if out is not None:
            return out
    out = await price_question(c, text)  # "cheeni ka rate kya hai"
    if out is not None:
        return out
    out = await set_sell_price(c, text)  # "atta ka rate 35"
    if out is not None:
        return out
    out = await item_margin(c, text)  # "cheeni pe kitna margin hai"
    if out is not None:
        return out
    out = await set_credit_limit(c, text)  # "Ramesh ki limit 2000"
    if out is not None:
        return out
    out = await worker_advance(c, text)  # "Ramesh ko 2000 advance diya" for a known worker
    if out is not None:
        return out
    out = await supplier_payment(c, text)  # "Sharma ko 5000 payment kiya" for a known supplier
    if out is not None:
        return out
    out = await material_use(c, text)  # before orders: "blouse mein 1 meter kapda laga" is usage
    if out is not None:
        return out
    out = await tailor_order(c, text)
    if out is not None:
        return out
    out = await feed_sale(c, text)
    if out is not None:
        return out
    return None


async def quote_to_bill(c: C, text: str) -> Out:
    name, is_ctx = _name(c, text)
    person = None
    if name or is_ctx:
        found = store.match_people(name or c.ctx.chat_title or "", c.people)
        person = found[0] if found else None
    quote = None
    sid = c.session.get("doc")
    if sid:
        try:
            d = await docflow.get(c, sid)
            quote = d if d.status == "quotation" else None
        except Exception:
            quote = None
    quote = quote or await docflow.latest(c, person.id if person else None, "quotation")
    if quote is None:
        msg = word({"hi": "कोई कोटेशन नहीं मिला।", "mr": "कोणतेही कोटेशन सापडले नाही.", "en": "No quotation found."}, c.lang)
        return Out("quote_to_bill", speak_text=msg, card=_card(msg))
    doc = await docflow.from_quotation(c, quote)
    return docflow.doc_card(c, doc, docflow._s("quote_to_bill", c.lang, amount=fmt_money(docflow.doc_json(c, doc)["gross"])))


async def scheme_answer(c: C, text: str) -> Out | None:
    from sqlalchemy import select

    from app.models import Scheme

    rows = (await c.db.execute(select(Scheme))).scalars().all()
    s = schemes.find_in_text(text, rows)
    if s is not None:
        if not s.verified:
            msg = _t("scheme_unverified", c.lang, name=(s.name or {}).get("en", s.id), url=s.official_url)
            return Out("scheme", speak_text=msg, card=_card(msg), actions=[{"id": "open_url", "url": s.official_url,
                                                                           "label": word(schemes.SEE_SITE, c.lang)}])
        ex = await schemes.explain(c, s.id)
        return Out("scheme", speak_text=ex["text"], card=_card(ex["scheme"]["name"], working=ex["text"], scheme_id=s.id),
                   actions=[{"id": "open_url", "url": ex["official_url"], "label": word(schemes.SEE_SITE, c.lang)},
                            {"id": "open_route", "route": f"/schemes?id={s.id}",
                             "label": word({"hi": "योजना देखें", "mr": "योजना पहा", "en": "Open scheme"}, c.lang)}])
    if has_phrase(text.lower(), MINE_W) or has_phrase(text.lower(), ["kaun si yojana", "कौन सी योजना", "which scheme"]):
        lst = await schemes.listing(c, "mine")
        names = [x["name"] for x in lst["schemes"]][:5]
        msg = _t("schemes_for_me", c.lang, count=len(lst["schemes"]), list=", ".join(names)) + " " + lst["final_word"]
        return Out("schemes", speak_text=msg, card=_card(msg, lines=[{"label": x["name"], "value": ""} for x in lst["schemes"][:6]]),
                   actions=[{"id": "open_route", "route": "/schemes", "label": word({"hi": "योजना देखें", "mr": "योजना पहा", "en": "Open schemes"}, c.lang)}])
    return None


WEEKDAY_DUE = {k: v for k, v in finance.WEEKDAYS.items()}


def _due_from(text: str) -> str:
    low = text.lower()
    today = calc.now_ist().date()
    for name, wd in WEEKDAY_DUE.items():
        if name in low:
            d = today + timedelta(days=(wd - today.weekday()) % 7 or 7)
            return d.isoformat()
    m = re.search(r"(\d{1,2})\s*(?:tareekh|tarikh|तारीख|date)", low)
    if m and 1 <= int(m.group(1)) <= 31:
        try:
            d = today.replace(day=int(m.group(1)))
            if d < today:
                d = (d.replace(day=1) + timedelta(days=32)).replace(day=int(m.group(1)))
            return d.isoformat()
        except ValueError:
            return ""
    from app.services.rules import future_day
    return future_day(text)  # "kal dena hai", "parso tak", "tomorrow"


async def tailor_order(c: C, text: str) -> Out | None:
    """'Meena ka blouse, chhati 34, kamar 28, Friday tak, advance 300' → measurements + order
    (price from the rate card) + advance, saved together (one Undo)."""
    if not profiles.can(c.biz, "orders_with_measurements"):
        return None
    orders = next(iter(c.kinds("order")), None)
    meas = next(iter(c.kinds("measure")), None)
    if orders is None:
        return None
    low = text.lower()
    garments = [g.lower() for g in orders.spec.get("items", [])] + list(profiles.rate_card(c.biz).keys())
    garment = next((g for g in garments if re.search(rf"(?<![\wऀ-ॿ]){re.escape(g)}(?![\wऀ-ॿ])", low)), None)
    if not garment or has_phrase(low, BILL_W):
        return None
    name, is_ctx = _name(c, text)
    if not name:
        m = re.match(r"^\s*([\wऀ-ॿ]+)[\s,]", text)
        name = m.group(1) if m and m.group(1).lower() not in garments else None
    name = name or (c.ctx.chat_title if is_ctx else None)
    if not name:
        return None
    from app.services.personas import MEASURE_FIELDS
    values = {}
    for f in MEASURE_FIELDS:
        for w in f["words"]:
            mm = re.search(rf"(?<![\wऀ-ॿ]){re.escape(w)}\s*[:\-]?\s*(\d+(?:\.\d+)?)", low)
            if mm:
                values[f["key"]] = float(mm.group(1))
                break
    qty = 1.0
    mq = re.search(rf"(\d+)\s+{re.escape(garment)}", low)
    if mq:
        qty = float(mq.group(1))
    adv = 0.0
    ma = re.search(r"(?:advance|एडवांस|ॲडव्हान्स|पेशगी)\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*(?:advance|एडवांस)", low)
    if ma:
        adv = float(ma.group(1) or ma.group(2))
    price = None
    # The price the owner said wins over the rate card: "800 rupaye", "₹800", "rs 800" anywhere in
    # the sentence (not the advance or a measurement), else a number right after the garment.
    for mm in re.finditer(r"(?:₹|rs\.?|inr)\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*(?:rupaye|rupaiye|rupay|rupees?|rs\b|₹|रुपये|रुपए|रुपया|रु)", low):
        v = float(mm.group(1) or mm.group(2))
        if v != adv and v not in values.values():
            price = v
            break
    mp = re.search(rf"{re.escape(garment)}\s+(\d+(?:\.\d+)?)(?!\s*(?:tareekh|tarikh|तारीख))", low)
    if price is None and mp and float(mp.group(1)) not in values.values() and float(mp.group(1)) != adv:
        price = float(mp.group(1))
    if price is None:
        price = profiles.rate_card(c.biz, (orders.settings or {}).get("rates")).get(profiles.garment_key(c.biz, garment))
    due = _due_from(text)
    items = []
    if meas and values:
        bad = None
        from app.services.rules import check_range
        for k, v in values.items():
            bad = bad or check_range(meas, k, v)
        if bad:
            from app.services.personas import title_in
            t = say("invalid_value", c.lang, field=title_in(bad.get("label") or bad["field"], c.lang), value=fmt_num(bad['value']))
            return Out("invalid_value", speak_text=t, card={"title": t, "tone": "alert"}, reopen_mic=6)
        items.append({"register_id": meas.id, "person": name, "amount": 0, "delta": 0, "values": values})
    amount = round(qty * (price or 0), 2)
    ov = {"item": garment, "qty": qty, "price": price or 0, "status": "pending"}
    if due:
        ov["due"] = due
    items.append({"register_id": orders.id, "person": name, "amount": amount, "delta": amount, "values": ov})
    pay = c.reg("payments") or next(iter(c.kinds("ledger")), None)
    if adv and pay:
        items.append({"register_id": pay.id, "person": name, "amount": adv, "delta": -adv,
                      "values": {"flow": "in", "note": "advance"}})
    return await tools.propose_entries(c, items)


async def material_use(c: C, text: str) -> Out | None:
    """Tailor: 'Meena ke blouse mein 1 meter kapda laga' → materials out (usage)."""
    if not profiles.can(c.biz, "orders_with_measurements") or not has_phrase(text.lower(), USE_W):
        return None
    reg = ledger.default_reg(c)
    if reg is None:
        return None
    low = text.lower()
    for row in profiles.of(c.biz).get("catalog") or []:
        for n in [row["name"], *row.get("aliases", [])]:
            m = re.search(rf"(\d+(?:\.\d+)?)\s*([^\s\d]+)?\s+{re.escape(n.lower())}", low)
            if m:
                qty = float(m.group(1))
                unit = profiles.unit_of(m.group(2) or "") or row.get("unit", "")
                name, _ = _name(c, text)
                v = {"item": row["name"], "qty": -qty, "unit": unit, "source": "usage",
                     "note": f"order {name}" if name else "order"}
                return await tools.propose_entries(c, [{"register_id": reg.id, "amount": 0, "delta": 0, "values": v}])
    return None


# ── contractor: worker advance and material issued to a site (U4) ───────────────────────────
WORKER_PAY_RX = re.compile(r"^\s*(?:aaj\s+|आज\s+)?(?P<name>[\wऀ-ॿ]+(?:\s+[\wऀ-ॿ]+)?)\s+(?:ko|को|ला)\s+", re.IGNORECASE)
WORKER_PAY_W = ["advance", "adv", "एडवांस", "ॲडव्हान्स", "उचल", "uchal", "payment", "पेमेंट", "paid", "pay kiya", "diya",
                "diye", "de diya", "de diye", "दिया", "दिए", "दे दिया", "दिले", "दिली", "kharchi", "खर्ची"]
WORKER_REPAY_W = ["wapas", "वापस", "lautaya", "लौटाया", "chukaya", "चुकाया", "परत", "jama", "जमा"]
ISSUE_W = ["lagaya", "lagaye", "lagayi", "laga", "lage", "lagi", "लगाया", "लगाए", "लगा", "लगे", "लगी", "bheja", "bheje",
           "bhej diya", "bhej diye", "भेजा", "भेजे", "भेज दिया", "issue", "issued", "use", "used", "use kiya", "dala", "dale",
           "डाला", "डाले", "पाठवले", "पाठवली", "वापरले", "वापरली", "लावले", "लावली", "gaya", "gaye", "गया", "गए", "गेले"]
BUY_W = ["kharida", "kharide", "kharidi", "khareed", "purchase", "purchased", "bought", "mangaya", "mangaye", "mangwaya",
         "aaya", "aaye", "aayi", "aya", "खरीदा", "खरीदे", "खरीदी", "मंगाया", "मंगाए", "आया", "आए", "आई", "घेतले",
         "घेतली", "आले", "आला", "received", "liya", "liye", "लिया", "लिए", "aa gaya", "aa gaye", "aa gayi", "आ गया",
         "आ गए", "आ गई", "delivered", "delivery aayi"]


async def _is_worker(c: C, person) -> bool:
    """A worker or staff member: saved with that role, or on the attendance register at least once."""
    if (person.role or "") in ("worker", "staff"):
        return True
    regs = [r.id for r in c.kinds("attendance")]
    return bool(regs) and bool(await store.entries(c.db, c.biz.id, regs, person_id=person.id))


async def worker_advance(c: C, text: str, name: str | None = None, amount: float | None = None) -> Out | None:
    """'Ramesh ko 2000 advance diya' / 'Ramesh ko 2000 payment kiya' for a known worker → an advance on
    his account (delta +amount, note worker_advance). The weekly labour bill already subtracts the
    advances paid in its period (calc.weekly_labour). None = not a known worker (the normal path decides).
    The amount must be a number the owner said (rule 1)."""
    if not c.kinds("attendance") or not profiles.can(c.biz, "labour_attendance"):
        return None
    low = " ".join(text.lower().split())
    if name is None:
        m = WORKER_PAY_RX.search(text)
        if not m or not has_phrase(low, WORKER_PAY_W) or has_phrase(low, WORKER_REPAY_W):
            return None
        name = m.group("name")
    said = numbers_in(low)
    if amount is None:
        amount = said[0] if len(said) == 1 else None
    if not amount or amount <= 0 or amount not in said:
        return None
    found = store.match_people(name, c.people)
    if not found or not await _is_worker(c, found[0]):
        return None
    person = found[0]
    reg = c.reg("client_payments") or next(iter(c.kinds("ledger")), None)
    if reg is None:
        return None
    if not person.role:
        person.role = "worker"
    items = [{"register_id": reg.id, "person": person.name, "amount": amount, "delta": amount,
              "values": {"flow": "out", "note": "worker_advance"}}]
    await attach_site(c, text, items)
    return await tools.propose_entries(c, items)


async def supplier_payment(c: C, text: str) -> Out | None:
    """'Sharma ko 5000 payment kiya / diye' for a known supplier (saved as supplier from a purchase bill, or
    one we owe money to) → money out on his account (delta +amount), which lowers what we owe him.
    Card: 'Paid to supplier'. None = not a known supplier (the normal path decides). Any business."""
    m = WORKER_PAY_RX.search(text)
    low = " ".join(text.lower().split())
    if not m or not has_phrase(low, WORKER_PAY_W) or has_phrase(low, WORKER_REPAY_W):
        return None
    said = numbers_in(low)
    if len(said) != 1 or said[0] <= 0:
        return None
    found = store.match_people(m.group("name"), c.people)
    if not found:
        return None
    person = found[0]
    if person.role != "supplier":  # not saved as a supplier: only someone we owe money to
        regs = [r.id for r in c.kinds("ledger")]
        rows = [store.as_dict(e) for e in await store.entries(c.db, c.biz.id, regs, person_id=person.id)] if regs else []
        if not rows or calc.balance(rows).value >= 0:
            return None
    reg = c.reg("udhaar") or next(iter(c.kinds("ledger")), None)
    if reg is None:
        return None
    items = [{"register_id": reg.id, "person": person.name, "amount": said[0], "delta": said[0],
              "values": {"flow": "out", "note": "supplier_payment"}}]
    await attach_site(c, text, items)
    return await tools.propose_entries(c, items)


# ── C12: credit limit per customer, and the day an udhaar is promised back ────────────────
LIMIT_RX = re.compile(r"^\s*(?P<name>[\wऀ-ॿ]+(?:\s+[\wऀ-ॿ]+)?)\s+(?:ki|ka|ke|की|का|के|chi|cha|ची|चा|ला)\s+"
                      r"(?:udhaar\s+|udhar\s+|credit\s+|उधार\s+|उधारी\s+)?(?:limit|लिमिट|seema|सीमा|मर्यादा)(?:\s|$)",
                      re.IGNORECASE)
LIMIT_OFF_W = ["hatao", "hata do", "nikal do", "remove", "हटाओ", "हटा दो", "काढा", "no limit", "band karo"]
PROMISE_W = ["tak", "तक", "पर्यंत", "paryant", "by", "dega", "degi", "denge", "देगा", "देगी", "देंगे", "देईल", "will pay"]
LIMIT_SAY = {
    "set": {"hi": "{name} की उधार लिमिट {amount}", "mr": "{name} ची उधारी मर्यादा {amount}",
            "en": "{name}'s credit limit: {amount}"},
    "off": {"hi": "{name} की उधार लिमिट हटा दी", "mr": "{name} ची उधारी मर्यादा काढली", "en": "{name}'s credit limit removed"},
    "over": {"hi": "{name} का उधार {total}, लिमिट {limit} से ज़्यादा", "mr": "{name} ची उधारी {total}, मर्यादा {limit} पेक्षा जास्त",
             "en": "{name} now owes {total}, over the {limit} limit"},
    "who": {"hi": "किसकी लिमिट? जैसे 'रमेश की लिमिट 2000'", "mr": "कोणाची मर्यादा? उदा. 'रमेशची मर्यादा 2000'",
            "en": "Whose limit? Like 'Ramesh ki limit 2000'"},
}


async def set_credit_limit(c: C, text: str) -> Out | None:
    """'Ramesh ki limit 2000' / 'Ramesh ki udhaar limit hatao'. The limit only warns (never blocks)."""
    m = LIMIT_RX.search(text)
    if not m or not c.kinds("ledger"):
        return None
    low = " ".join(text.lower().split())
    found = store.match_people(m.group("name"), c.people)
    if not found:
        msg = word(LIMIT_SAY["who"], c.lang)
        return Out("ask_person", speak_text=msg, card=_card(msg), reopen_mic=8)
    p = found[0]
    nums = numbers_in(low)
    if has_phrase(low, LIMIT_OFF_W) or (nums and nums[-1] == 0):
        p.credit_limit = None
        msg = word(LIMIT_SAY["off"], c.lang).format(name=p.name)
    elif nums:
        p.credit_limit = nums[-1]
        msg = word(LIMIT_SAY["set"], c.lang).format(name=p.name, amount=fmt_money(nums[-1]))
    else:
        return None
    await c.db.commit()
    return Out("credit_limit", speak_text=msg, card=_card(msg, person_id=p.id), chime=True)


async def credit_limit_note(c: C, saved_people: dict[str, float]) -> dict | None:
    """After udhaar is saved: an alert line when a person's balance is now past his limit (C12)."""
    for pid, bal in saved_people.items():
        p = c.person_by_id(pid)
        if p and p.credit_limit and bal > p.credit_limit:
            return {"label": word(LIMIT_SAY["over"], c.lang).format(name=p.name, total=fmt_money(bal),
                                                                     limit=fmt_money(p.credit_limit)),
                    "value": "", "tone": "alert"}
    return None


def attach_due(c: C, text: str, items: list[dict]) -> None:
    """'Ramesh 500 udhaar, 15 tarikh tak dega' / 'Friday tak': the day the money is promised back is saved
    on the udhaar entry (values.due, ISO date). Home reminds when it comes and the money is still due."""
    low = " ".join((text or "").lower().split())
    if not items or not has_phrase(low, PROMISE_W):
        return
    due = _due_from(low)
    if not due:
        return
    for it in items:
        reg = c.reg_by_id(it["register_id"])
        if reg is not None and reg.kind == "ledger" and float(it.get("delta") or 0) > 0:
            it["values"] = {**(it.get("values") or {}), "due": due}


# Words that say the owner BOUGHT the stock (a buy price), not sold it. "aaya" alone says nothing about price.
PURCHASE_W = ["kharida", "kharide", "kharidi", "khareeda", "khareedi", "kharid", "purchase", "purchased", "bought",
              "mangaya", "mangaye", "mangwaya", "खरीदा", "खरीदे", "खरीदी", "मंगाया", "मंगवाया", "घेतले", "घेतली", "विकत घेतले"]


MARGIN_W = ["margin", "munafa", "munaafa", "मुनाफा", "मुनाफ़ा", "नफा", "मार्जिन", "kitna bachta", "कितना बचता", "profit on"]
MARGIN_SAY = {
    "ok": {"hi": "{item}: खरीद {buy}, बिक्री {sell}, हर {unit} पर {m} ({pct}%)",
           "mr": "{item}: खरेदी {buy}, विक्री {sell}, प्रत्येक {unit} वर {m} ({pct}%)",
           "en": "{item}: buy {buy}, sell {sell}, {m} per {unit} ({pct}%)"},
    "no_buy": {"hi": "{item} का खरीद भाव नहीं पता। बोलिए: '{item} 40 रुपये किलो खरीदा'",
               "mr": "{item} चा खरेदी भाव माहीत नाही. सांगा: '{item} 40 रुपये किलो घेतले'",
               "en": "I don't know the buy price of {item}. Say: '{item} bought at 40 a kilo'"},
    "no_sell": {"hi": "{item} का बिक्री भाव नहीं पता। बोलिए: '{item} का रेट 45'",
                "mr": "{item} चा विक्री भाव माहीत नाही. सांगा: '{item} चा दर 45'",
                "en": "I don't know the selling price of {item}. Say: '{item} ka rate 45'"},
}


SELL_PRICE_RX = re.compile(r"^\s*(?P<item>[^\d]+?)\s+(?:ka|ki|ke|का|की|के|चा|ची|चे)\s+(?:selling\s+|sale\s+|बिक्री\s+|विक्री\s+)?"
                           r"(?:rate|bhav|bhaav|daam|dam|price|रेट|भाव|दाम|दर|किंमत)\s+(?:hai\s+|है\s+)?(?P<n>\d+(?:\.\d+)?)",
                           re.IGNORECASE)
PRICE_SAY = {"hi": "{item} का बिक्री भाव {price}", "mr": "{item} चा विक्री भाव {price}", "en": "{item} selling price: {price}"}


PRICE_WORD_RX = re.compile(r"(?:^|\s)(?:rate|bhav|bhaav|daam|dam|price|रेट|भाव|दाम|दर|किंमत)(?:\s|$|\?)", re.IGNORECASE)
PRICE_ASK_RX = re.compile(r"(?:kitne|kitna|kitni|कितने|कितना|कितनी|किती)\s+(?:ka|ki|ke|का|की|के|ला|रुपये|rupaye)(?:\s|$|\?)"
                          r"|(?:kya|क्या|काय)\s+(?:hai|है|आहे)|batao|bataiye|बताओ|बताइए|सांगा|\?|what|how much",
                          re.IGNORECASE)
PRICE_ANSWER = {
    "ok": {"hi": "{item}: {price} प्रति {unit}", "mr": "{item}: {price} प्रति {unit}", "en": "{item}: {price} per {unit}"},
    "buy": {"hi": " (खरीद {buy})", "mr": " (खरेदी {buy})", "en": " (you buy at {buy})"},
}


async def price_question(c: C, text: str) -> Out | None:
    """F12 (no AI): 'cheeni ka rate kya hai' / 'cheeni kitne ki hai' → the item's selling price (the buy price
    on the card only). Was answered with the stock quantity. Stock questions ('kitni bachi') are not touched."""
    low = " ".join(text.lower().split())
    if numbers_in(low) or not ledger.stock_regs(c) or not PRICE_ASK_RX.search(low):
        return None
    if not PRICE_WORD_RX.search(low) and not re.search(r"(?:kitne|kitna|kitni|कितने|कितना|कितनी|किती)\s+(?:ka|ki|ke|का|की|के)", low):
        return None
    stock = await ledger.levels(c)
    words = re.findall(r"[\wऀ-ॿ]+", low)
    it = None
    for n in (2, 1):
        for i in range(len(words) - n + 1):
            it = it or inventory.match(stock, " ".join(words[i:i + n]))
    if it is None:
        return None
    if not it["price"]:
        msg = word(MARGIN_SAY["no_sell"], c.lang).format(item=it["name"])
        return Out("price", speak_text=msg, card=_card(msg))
    msg = word(PRICE_ANSWER["ok"], c.lang).format(item=it["name"], price=fmt_money(it["price"]), unit=it["unit"] or "unit")
    # The buy price is shown, never spoken: the owner may be asking at the counter, in front of a customer.
    title = msg + (word(PRICE_ANSWER["buy"], c.lang).format(buy=fmt_money(it["buy_price"])) if it.get("buy_price") else "")
    return Out("price", speak_text=msg, card=_card(title, value=fmt_money(it["price"])))


async def set_sell_price(c: C, text: str) -> Out | None:
    """'Atta ka rate 35' / 'cheeni ka bhav 45 rupaye kilo': the selling price of an item already in stock."""
    m = SELL_PRICE_RX.search(text)
    if not m or not ledger.stock_regs(c) or has_phrase(text.lower(), PURCHASE_W):
        return None
    it = inventory.match(await ledger.levels(c), m.group("item").strip())
    if it is None:
        return None
    price = float(m.group("n"))
    await ledger.set_price(c, it["name"], sell=price)
    msg = word(PRICE_SAY, c.lang).format(item=it["name"], price=fmt_money(price))
    return Out("set_price", speak_text=msg, card=_card(msg), chime=True)


async def item_margin(c: C, text: str) -> Out | None:
    """'Cheeni pe kitna margin hai?' → buy and sell price of the item and the margin per unit, from calc."""
    low = " ".join(text.lower().split())
    if not has_phrase(low, MARGIN_W) or not ledger.stock_regs(c):
        return None
    stock = await ledger.levels(c)
    words = re.findall(r"[\wऀ-ॿ]+", low)
    it = None
    for n in (2, 1):  # "parle g", then single words
        for i in range(len(words) - n + 1):
            it = it or inventory.match(stock, " ".join(words[i:i + n]))
    if it is None:
        return None
    sell, buy, name, unit = it["price"], it["buy_price"], it["name"], it["unit"] or "unit"
    if not buy:
        msg = word(MARGIN_SAY["no_buy"], c.lang).format(item=name)
        return Out("margin", speak_text=msg, card=_card(msg))
    if not sell:
        msg = word(MARGIN_SAY["no_sell"], c.lang).format(item=name)
        return Out("margin", speak_text=msg, card=_card(msg))
    r = calc.margin(sell, buy)
    msg = word(MARGIN_SAY["ok"], c.lang).format(item=name, buy=fmt_money(buy), sell=fmt_money(sell), unit=unit,
                                                 m=fmt_money(r.value), pct=fmt_num(r.lines[0]["pct"]))
    return Out("margin", speak_text=msg, card=_card(msg, value=fmt_money(r.value), working=r.working,
                                                    tone="received" if r.value > 0 else "alert"))


def mark_purchase(c: C, text: str, items: list[dict]) -> None:
    """C10 (2026-12-11): '20 kilo atta 30 rupaye kilo kharida' — the 30 is what the owner PAID, so it is the
    item's buy price (values.buy_rate, used for margin and cost of goods), never its selling price. Before,
    it became the selling price and later bills charged customers the cost price."""
    low = " ".join((text or "").lower().split())
    if not items or not has_phrase(low, PURCHASE_W):
        return
    for it in items:
        reg = c.reg_by_id(it["register_id"])
        v = it.get("values") or {}
        q = v.get("qty")
        if reg is None or reg.kind != "quantity" or not isinstance(q, (int, float)) or q <= 0:
            continue
        if v.get("rate") not in (None, "", 0):
            v = {k: x for k, x in v.items() if k != "rate"}
            v["buy_rate"] = float(it["values"]["rate"])
            it["values"] = v


def issue_material(c: C, text: str, items: list[dict]) -> None:
    """Businesses with sites: 'Kothrud pe 10 bag cement lagaya / bheja / issue kiya' takes the material
    OUT of stock (−10, source issue). A purchase ('20 bag kharide', 'aaya') stays stock in. attach_site
    then tags the site, so the site summary shows it under material used."""
    if not profiles.can(c.biz, "sites") or not items:
        return
    low = " ".join((text or "").lower().split())
    if not has_phrase(low, ISSUE_W) or has_phrase(low, BUY_W):
        return
    for it in items:
        reg = c.reg_by_id(it["register_id"])
        v = it.get("values") or {}
        q = v.get("qty")
        if reg is None or reg.kind != "quantity" or v.get("set") or not isinstance(q, (int, float)) or q <= 0:
            continue
        it["values"] = {**v, "qty": -q, "source": "issue"}


async def feed_sale(c: C, text: str) -> Out | None:
    """Dairy: 'Shankar ko 2 bori pashu aahar diya' → feed out (sale) + the farmer owes its price."""
    if not profiles.can(c.biz, "milk_collection") or not has_phrase(text.lower(), GIVE_W):
        return None
    reg = ledger.default_reg(c)
    if reg is None:
        return None
    low = text.lower()
    for row in profiles.of(c.biz).get("catalog") or []:
        for n in [row["name"], *row.get("aliases", [])]:
            m = re.search(rf"(\d+(?:\.\d+)?)\s*([^\s\d]+)?\s+{re.escape(n.lower())}", low)
            if not m:
                continue
            qty = float(m.group(1))
            unit = profiles.unit_of(m.group(2) or "") or row.get("unit", "")
            mn = re.search(r"([\wऀ-ॿ]+)\s+(?:ko|को|ला)\s", text)
            name = mn.group(1) if mn else None
            price = await docflow.price_for(c, "sale_bill", row["name"])
            items = [{"register_id": reg.id, "amount": 0, "delta": 0,
                      "values": {"item": row["name"], "qty": -qty, "unit": unit, "sale": True, "source": "sale"}}]
            led = c.reg("farmer_payments") or next(iter(c.kinds("ledger")), None)
            if name and led and price:
                amt = round(qty * price, 2)
                items.append({"register_id": led.id, "person": name, "amount": amt, "delta": amt,
                              "values": {"flow": "credit", "note": f"{row['name']} {fmt_num(qty)} {unit}".strip()}})
            return await tools.propose_entries(c, items)
    return None


# ── planner tools (AI on) ─────────────────────────────────────────────────────────────────
TOOLS_DOC = prompts.read("tools_finale.md")  # backend/prompts/planner/tools_finale.md (PLAN U3)


async def dispatch(c: C, name: str, args: dict, text: str) -> Out | None:
    person = args.get("person") if isinstance(args.get("person"), str) else None
    is_ctx = person == "@chat" or (bool(person) and person.lower() in CONTEXT_PRONOUNS)
    if is_ctx:
        person = None
    if name == "draft_document":
        k = str(args.get("kind") or "bill")
        kind = {"bill": docflow.default_kind(c), "quotation": "quotation", "labour_bill": "labour_bill",
                "statement": "statement"}.get(k, docflow.default_kind(c))
        return await doc_start(c, person, is_ctx, kind, f"{args.get('period') or ''} {text}")
    if name == "edit_document":
        sid = c.session.get("doc")
        if not sid:
            return Out("not_understood", speak_text=docflow._s("no_edit", c.lang))
        return await _edit(c, await docflow.get(c, sid), str(args.get("instruction") or text))
    if name == "finalize_document":
        sid = c.session.get("doc")
        if not sid:
            # "Print this report" with no bill open: ask which one instead of "didn't understand".
            return tools.followup(c, "ask_document", word(WHICH_DOC, c.lang), [])
        doc = await docflow.finalize(c, await docflow.get(c, sid), "voice")
        return docflow.doc_card(c, doc, docflow.ready_text(c, doc))
    if name == "quote_to_bill":
        return await quote_to_bill(c, text)
    if name == "adjust_stock":
        try:
            qty = float(args.get("qty"))
        except (TypeError, ValueError):
            return None
        if qty not in numbers_in(text):
            return None  # a number the owner did not say
        out = await ledger.adjust(c, str(args.get("item") or ""), set_to=qty, unit=str(args.get("unit") or ""),
                                  reason="voice correction")
        it = out["item"]
        msg = _t("adjusted", c.lang, item=it["name"], qty=f"{fmt_num(it['qty'])} {it['unit']}".strip())
        res = out["out"]
        res.speak_text, res.card["title"] = msg, msg
        return res
    if name == "set_min_stock":
        try:
            qty = float(args.get("qty"))
        except (TypeError, ValueError):
            return None
        await ledger.sync(c)
        it = await ledger.set_min(c, str(args.get("item") or ""), qty)
        msg = _t("min_set", c.lang, item=it.name, qty=f"{fmt_num(qty)} {it.unit}".strip()) if it else \
            _t("no_item", c.lang, item=args.get("item") or "")
        return Out("min_stock", speak_text=msg, card=_card(msg))
    if name == "read_screen":
        act = str(args.get("action") or "")
        if act == "to_account":
            return await payment_to_account(c, text)
        if act == "measurements":
            return await measurements_from_screen(c, text)
        return await screen_action(c, act if act in ("stock", "bill", "explain") else "explain", text)
    if name == "galla":
        nums = numbers_in(text)
        if not nums:
            return None
        g = await finance.galla(c, nums[0])
        return Out("galla", speak_text=g["speak_text"], card=_card(g["speak_text"], working=g["working"]))
    if name == "explain_scheme":
        return await scheme_answer(c, text if args.get("name") != "mine" else f"{text} mere liye")
    if name == "schedule_reminder":
        try:
            r = await finance.reminder_add(c, person or "", f"{args.get('when') or ''} {text}")
        except scan.SheetError as e:
            return Out("reminder", speak_text=str(e), card=_card(str(e)))
        msg = _t("reminder", c.lang, name=c.person_by_id(r.person_id).name, when=args.get("when") or "")
        return Out("reminder", speak_text=msg, card=_card(msg))
    if name == "match_payment":
        r = await finance.payment_came(c, person or c.ctx.chat_title or "")
        p = r["payments"][0] if r["found"] else None
        msg = _t("pay_yes", c.lang, name=p["matched_name"] or p["payer_name"], amount=p["amount_display"],
                 app=p["source_app"] or "UPI", when=p["received_at"][:10]) if p else _t("pay_no", c.lang, name=person or "")
        return Out("payment_check", speak_text=msg, card=_card(msg))
    if name == "order_status":
        nth = next((ORDINALS[w] for w in text.lower().split() if w in ORDINALS), 0)
        out = await order_status(c, str(args.get("person") or ""), str(args.get("item") or ""),
                                 str(args.get("status") or ""), nth)
        if out is not None:
            return out
    if name == "worker_advance":
        amt = args.get("amount")
        out = await worker_advance(c, text, person, amt if isinstance(amt, float) else None) if person else None
        if out is None:  # not a known worker (or a number not said): ask, never guess who or how much
            msg = word({"hi": "यह मजदूर कौन है? पहले उसकी हाज़िरी लिखिए, या 'उधार' / 'खर्चा' बोलिए",
                        "mr": "हा मजूर कोण? आधी त्याची हजेरी लिहा, किंवा 'उधारी' / 'खर्च' सांगा",
                        "en": "Which worker? Mark his attendance first, or say credit / expense"}, c.lang)
            return Out("ask_person", speak_text=msg, card=_card(msg), reopen_mic=8)
        return out
    if name == "site_summary":
        period = str(args.get("period") or "")
        if period not in ("today", "yesterday", "week", "month", "all"):
            period = "month"
        return await site_summary(c, f"{args.get('site') or ''} {text}", period)
    if name == "get_finance_summary":
        s = await finance.summary(c, str(args.get("period") or "today"))
        lab = {"hi": "आए {i}, गए {o}, मुनाफ़ा {p}", "mr": "आले {i}, गेले {o}, नफा {p}", "en": "In {i}, out {o}, profit {p}"}
        msg = word(lab, c.lang).format(i=s["money_in_display"], o=s["money_out_display"], p=s["profit_display"])
        return Out("finance", speak_text=msg, card=_card(msg, working=s["profit_how"]))
    return None
