"""Inventory: the shop's stock items with quantity, unit, selling price and value, and the
helpers that tie a sale to the stock register (match a spoken item to a stocked one, price it,
take it out of stock).

Every number here is computed from stored entries and register settings (rule 1): the price of
an item is the last price the owner SAID for it (register settings `prices`, else the last
`rate` on a stock entry); quantities come from calc.stock_levels.
"""

from app.services import store
from app.services.turnctx import C

# Words a planner (or an app form) may use for the price of one unit; all are stored as `rate`.
PRICE_ALIASES = ("price", "mrp", "sale_price", "selling_price", "sell_price", "unit_price", "cost", "daam", "dam",
                 "keemat", "kimat", "per_unit")
QTY_ALIASES = ("quantity", "count", "pieces", "nos", "stock")
NAME_ALIASES = ("name", "product", "item_name", "product_name")


def _num(v) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def normalize_stock_values(values: dict) -> dict:
    """Map whatever key the price / quantity / name arrived under onto the stock register's own
    fields (item, qty, unit, rate). "biscuit, price 10, quantity 50" must keep its price."""
    v = dict(values or {})
    if not v.get("item"):
        for k in NAME_ALIASES:
            if isinstance(v.get(k), str) and v[k].strip():
                v["item"] = v[k].strip()
                break
    if _num(v.get("qty")) is None:
        for k in QTY_ALIASES:
            if _num(v.get(k)) is not None:
                v["qty"] = _num(v[k])
                break
    if not _num(v.get("rate")):
        for k in PRICE_ALIASES:
            n = _num(v.get(k))
            if n:
                v["rate"] = n
                break
    for k in PRICE_ALIASES + QTY_ALIASES + NAME_ALIASES:
        v.pop(k, None)
    if _num(v.get("qty")) is not None:
        v["qty"] = _num(v["qty"])
    if _num(v.get("rate")) is not None:
        v["rate"] = _num(v["rate"])
    return v


def _key(name: str) -> str:
    return " ".join(str(name or "").strip().lower().replace("-", " ").split())


def _singular(name: str) -> str:
    n = _key(name)
    for suf in ("es", "s"):
        if len(n) > 4 and n.endswith(suf):
            return n[: -len(suf)]
    return n


def stock_regs(c: C) -> list:
    """Quantity registers that hold shop stock (not a daily milk/collection log)."""
    return [r for r in c.kinds("quantity") if not r.spec.get("daily")]


async def items(c: C) -> list[dict]:
    """Every stocked item with its level, price, value and how fast it sells (from the stock
    ledger: items + stock_movements, see services/ledger.py)."""
    from app.services import ledger

    if not stock_regs(c):
        return []
    return await ledger.levels(c)


def match(stock: list[dict], name: str) -> dict | None:
    """The stocked item a spoken name means ("biscuits" → "biscuit", "Parle G" → "parle-g")."""
    if not name:
        return None
    want, want_s = _key(name), _singular(name)
    best, best_score = None, 0.0
    for it in stock:
        keys = [it["key"], *[_key(a) for a in it.get("aliases") or []]]
        if want in keys or want_s in keys or any(_singular(k) == want_s for k in keys):
            return it
    from app.services import ledger

    part = ledger.partial_match([(it, [it["key"], *[_key(a) for a in it.get("aliases") or []]]) for it in stock], name)
    if part is not None:
        return part
    for it in stock:
        keys = [it["key"], *[_key(a) for a in it.get("aliases") or []]]
        for k in keys:
            score = store.name_score(k, want)
            if score > best_score:
                best, best_score = it, score
    return best if best_score >= 0.85 else None


def summary(stock: list[dict]) -> dict:
    return {
        "items": len(stock),
        "value": round(sum(i["value"] for i in stock), 2),
        "low": sum(1 for i in stock if i["status"] == "low"),
        "out": sum(1 for i in stock if i["status"] == "out"),
        "unpriced": sum(1 for i in stock if not i["price"]),
    }
