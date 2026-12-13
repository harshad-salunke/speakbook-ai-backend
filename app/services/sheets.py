"""Dynamic business data sheets: configure them from the catalog, validate every spec and row,
and read rows from any of the three sources (register entries, people, generic rows).

Every function takes the business explicitly and filters by business_id: sheets of one
business are never visible to another.
"""

import re
from datetime import date, datetime, timezone

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now_ist
from app.models import Business, Entry, Person, Register, Sheet, SheetRow
from app.services import catalog, store
from app.services.calc import IST
from app.services.personas import t, title_in

PLATFORM_VERSION = 1
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
MAX_COLUMNS = 30
MAX_ENUM = 30


class SheetError(ValueError):
    """A spec or row that failed validation. Message is safe to show the owner."""


class NotFound(SheetError):
    """The thing does not exist for THIS business (missing, or another business's): HTTP 404 (rule 2).
    Still a SheetError, so every existing `except SheetError` keeps working."""


def http_status(e: Exception) -> int:
    return 404 if isinstance(e, NotFound) else 422


# ── configuration ─────────────────────────────────────────────────────────────────────────
def active_modules(biz: Business) -> list[str]:
    return list((biz.profile_json or {}).get("modules") or [])


def _set_profile(biz: Business, **kw) -> None:
    # Reassign so SQLAlchemy sees the JSON change.
    biz.profile_json = {**(biz.profile_json or {}), **kw}


def _register_columns(spec: dict) -> list[dict]:
    cols = [catalog.col("date", t("Date", "तारीख", "तारीख"), "date", readonly=True)]
    if spec.get("person_required") or spec.get("person_noun") or spec.get("kind") in ("ledger", "attendance"):
        cols.append(catalog.col("person", spec.get("person_noun") or t("Person", "व्यक्ति", "व्यक्ती"), readonly=True))
    if spec.get("kind") in ("ledger", "money", "order", "collection"):
        cols.append(catalog.col("amount", t("Amount", "रकम", "रक्कम"), "money", readonly=True))
    for f in spec.get("fields", []):
        if f.get("key") == "amount":
            continue
        ftype = f.get("type") if f.get("type") in catalog.COLUMN_TYPES else "text"
        cols.append(catalog.col(f["key"], f.get("label") or {"en": f["key"]}, ftype, readonly=True))
    return cols


async def sheets(db: AsyncSession, biz: Business) -> list[Sheet]:
    rows = await db.execute(select(Sheet).where(Sheet.business_id == biz.id).order_by(Sheet.position))
    return list(rows.scalars())


async def get_sheet(db: AsyncSession, biz: Business, sheet_id: str) -> Sheet:
    s = await db.get(Sheet, sheet_id)
    if s is None or s.business_id != biz.id:
        raise NotFound("Sheet not found")
    return s


async def configure(db: AsyncSession, biz: Business, modules: list[str] | None = None) -> list[Sheet]:
    """Make sure the business has its modules and sheets. Idempotent: existing sheets and data
    are never touched; only missing ones are added. Runs at onboarding and, for businesses made
    before the platform existed, on first use."""
    existing = await sheets(db, biz)
    regs = await store.registers(db, biz)
    have = {s.key for s in existing}
    configured = (biz.profile_json or {}).get("platform_version") == PLATFORM_VERSION and existing
    # A register added by voice after setup still needs its register-view sheet (gap G4).
    if configured and modules is None and all(r.key in have for r in regs):
        return existing
    mods = catalog.resolve_modules(modules if modules is not None
                                   else active_modules(biz) or catalog.business_type(biz.persona)["essential"])
    pos = max([s.position for s in existing], default=-1) + 1
    added: list[Sheet] = []
    for reg in regs:  # every voice register is also a sheet
        if reg.key in have:
            continue
        spec = reg.fields_json or {}
        added.append(Sheet(business_id=biz.id, key=reg.key, title=spec.get("title") or {"en": reg.title},
                           icon=spec.get("icon", "book"), module=catalog.module_for_register(reg.key, mods),
                           source="register", register_id=reg.id, columns_json=_register_columns(spec),
                           origin="register", position=pos))
        have.add(reg.key)
        pos += 1
    for key in catalog.template_sheets(mods):
        if key in have:
            continue
        tpl = catalog.SHEET_TEMPLATES[key]
        module = next((m for m in mods if key in catalog.MODULES[m].get("sheets", [])), "custom")
        added.append(Sheet(business_id=biz.id, key=key, title=tpl["title"], icon=tpl["icon"], module=module,
                           source=tpl.get("source", "table"), columns_json=list(tpl["columns"]),
                           origin="template", position=pos))
        have.add(key)
        pos += 1
    for s in added:
        db.add(s)
    _set_profile(biz, modules=sorted(set(active_modules(biz)) | set(mods), key=list(catalog.MODULES).index),
                 platform_version=PLATFORM_VERSION)
    await db.commit()
    return await sheets(db, biz)


