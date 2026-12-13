"""Catalog + stock ledger (Feature C).

Design (see docs/DECISIONS.md): an Entry in a stock register stays the atomic record of every
stock change — spoken ("10 bori aata aaya"), sold on a bill, used on a site, bought on a scanned
purchase bill, or a manual count. `sync()` turns each such entry into exactly one
`stock_movements` row (linked by entry_id) against an `items` catalog row. Every stock figure
reads only movements whose entry is not deleted, so Undo / delete of the entry (or of the whole
batch: a bill, a purchase) takes its stock effect away with nothing else to keep in step.

Numbers: levels come from calc.stock_level (an adjust resets the level), low-stock lines from
calc.learned_min_qty (14 days of use × 3 days) unless the owner set one by voice.
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.core.clock import now_ist
from app.models import Entry, Item, Site, StockMovement
from app.services import calc, profiles, store
from app.services.calc import IST
from app.services.turnctx import C


def _key(name: str) -> str:
    return " ".join(str(name or "").strip().lower().replace("-", " ").split())


def _singular(n: str) -> str:
    for suf in ("es", "s"):
        if len(n) > 4 and n.endswith(suf):
            return n[: -len(suf)]
    return n


def stock_regs(c: C) -> list:
    """Quantity registers that hold stock (not a daily milk log)."""
    return [r for r in c.kinds("quantity") if not r.spec.get("daily")]


def _aware(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=IST)


# ── items ─────────────────────────────────────────────────────────────────────────────────
async def all_items(c: C) -> list[Item]:
    rows = await c.db.execute(select(Item).where(Item.business_id == c.biz.id, Item.active == 1))
    return list(rows.scalars())


def _part_of(want: str, key: str) -> bool:
    """Every spoken word is in the item's name ("parle g" in "parle g biscuit"), or the spoken name
    is the name's first words run together ("parleg" -> "parle g biscuit"). Never the reverse:
    "crude oil" is not the item "oil"."""
    ww = [_singular(w) for w in want.split()]
    kw = [_singular(w) for w in key.split()]
    if len(kw) <= len(ww) and set(kw) == set(ww):
        return False  # the same name: the exact check owns it
    if set(ww) <= set(kw):
        return True
    flat = want.replace(" ", "")
    return any(flat == "".join(key.split()[:n]) for n in range(2, len(kw) + 1))


def partial_match(cands: list[tuple[object, list[str]]], name: str):
    """The one candidate a short spoken name means: "Parle G" -> "Parle G biscuit" when that is the
    only item it fits. Two or more fit ("biscuit": Parle G and Good Day) -> None, never a guess.
    cands: (item, its keys: name + aliases, already _key'd)."""
    want = _key(name)
    if len(want.replace(" ", "")) < 3:
        return None
    hits = [obj for obj, keys in cands if any(k and _part_of(want, k) for k in keys)]
    hits = list({id(h): h for h in hits}.values())
    return hits[0] if len(hits) == 1 else None


def match_item(items: list[Item], name: str, threshold: float = 0.85) -> Item | None:
    """'atta' -> aata, 'biscuits' -> biscuit, 'Fortune tel 1L' -> tel (alias), 'Parle G' -> Parle G
    biscuit (the only item it is part of)."""
    want = _key(name)
    if not want:
        return None
    ws = _singular(want)
    for it in items:
        keys = [it.key, *[_key(a) for a in (it.aliases or [])]]
        if want in keys or ws in keys or any(_singular(k) == ws for k in keys):
            return it
    part = partial_match([(it, [it.key, *[_key(a) for a in (it.aliases or [])]]) for it in items], want)
    if part is not None:
        return part
    best, score = None, 0.0
    for it in items:
        for k in [it.key, *[_key(a) for a in (it.aliases or [])]]:
            s = store.name_score(k, want)
            if s > score:
                best, score = it, s
    return best if score >= threshold else None


def catalog_entry(c: C, name: str) -> dict | None:
    """The persona catalog row a spoken name is an exact alias of (never a fuzzy guess)."""
    want = _key(name)
    for row in profiles.of(c.biz).get("catalog") or []:
        if want == _key(row["name"]) or want in {_key(a) for a in row.get("aliases") or []}:
            return row
    return None


def catalog_guess(c: C, text: str) -> dict | None:
    """A scanned line ("Fortune tel 1L", "UltraTech cement 50kg") → the catalog row whose name or
    alias appears in it as whole words (longest wins). Only a suggestion for the review screen."""
    import re

    low = f" {_key(text)} "
    best, size = None, 0
    for row in profiles.of(c.biz).get("catalog") or []:
        for a in [row["name"], *(row.get("aliases") or [])]:
            k = _key(a)
            if k and len(k) > size and re.search(rf"(?<![\wऀ-ॿ]){re.escape(k)}(?![\wऀ-ॿ])", low):
                best, size = row, len(k)
    return best


async def resolve_item(c: C, name: str, unit: str = "", register_id: str | None = None,
                       items: list[Item] | None = None, create: bool = True) -> Item | None:
    items = items if items is not None else await all_items(c)
    found = match_item(items, name)
    if found or not create:
        return found
    cat = catalog_entry(c, name)
    canon = cat["name"] if cat else str(name).strip()
    found = match_item(items, canon, threshold=0.99) if cat else None
    if found:
        return found
    it = Item(business_id=c.biz.id, name=canon, key=_key(canon), unit=profiles.unit_of(unit) or (cat or {}).get("unit", ""),
              aliases=list(dict.fromkeys([*(cat or {}).get("aliases", []), *([name] if _key(name) != _key(canon) else [])])),
              category=(cat or {}).get("category", ""), register_id=register_id)
    c.db.add(it)
    await c.db.flush()
    items.append(it)
    return it


# ── sync: entries -> movements ────────────────────────────────────────────────────────────
def _kind(values: dict, qty: float) -> tuple[str, str]:
    if values.get("set"):
        return "adjust", "manual"
    src = values.get("source")
    if values.get("purchase_id") or src == "purchase":
        return "in", "purchase"
    if qty >= 0:
        return "in", src if src in ("manual", "document", "return") else "manual"
    if values.get("doc_id") or src == "document":
        return "out", "document"
    if values.get("sale") or src == "sale":
        return "out", "sale"
    return "out", "usage"


async def sync(c: C) -> int:
    """Create the movement for every stock entry that has none yet. Idempotent; cheap when
    nothing is new. Returns how many movements were added."""
    regs = stock_regs(c)
    if not regs:
        return 0
    have = set((await c.db.execute(select(StockMovement.entry_id).where(
        StockMovement.business_id == c.biz.id, StockMovement.entry_id.is_not(None)))).scalars())
    rows = (await c.db.execute(select(Entry).where(
        Entry.business_id == c.biz.id, Entry.register_id.in_([r.id for r in regs]),
        Entry.deleted_at.is_(None)).order_by(Entry.occurred_at))).scalars().all()
    new = [e for e in rows if e.id not in have]
    if not new:
        return 0
    items = await all_items(c)
    added = 0
    for e in new:
        v = e.values_json or {}
        name = str(v.get("item") or "").strip()
        if not name:
            continue
        reg = c.reg_by_id(e.register_id)
        it = await resolve_item(c, name, str(v.get("unit") or ""), e.register_id, items)
        if it is None:
            continue
        if v.get("unit") and not it.unit:
            it.unit = profiles.unit_of(v["unit"])
        try:
            qty = float(v.get("qty") or 0)
        except (TypeError, ValueError):
            qty = 0.0
        mtype, source = _kind(v, qty)
        rate = v.get("rate")
        if rate not in (None, "", 0) and source != "purchase":
            it.sell_price = float(rate)
        elif it.sell_price is None and reg is not None:
            prices = {str(k).lower(): p for k, p in ((reg.settings or {}).get("prices") or {}).items()}
            if prices.get(it.key):
                it.sell_price = float(prices[it.key])
        if v.get("buy_rate") not in (None, "", 0):
            it.last_buy_price = float(v["buy_rate"])
        if not qty and not v.get("set"):
            continue  # a price-only entry
        c.db.add(StockMovement(
            business_id=c.biz.id, item_id=it.id, site_id=v.get("site_id") or None,
            qty=0.0 if mtype == "adjust" else qty, set_to=qty if mtype == "adjust" else None, type=mtype,
            source=source, source_id=v.get("purchase_id") or v.get("doc_id") or None, entry_id=e.id,
            note=str(v.get("note") or v.get("reason") or "")[:200], created_by=e.created_by or "",
            occurred_at=e.occurred_at))
        added += 1
    await c.db.flush()
    return added


async def live_moves(c: C, item_ids: list[str] | None = None, site_id: str | None = None) -> list[dict]:
    """Movements whose entry is still there (Undo / delete removes the effect)."""
    q = (select(StockMovement, Entry.deleted_at).outerjoin(Entry, Entry.id == StockMovement.entry_id)
         .where(StockMovement.business_id == c.biz.id))
    if item_ids:
        q = q.where(StockMovement.item_id.in_(item_ids))
    if site_id:
        q = q.where(StockMovement.site_id == site_id)
    out = []
    for m, deleted in (await c.db.execute(q)).all():
        if deleted is not None:
            continue
        out.append({"id": m.id, "item_id": m.item_id, "site_id": m.site_id, "qty": m.qty, "set_to": m.set_to,
                    "type": m.type, "source": m.source, "source_id": m.source_id, "note": m.note,
                    "entry_id": m.entry_id, "occurred_at": _aware(m.occurred_at)})
    return out


# ── levels ────────────────────────────────────────────────────────────────────────────────
DEFAULT_LOW = 5.0


async def levels(c: C, site_id: str | None = None) -> list[dict]:
    """Every item with qty, unit, prices, value (qty × last buy price, else sell price), low line,
    status and how fast it moves. The shape is the one the app's Stock tab reads."""
    await sync(c)
    items = await all_items(c)
    moves = await live_moves(c, site_id=site_id)
    by_item: dict[str, list[dict]] = {}
    for m in moves:
        by_item.setdefault(m["item_id"], []).append(m)
    regs = {r.id: r for r in stock_regs(c)}
    sites = {s.id: s.name for s in await all_sites(c)} if profiles.can(c.biz, "sites") else {}
    now = calc.now_ist()
    today = now.date()
    out = []
    for it in items:
        mv = by_item.get(it.id, [])
        if site_id and not mv:
            continue
        if not mv and it.sell_price is None and it.last_buy_price is None:
            continue  # a catalog row nobody has used yet
        qty = calc.stock_level(mv)
        outs = [m for m in mv if m["type"] == "out"]

        def used(days: int) -> float:
            since = today - timedelta(days=days - 1)
            return round(sum(-m["qty"] for m in outs if m["occurred_at"].astimezone(IST).date() >= since), 3)

        sold_7, sold_30 = used(7), used(30)
        last = max((m["occurred_at"].astimezone(IST).date() for m in outs), default=None)
        reg = regs.get(it.register_id or "")
        fallback_low = float(((reg.settings if reg else {}) or {}).get("low_stock") or
                             ((reg.spec if reg else {}) or {}).get("low_stock") or DEFAULT_LOW)
        learned = calc.learned_min_qty(outs, now)
        low_at = float(it.min_qty) if it.min_qty is not None else (learned if learned is not None else fallback_low)
        price = float(it.sell_price or 0)
        cost = float(it.last_buy_price or 0)
        per_day = sold_30 / 30
        status = "out" if qty <= 0 else "low" if qty <= low_at else "ok"
        site_qty = {}
        if sites:
            for sid in {m["site_id"] for m in mv if m["site_id"]}:
                site_qty[sites.get(sid, sid)] = calc.stock_level([m for m in mv if m["site_id"] == sid])
        out.append({
            "id": it.id, "key": it.key, "name": it.name, "aliases": it.aliases or [], "hsn": it.hsn or "",
            "register_id": it.register_id or (next(iter(regs), None)),
            "register_key": reg.key if reg else (next(iter(regs.values())).key if regs else ""),
            "qty": qty, "unit": it.unit or "", "price": price, "buy_price": cost or None,
            "value": round(max(qty, 0) * (cost or price), 2), "low_at": round(low_at, 2),
            "min_qty_source": "owner" if it.min_qty is not None else "learned" if learned is not None else "default",
            "status": status, "sold_7d": sold_7, "sold_30d": sold_30,
            "last_sold": last.isoformat() if last else None,
            "days_cover": round(qty / per_day, 1) if per_day > 0 and qty > 0 else None,
            "per_day": round(per_day, 2), "sites": site_qty, "category": it.category or "",
            "last_moved": max((m["occurred_at"] for m in mv), default=_aware(it.created_at) if it.created_at
                              else now).astimezone(IST).isoformat(),
        })
    out.sort(key=lambda x: ({"out": 0, "low": 1, "ok": 2}[x["status"]], x["name"].lower()))
    return out


async def history(c: C, item_id: str, limit: int = 100) -> dict:
    it = await c.db.get(Item, item_id)
    if it is None or it.business_id != c.biz.id:
        return {}
    await sync(c)
    moves = sorted(await live_moves(c, [item_id]), key=lambda m: m["occurred_at"])
    sites = {s.id: s.name for s in await all_sites(c)}
    level, rows = 0.0, []
    for m in moves:
        before = level
        level = float(m["set_to"]) if m["type"] == "adjust" and m["set_to"] is not None else level + m["qty"]
        rows.append({"id": m["id"], "type": m["type"], "source": m["source"], "qty": round(level - before, 3),
                     "level": round(level, 3), "note": m["note"], "site": sites.get(m["site_id"] or "", ""),
                     "entry_id": m["entry_id"], "date": m["occurred_at"].astimezone(IST).isoformat()})
    rows.reverse()
    return {"item": {"id": it.id, "name": it.name, "unit": it.unit, "sell_price": it.sell_price,
                     "last_buy_price": it.last_buy_price, "min_qty": it.min_qty, "aliases": it.aliases or []},
            "level": round(level, 3), "movements": rows[:limit]}


def summary(stock: list[dict]) -> dict:
    return {"items": len(stock), "value": round(sum(i["value"] for i in stock), 2),
            "low": sum(1 for i in stock if i["status"] == "low"), "out": sum(1 for i in stock if i["status"] == "out"),
            "unpriced": sum(1 for i in stock if not i["price"])}


# ── changes (all go through entries so Undo works) ────────────────────────────────────────
def default_reg(c: C):
    regs = stock_regs(c)
    want = profiles.of(c.biz).get("stock_register")
    return next((r for r in regs if r.key == want), None) or (regs[0] if regs else None)


async def adjust(c: C, name: str, set_to: float | None = None, delta: float | None = None, unit: str = "",
                 reason: str = "", site_id: str | None = None) -> dict:
    """'aata ka stock 25 kilo kar do' -> an adjust entry (set); '5 kilo kam karo' -> a delta."""
    from app.services import tools

    reg = default_reg(c)
    if reg is None:
        raise ValueError("no stock register")
    it = await resolve_item(c, name, unit, reg.id)
    values = {"item": it.name, "unit": profiles.unit_of(unit) or it.unit, "source": "manual",
              "reason": reason or "manual correction"}
    if site_id:
        values["site_id"] = site_id
    if set_to is not None:
        values.update({"qty": float(set_to), "set": True})
    else:
        values["qty"] = float(delta or 0)
    out = await tools.save_entries(c, [{"register_id": reg.id, "amount": 0, "delta": 0, "values": values}])
    await sync(c)
    lv = next((i for i in await levels(c) if i["id"] == it.id), None)
    return {"item": lv, "out": out}


async def set_min(c: C, name: str, qty: float) -> Item | None:
    it = await resolve_item(c, name, create=False)
    if it is None:
        return None
    it.min_qty = float(qty)
    await c.db.commit()
    return it


async def set_price(c: C, name: str, sell: float | None = None, buy: float | None = None) -> Item | None:
    it = await resolve_item(c, name)
    if sell is not None:
        it.sell_price = float(sell)
    if buy is not None:
        it.last_buy_price = float(buy)
    await c.db.commit()
    return it


# ── sites (contractor) ────────────────────────────────────────────────────────────────────
async def all_sites(c: C, active_only: bool = False) -> list[Site]:
    q = select(Site).where(Site.business_id == c.biz.id)
    if active_only:
        q = q.where(Site.status == "active")
    return list((await c.db.execute(q.order_by(Site.created_at))).scalars())


def find_site_in(text: str, sites: list[Site]) -> Site | None:
    """A site named in a sentence: 'Kothrud pe 12 mazdoor' -> Kothrud."""
    low = (text or "").lower()
    words = [w.strip(".,!?।") for w in low.split()]
    best, score = None, 0.0
    for s in sites:
        for n in [s.name, *(s.aliases or [])]:
            n = n.lower()
            if n and n in low:
                return s
            for w in words:
                sc = store.name_score(w, n)
                if sc > score:
                    best, score = s, sc
    return best if score >= 0.88 else None


async def get_or_create_site(c: C, name: str) -> Site:
    sites = await all_sites(c)
    found = find_site_in(name, sites)
    if found:
        return found
    s = Site(business_id=c.biz.id, name=name.strip().title() if name.isascii() else name.strip())
    c.db.add(s)
    await c.db.flush()
    return s
