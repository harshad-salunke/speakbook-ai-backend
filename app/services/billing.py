"""Voice invoice: a spoken (or typed) sentence → an editable invoice draft.

"Ramesh ko 2 packet biscuit aur 1 kilo cheeni" → customer Ramesh, two lines, each priced from
the stock (or the price the owner said), with what the stock can cover. The app shows the draft
as a cart; the owner fixes anything and confirms, and tools.create_invoice books it.

Rule 1: quantities and prices come from what the owner said or from the stock. When Gemini
reads the sentence, any number it returns that the owner did not say is dropped (a quantity
becomes 1 and is flagged for a check, a price is looked up in the stock).
"""

import logging
import re

from app.core.config import get_settings
from app.services import calc, gemini, inventory, profiles, rules, tools
from app.services.numbers import fmt_money, numbers_in
from app.services.turnctx import C

log = logging.getLogger("speakbook")
settings = get_settings()

SYSTEM = ("You read what an Indian shop owner said while making a customer's bill (any Indian language or a mix). "
          "Return JSON {\"customer\": name or null, \"items\": [{\"name\", \"qty\", \"unit\", \"price\"}]}. "
          "Use the STOCK spelling for an item when it is the same thing. qty = the number said for that item (1 if "
          "none). price = the price of ONE unit only if the owner said it, else null. Never invent numbers.")


async def _ai_items(c: C, text: str, stock: list[dict]) -> tuple[str | None, list[dict]] | None:
    if not settings.ai_enabled:
        return None
    prompt = (f"STOCK: {[i['name'] for i in stock[:80]]}\nPEOPLE: {[p.name for p in c.people[:60]]}\n"
              f"OWNER SAID: {text}")
    try:
        data = await gemini.json_call(SYSTEM, prompt, max_tokens=800)
    except gemini.GeminiError as e:
        log.warning("invoice draft: %s", e)
        return None
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return None
    out = []
    for it in data["items"]:
        if isinstance(it, dict) and str(it.get("name") or "").strip():
            out.append({"name": str(it["name"]).strip(), "qty": it.get("qty"), "unit": str(it.get("unit") or ""),
                        "price": it.get("price")})
    customer = data.get("customer")
    return (str(customer).strip() if isinstance(customer, str) and customer.strip() else None), out


_NOTHING_RX = re.compile(r"(?<![a-z])(?:kuch\s+(?:bhi\s+)?nahi|kuchh\s+(?:bhi\s+)?nahi|nothing|no items?|kahi\s+nahi)(?![a-z])"
                         r"|कुछ\s+(?:भी\s+)?नहीं|काही\s+नाही|काहीच\s+नाही")


def _rules_items(c: C, text: str) -> tuple[str | None, list[dict]]:
    """Without AI: take the customer out first ("Suresh ko …", a known name), then read the
    rest as bill items, so the name never becomes part of an item."""
    if _NOTHING_RX.search(text.lower()):  # "kuch bhi nahi": no items, never an item called "kuch nahi"
        return None, []
    known = [p.name for p in c.people] + [a for p in c.people for a in (p.aliases or [])]
    toks = [t for t in rules.tokenize(text) if t.text not in rules.BILL_WORDS and t.text not in rules.BILL_FILLER]
    hit = rules.find_person(toks, rules.Vocab(c.regs), known)
    person = None
    if hit.name and hit.index >= 0 and (hit.marker or hit.name in known):
        person = hit.name
        drop = {hit.index} | ({hit.index + 1} if hit.marker and hit.index + 1 < len(toks)
                              and toks[hit.index + 1].text in rules.CASE_MARKERS else set())
        toks = [t for i, t in enumerate(toks) if i not in drop]
    rest = " ".join(t.raw for t in toks).strip(" ,:")
    if not rest:
        return person, []
    intent = rules.parse(f"bill: {rest}", c.regs, [], profiles.can(c.biz, "labour_attendance"))[0]
    if intent.kind != "bill":
        return person, []
    return person, [dict(i) for i in intent.items]


async def draft(c: C, text: str) -> dict:
    stock = await inventory.items(c)
    said = set(numbers_in(text))
    got = await _ai_items(c, text, stock)
    source = "ai"
    if not got or not got[1]:
        got, source = _rules_items(c, text), "rules"
    customer, raw = got
    lines = []
    for it in raw:
        qty = it.get("qty")
        try:
            qty = float(qty) if qty not in (None, "") else 1.0
        except (TypeError, ValueError):
            qty = 1.0
        check = False
        if qty != 1.0 and qty not in said:  # a quantity nobody said
            qty, check = 1.0, True
        price = it.get("price")
        try:
            price = float(price) if price not in (None, "") else None
        except (TypeError, ValueError):
            price = None
        if price is not None and price not in said:
            price = None
        m = inventory.match(stock, it["name"])
        price_source = "said" if price is not None else None
        if price is None:
            price = tools._item_price(c, it["name"])
            if price is None and m and m["price"]:
                price = m["price"]
            price_source = "stock" if price is not None else "missing"
        lines.append({"name": m["name"] if m else it["name"], "qty": qty, "unit": it.get("unit") or (m["unit"] if m else ""),
                      "price": price, "price_source": price_source, "in_stock": m is not None,
                      "available": m["qty"] if m else None, "short": bool(m and qty > m["qty"]), "check_qty": check})
    priced = [l for l in lines if l["price"] is not None]
    total = calc.bill([{"name": l["name"], "qty": l["qty"], "price": l["price"]} for l in priced]).value if priced else 0.0
    person = None
    if customer:
        from app.services import store
        found = store.match_people(customer, c.people)
        person = found[0].name if found else customer
    return {"customer": person, "known_customer": any(p.name == person for p in c.people), "items": lines, "total": total, "total_display": fmt_money(total),
        "missing_prices": [l["name"] for l in lines if l["price"] is None], "parsed_by": source}