# ── spec validation ───────────────────────────────────────────────────────────────────────
def validate_column(c: dict, sheet_keys: set[str]) -> dict:
    if not isinstance(c, dict):
        raise SheetError("Column must be an object")
    key = str(c.get("key") or "").strip()
    if not KEY_RE.match(key):
        raise SheetError(f"Bad column key '{key}': use lowercase letters, digits and _")
    ctype = c.get("type") or "text"
    if ctype not in catalog.COLUMN_TYPES:
        raise SheetError(f"Unknown column type '{ctype}'")
    title = c.get("title") or {"en": key.replace("_", " ").title()}
    if isinstance(title, str):
        title = {"en": title}
    if not isinstance(title, dict) or not any(str(v).strip() for v in title.values()):
        raise SheetError(f"Column '{key}' needs a title")
    out = {"key": key, "title": {k: str(v)[:60] for k, v in title.items()}, "type": ctype,
           "required": bool(c.get("required"))}
    if ctype == "enum":
        opts = [str(o).strip()[:40] for o in (c.get("options") or []) if str(o).strip()]
        if not 1 <= len(opts) <= MAX_ENUM or len(set(opts)) != len(opts):
            raise SheetError(f"Column '{key}' needs 1-{MAX_ENUM} distinct options")
        out["options"] = opts
    if ctype in ("number", "money"):
        for b in ("min", "max"):
            if c.get(b) is not None:
                try:
                    out[b] = float(c[b])
                except (TypeError, ValueError):
                    raise SheetError(f"Column '{key}' has a bad {b}")
        if "min" in out and "max" in out and out["min"] > out["max"]:
            raise SheetError(f"Column '{key}': min is above max")
    if ctype == "link":
        target = str(c.get("target") or "")
        if target not in sheet_keys:
            raise SheetError(f"Column '{key}' links to unknown sheet '{target}'")
        out["target"] = target
    return out


def validate_sheet_spec(spec: dict, existing_keys: set[str]) -> dict:
    key = str(spec.get("key") or "").strip()
    if not KEY_RE.match(key):
        raise SheetError(f"Bad sheet key '{key}'")
    if key in existing_keys:
        raise SheetError(f"A sheet '{key}' already exists")
    title = spec.get("title") or {}
    if isinstance(title, str):
        title = {"en": title}
    if not any(str(v).strip() for v in title.values()):
        raise SheetError("Sheet needs a title")
    cols = spec.get("columns") or []
    if not 1 <= len(cols) <= MAX_COLUMNS:
        raise SheetError(f"Sheet needs 1-{MAX_COLUMNS} columns")
    keys = existing_keys | {key}
    clean = [validate_column(c, keys) for c in cols]
    if len({c["key"] for c in clean}) != len(clean):
        raise SheetError("Column keys must be unique")
    if not any(c["type"] in ("text", "date") for c in clean):
        raise SheetError("Sheet needs at least one text or date column to name its rows")
    return {"key": key, "title": {k: str(v)[:60] for k, v in title.items()}, "columns": clean,
            "icon": str(spec.get("icon") or "table_chart")[:40], "module": str(spec.get("module") or "custom")[:40]}


# ── row validation ────────────────────────────────────────────────────────────────────────
def parse_date(v) -> str:
    if isinstance(v, (date, datetime)):
        return v.date().isoformat() if isinstance(v, datetime) else v.isoformat()
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y", "%d-%m-%y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    raise SheetError(f"'{s}' is not a date (use YYYY-MM-DD)")


def label_of(sheet_columns: list[dict], values: dict) -> str:
    for c in sheet_columns:
        if c["type"] == "text" and values.get(c["key"]):
            return str(values[c["key"]])
    return ""


async def _resolve_link(db: AsyncSession, biz: Business, target_key: str, value) -> str:
    """A link value may be a row id or a label ('Aata'). Unknown labels are refused, never
    created: the Data Management Agent proposes a new row instead."""
    target = (await db.execute(select(Sheet).where(Sheet.business_id == biz.id, Sheet.key == target_key))).scalar_one_or_none()
    if target is None:
        raise SheetError(f"Linked sheet '{target_key}' is not set up")
    sval = str(value).strip()
    if target.source == "people":
        people = await store.people(db, biz)
        if any(p.id == sval for p in people):
            return sval
        found = store.match_people(sval, people)
        if found:
            return found[0].id
        raise SheetError(f"No {title_in(target.title, 'en').lower()} named '{sval}'")
    rows = await table_rows(db, target)
    if any(r.id == sval for r in rows):
        return sval
    best, score = None, 0.0
    for r in rows:
        s = store.name_score(sval, label_of(target.columns_json, r.values_json or {}))
        if s > score:
            best, score = r, s
    if best is not None and score >= 0.85:
        return best.id
    raise SheetError(f"No {title_in(target.title, 'en').lower()} named '{sval}'")


async def validate_row(db: AsyncSession, biz: Business, sheet: Sheet, values: dict, partial: bool = False) -> dict:
    cols = {c["key"]: c for c in sheet.columns_json or []}
    unknown = [k for k in values if k not in cols]
    if unknown:
        raise SheetError(f"Unknown column(s): {', '.join(unknown)}")
    out: dict = {}
    for key, c in cols.items():
        if c.get("readonly"):
            continue
        v = values.get(key)
        empty = v is None or (isinstance(v, str) and not v.strip())
        if empty:
            if c.get("required") and not partial:
                raise SheetError(f"'{title_in(c['title'], 'en')}' is required")
            if key in values:
                out[key] = None
            continue
        ct = c["type"]
        if ct in ("number", "money"):
            try:
                num = float(str(v).replace(",", "").replace("₹", "").strip())
            except ValueError:
                raise SheetError(f"'{title_in(c['title'], 'en')}' must be a number")
            if c.get("min") is not None and num < c["min"] or c.get("max") is not None and num > c["max"]:
                raise SheetError(f"'{title_in(c['title'], 'en')}' {num:g} is out of range")
            out[key] = round(num, 2)
        elif ct == "date":
            out[key] = parse_date(v)
        elif ct == "enum":
            sv = str(v).strip()
            match = next((o for o in c["options"] if o.lower() == sv.lower()), None)
            if match is None:
                raise SheetError(f"'{sv}' is not one of: {', '.join(c['options'])}")
            out[key] = match
        elif ct == "phone":
            digits = re.sub(r"\D", "", str(v))
            if not 10 <= len(digits) <= 13:
                raise SheetError(f"'{v}' is not a phone number")
            out[key] = digits
        elif ct == "bool":
            out[key] = str(v).strip().lower() in ("1", "true", "yes", "haan", "ha", "हाँ", "हो")
        elif ct == "link":
            out[key] = await _resolve_link(db, biz, c["target"], v)
        else:
            out[key] = str(v).strip()[:500]
    return out


# ── rows ──────────────────────────────────────────────────────────────────────────────────
async def table_rows(db: AsyncSession, sheet: Sheet) -> list[SheetRow]:
    q = (select(SheetRow).where(SheetRow.sheet_id == sheet.id, SheetRow.business_id == sheet.business_id,
                                SheetRow.deleted_at.is_(None)).order_by(SheetRow.created_at.desc()))
    return list((await db.execute(q)).scalars())


async def _link_labels(db: AsyncSession, biz: Business, sheet: Sheet) -> dict[str, str]:
    targets = {c["target"] for c in sheet.columns_json or [] if c["type"] == "link"}
    labels: dict[str, str] = {}
    if not targets:
        return labels
    for s in await sheets(db, biz):
        if s.key not in targets:
            continue
        if s.source == "people":
            labels.update({p.id: p.name for p in await store.people(db, biz)})
        else:
            labels.update({r.id: label_of(s.columns_json, r.values_json or {}) for r in await table_rows(db, s)})
    return labels


async def rows_json(db: AsyncSession, biz: Business, sheet: Sheet, limit: int = 500) -> list[dict]:
    """Rows as {id, values, display, editable, source, created_at}; display holds link labels."""
    if sheet.source == "register":
        reg = await db.get(Register, sheet.register_id) if sheet.register_id else None
        if reg is None or reg.business_id != biz.id:
            return []
        stock = await _stock_rows(db, biz, reg) if reg.kind == "quantity" else None
        if stock is not None:
            return stock[:limit]
        people = {p.id: p.name for p in await store.people(db, biz)}
        out = []
        for e in await store.entries(db, biz.id, [reg.id], limit=limit):
            d = store.as_dict(e)
            vals = {k: v for k, v in (e.values_json or {}).items() if k not in ("batch", "flow")}
            vals.update({"date": d["occurred_at"].astimezone(IST).date().isoformat(),
                         "person": people.get(e.person_id or "", ""), "amount": e.amount})
            out.append({"id": e.id, "values": vals, "display": {}, "editable": False, "source": e.source,
                        "created_at": d["occurred_at"].astimezone(IST).isoformat()})
        return out
    if sheet.source == "people":
        bal: dict[str, float] = {}
        for e in await store.entries(db, biz.id):
            if e.person_id:
                bal[e.person_id] = bal.get(e.person_id, 0.0) + (e.delta or 0.0)
        return [{"id": p.id, "values": {"name": p.name, "phone": p.phone or p.whatsapp,
                                        "balance": round(bal.get(p.id, 0.0), 2)},
                 "display": {}, "editable": True, "source": "people",
                 "created_at": _iso(p.created_at)} for p in await store.people(db, biz)][:limit]
    labels = await _link_labels(db, biz, sheet)
    out = []
    for r in (await table_rows(db, sheet))[:limit]:
        vals = r.values_json or {}
        display = {c["key"]: labels.get(str(vals.get(c["key"])), "") for c in sheet.columns_json
                   if c["type"] == "link" and vals.get(c["key"])}
        out.append({"id": r.id, "values": vals, "display": display, "editable": True, "source": r.source,
                    "created_at": _iso(r.created_at)})
    return out


async def _stock_rows(db: AsyncSession, biz: Business, reg: Register) -> list[dict] | None:
    """A stock notebook reads one row per item: what is in the shop now, not every movement.
    "Parle-G 1 aaya", "Parle-G 2 becha" and a price-only "crude oil rate 100" are movements of one
    item (ledger.levels sums them, calc rules); each movement is still in the register (Open
    register) and in the item's history. Newest-moved first, as the entry list was. None for a
    quantity register that is a daily log (milk), which keeps one row per entry."""
    from app.services import ledger, turnctx

    c = await turnctx.load(db, biz, "", None, {}, source="sheet")
    if reg.id not in {r.id for r in ledger.stock_regs(c)}:
        return None  # a daily log (milk): every entry is its own row
    all_levels = await ledger.levels(c)
    items = [i for i in all_levels if i["register_id"] == reg.id]
    await db.commit()  # movements sync() added for new entries
    # The newest movement's own details (bill no, supplier, note) stay on the item's row.
    latest: dict[str, dict] = {}
    for m in await ledger.live_moves(c, [i["id"] for i in items]):
        if m["entry_id"] and (m["item_id"] not in latest or m["occurred_at"] >= latest[m["item_id"]]["occurred_at"]):
            latest[m["item_id"]] = m
    entries = {}
    if latest:
        q = select(Entry).where(Entry.business_id == biz.id, Entry.id.in_([m["entry_id"] for m in latest.values()]))
        entries = {e.id: e for e in (await db.execute(q)).scalars()}
    out = []
    for it in items:
        e = entries.get((latest.get(it["id"]) or {}).get("entry_id") or "")
        vals = {k: v for k, v in ((e.values_json if e else None) or {}).items()
                if k not in ("batch", "flow", "set", "sale", "source", "purchase_id", "doc_id", "site_id")}
        vals.update({"date": it["last_moved"][:10], "item": it["name"], "qty": it["qty"], "unit": it["unit"],
                     "rate": it["price"] or it["buy_price"] or None})
        out.append({"id": it["id"], "values": vals, "display": {}, "editable": False, "source": "stock",
                    "created_at": it["last_moved"]})
    # An item named only by entries with no quantity and no rate (an imported list: "Badam ₹500")
    # has no movement and no price, so ledger.levels leaves it out. It is still written in this
    # notebook (the register card counts it), so it gets a row from its newest entry, qty 0.
    shown = {i["id"] for i in all_levels}  # an item listed anywhere keeps that one row
    known = await ledger.all_items(c)
    seen: set[str] = set()
    for e in await store.entries(db, biz.id, [reg.id]):  # newest first
        v = e.values_json or {}
        name = str(v.get("item") or "").strip()
        it = ledger.match_item(known, name) if name else None
        ident = it.id if it else ledger._key(name)
        if not ident or ident in shown or ident in seen:
            continue
        seen.add(ident)
        at = store.as_dict(e)["occurred_at"].astimezone(IST)
        vals = {k: x for k, x in v.items()
                if k not in ("batch", "flow", "set", "sale", "source", "purchase_id", "doc_id", "site_id")}
        vals.update({"date": at.date().isoformat(), "item": it.name if it else name, "qty": 0.0,
                     "unit": v.get("unit") or (it.unit if it else ""),
                     "rate": v.get("rate") or e.amount or None, "amount": e.amount})
        out.append({"id": it.id if it else e.id, "values": vals, "display": {}, "editable": False,
                    "source": "stock", "created_at": at.isoformat()})
    out.sort(key=lambda r: r["created_at"], reverse=True)
    return out


def _iso(d: datetime | None) -> str:
    if d is None:
        return ""
    if d.tzinfo is None:
        d = d.replace(tzinfo=IST)
    return d.astimezone(IST).isoformat()


async def add_row(db: AsyncSession, biz: Business, sheet: Sheet, values: dict, source: str, user_id: str) -> dict:
    if sheet.source == "register":
        raise SheetError("Add to this sheet by speaking or from its register")
    clean = await validate_row(db, biz, sheet, values)
    if sheet.source == "people":
        people = await store.people(db, biz)
        if store.match_people(clean["name"], people, threshold=0.99):
            raise SheetError(f"'{clean['name']}' already exists")
        p = Person(business_id=biz.id, name=clean["name"], phone=clean.get("phone") or "")
        db.add(p)
        await db.commit()
        return {"id": p.id, "values": {"name": p.name, "phone": p.phone, "balance": 0.0}}
    row = SheetRow(business_id=biz.id, sheet_id=sheet.id, values_json=clean, source=source, created_by=user_id)
    db.add(row)
    await db.commit()
    return {"id": row.id, "values": clean}


async def update_row(db: AsyncSession, biz: Business, sheet: Sheet, row_id: str, values: dict) -> dict:
    if sheet.source == "register":
        raise SheetError("Edit this entry from its register")
    clean = await validate_row(db, biz, sheet, values, partial=True)
    if sheet.source == "people":
        p = await db.get(Person, row_id)
        if p is None or p.business_id != biz.id:
            raise NotFound("Row not found")
        if clean.get("name"):
            p.name = clean["name"]
        if "phone" in clean:
            p.phone = clean["phone"] or ""
        await db.commit()
        return {"id": p.id, "values": {"name": p.name, "phone": p.phone}}
    row = await db.get(SheetRow, row_id)
    if row is None or row.business_id != biz.id or row.sheet_id != sheet.id or row.deleted_at:
        raise NotFound("Row not found")
    merged = {**(row.values_json or {}), **clean}
    for c in sheet.columns_json:
        if c.get("required") and not merged.get(c["key"]):
            raise SheetError(f"'{title_in(c['title'], 'en')}' is required")
    row.values_json = merged
    row.updated_at = now_ist()
    await db.commit()
    return {"id": row.id, "values": merged}


async def delete_row(db: AsyncSession, biz: Business, sheet: Sheet, row_id: str) -> None:
    if sheet.source != "table":
        raise SheetError("Rows of this sheet are deleted from their register or people list")
    row = await db.get(SheetRow, row_id)
    if row is None or row.business_id != biz.id or row.sheet_id != sheet.id:
        raise NotFound("Row not found")
    row.deleted_at = now_ist()
    await db.commit()


def sheet_json(s: Sheet, lang: str, count: int | None = None) -> dict:
    return {"id": s.id, "key": s.key, "title": title_in(s.title, lang), "icon": s.icon, "module": s.module,
            "source": s.source, "register_id": s.register_id, "origin": s.origin,
            "columns": [{**c, "title": title_in(c["title"], lang)} for c in s.columns_json or []],
            "count": count}


# ── applying approved configuration ───────────────────────────────────────────────────────
async def apply_add_sheet(db: AsyncSession, biz: Business, spec: dict, origin: str = "ai") -> Sheet:
    existing = await sheets(db, biz)
    clean = validate_sheet_spec(spec, {s.key for s in existing})
    s = Sheet(business_id=biz.id, key=clean["key"], title=clean["title"], icon=clean["icon"], module=clean["module"],
              source="table", columns_json=clean["columns"], origin=origin,
              position=max([x.position for x in existing], default=-1) + 1)
    db.add(s)
    await db.commit()
    return s


async def apply_add_column(db: AsyncSession, biz: Business, sheet_key: str, column: dict) -> Sheet:
    existing = await sheets(db, biz)
    s = next((x for x in existing if x.key == sheet_key), None)
    if s is None:
        raise SheetError(f"No sheet '{sheet_key}'")
    if s.source != "table":
        raise SheetError("Columns can be added only to table sheets")
    clean = validate_column(column, {x.key for x in existing})
    if any(c["key"] == clean["key"] for c in s.columns_json):
        raise SheetError(f"Column '{clean['key']}' already exists")
    if len(s.columns_json) >= MAX_COLUMNS:
        raise SheetError("This sheet has the maximum number of columns")
    clean["required"] = False  # existing rows have no value for it
    s.columns_json = [*s.columns_json, clean]
    await db.commit()
    return s


async def apply_enable_module(db: AsyncSession, biz: Business, module: str) -> list[Sheet]:
    if module not in catalog.MODULES:
        raise SheetError(f"Unknown module '{module}'")
    return await configure(db, biz, [*active_modules(biz), module])


# ── removing and editing (owner-approved config changes) ──────────────────────────────────
EDITABLE_COLUMN_FIELDS = ("title", "type", "options", "required", "min", "max", "target")


async def _table_sheet(db: AsyncSession, biz: Business, sheet_key: str) -> tuple[Sheet, list[Sheet]]:
    existing = await sheets(db, biz)
    s = next((x for x in existing if x.key == sheet_key), None)
    if s is None:
        raise SheetError(f"No sheet '{sheet_key}'")
    if s.source != "table":
        raise SheetError("Only table sheets can be changed this way; registers change by voice")
    return s, existing


def _column(s: Sheet, key: str) -> dict:
    col = next((c for c in s.columns_json or [] if c["key"] == key), None)
    if col is None:
        raise SheetError(f"No column '{key}' in this sheet")
    return col


async def check_remove_column(db: AsyncSession, biz: Business, sheet_key: str, column_key: str) -> Sheet:
    s, _ = await _table_sheet(db, biz, sheet_key)
    _column(s, column_key)
    rest = [c for c in s.columns_json if c["key"] != column_key]
    if not rest:
        raise SheetError("A sheet needs at least one column")
    if not any(c["type"] in ("text", "date") for c in rest):
        raise SheetError("This is the column that names the rows; it can't be removed")
    return s


async def apply_remove_column(db: AsyncSession, biz: Business, sheet_key: str, column_key: str) -> Sheet:
    """Drops the column from the sheet. Row values stay stored (hidden), so adding the
    column back with the same key shows them again."""
    s = await check_remove_column(db, biz, sheet_key, column_key)
    s.columns_json = [c for c in s.columns_json if c["key"] != column_key]
    await db.commit()
    return s


async def check_update_column(db: AsyncSession, biz: Business, sheet_key: str, column_key: str,
                              changes: dict) -> tuple[Sheet, dict, dict[str, object]]:
    """Validate an edit and every live row against it. Returns the sheet, the new column and
    the converted value per row id (only rows whose value changes)."""
    s, existing = await _table_sheet(db, biz, sheet_key)
    old = _column(s, column_key)
    unknown = [k for k in changes if k not in EDITABLE_COLUMN_FIELDS]
    if unknown:
        raise SheetError(f"Can't change: {', '.join(unknown)}")
    if not changes:
        raise SheetError("Nothing to change")
    merged = {**{k: v for k, v in old.items() if k != "readonly"}, **changes, "key": column_key}
    if merged.get("type") != "enum":
        merged.pop("options", None)
    if merged.get("type") not in ("number", "money"):
        merged.pop("min", None)
        merged.pop("max", None)
    if merged.get("type") != "link":
        merged.pop("target", None)
    new = validate_column(merged, {x.key for x in existing if x.id != s.id})
    rest = [c if c["key"] != column_key else new for c in s.columns_json]
    if not any(c["type"] in ("text", "date") for c in rest):
        raise SheetError("The sheet needs at least one text or date column to name its rows")
    probe = Sheet(business_id=s.business_id, key=s.key, title=s.title, source="table", columns_json=[new])
    converted: dict[str, object] = {}
    bad = 0
    for r in await table_rows(db, s):
        v = (r.values_json or {}).get(column_key)
        if v is None or (isinstance(v, str) and not v.strip()):
            if new.get("required"):
                bad += 1
            continue
        try:
            clean = await validate_row(db, biz, probe, {column_key: v}, partial=True)
        except SheetError:
            bad += 1
            continue
        if clean.get(column_key) != v:
            converted[r.id] = clean.get(column_key)
    if bad:
        raise SheetError(f"{bad} row(s) don't fit the new column; fix them first")
    return s, new, converted


async def apply_update_column(db: AsyncSession, biz: Business, sheet_key: str, column_key: str, changes: dict) -> Sheet:
    s, new, converted = await check_update_column(db, biz, sheet_key, column_key, changes)
    s.columns_json = [c if c["key"] != column_key else new for c in s.columns_json]
    if converted:
        for r in await table_rows(db, s):
            if r.id in converted:
                r.values_json = {**(r.values_json or {}), column_key: converted[r.id]}
                r.updated_at = now_ist()
    await db.commit()
    return s


async def check_delete_sheet(db: AsyncSession, biz: Business, sheet_key: str) -> tuple[Sheet, int]:
    s, existing = await _table_sheet(db, biz, sheet_key)
    linked = [x for x in existing if x.id != s.id
              and any(c["type"] == "link" and c.get("target") == s.key for c in x.columns_json or [])]
    if linked:
        raise SheetError(f"'{title_in(linked[0].title, 'en')}' links to this sheet; change that first")
    return s, len(await table_rows(db, s))


async def apply_delete_sheet(db: AsyncSession, biz: Business, sheet_key: str) -> int:
    """Deletes the sheet and its rows. Returns how many live rows went with it."""
    s, rows = await check_delete_sheet(db, biz, sheet_key)
    await db.execute(delete(SheetRow).where(SheetRow.sheet_id == s.id, SheetRow.business_id == biz.id))
    await db.delete(s)
    await db.commit()
    return rows
