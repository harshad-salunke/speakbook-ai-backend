"""Demo ("dummy") data for the signed-in owner's CURRENT business, for live demonstrations.

Unlike services/demo.py (which creates a brand-new demo business, dev only), this fills the
business the owner already made (Kirana, Tailor or Contractor) with about 30 days of realistic
data, and can take it out again. Reached from a quiet entry at the bottom of Settings
(app/lib/dummy/). Routes: app/dummy/routes.py.

What is written is marked: Entry.created_by == "dummy", Purchase.batch == "dummy", and the ids of the
people / items / sites it created are kept in business.profile_json["dummy_data"], so `clear`
removes only demo rows and never the owner's own.
"""

from sqlalchemy import delete, select

from app.core.clock import now_ist
from app.dummy import contractor, kirana, tailor
from app.dummy.writer import MARK, Writer
from app.models import Business, Entry, Insight, Item, Person, Purchase, PurchaseLine, Site, StockMovement
from app.services import ledger, turnctx
from app.services.sheets import SheetError

SEEDERS = {"kirana": kirana.fill, "tailor": tailor.fill, "contractor": contractor.fill}
KEY = "dummy_data"


def status(biz: Business) -> dict:
    info = (biz.profile_json or {}).get(KEY) or {}
    return {"supported": biz.persona in SEEDERS, "persona": biz.persona, "filled": bool(info),
            "added_at": info.get("added_at")}


async def fill(db, biz: Business, user_id: str) -> dict:
    if biz.persona not in SEEDERS:
        raise SheetError("Sample data is available for Kirana, Tailor and Contractor businesses.")
    if (biz.profile_json or {}).get(KEY):
        raise SheetError("Sample data is already added. Remove it first to add it again.")
    c = await turnctx.load(db, biz, user_id, None, turnctx.scratch_session(), source="app")
    w = Writer(c, biz)
    await SEEDERS[biz.persona](w)
    biz.profile_json = {**(biz.profile_json or {}),
                        KEY: {"persona": biz.persona, "added_at": now_ist().isoformat(), **w.created()}}
    await db.execute(delete(Insight).where(Insight.business_id == biz.id))  # rebuilt from the new data
    await db.commit()
    c = await turnctx.load(db, biz, user_id, None, turnctx.scratch_session(), source="app")
    await ledger.sync(c)
    await db.commit()
    return status(biz)


async def clear(db, biz: Business) -> dict:
    """Remove the demo rows. People / items / sites the demo created are removed only when nothing
    of the owner's own still points at them (e.g. a real sale of a demo item keeps the item)."""
    info = (biz.profile_json or {}).get(KEY) or {}
    entry_ids = list((await db.execute(select(Entry.id).where(
        Entry.business_id == biz.id, Entry.created_by == MARK))).scalars())
    for i in range(0, len(entry_ids), 500):
        chunk = entry_ids[i:i + 500]
        await db.execute(delete(StockMovement).where(StockMovement.business_id == biz.id,
                                                     StockMovement.entry_id.in_(chunk)))
        await db.execute(delete(Entry).where(Entry.business_id == biz.id, Entry.id.in_(chunk)))
    pur_ids = list((await db.execute(select(Purchase.id).where(
        Purchase.business_id == biz.id, Purchase.batch == MARK))).scalars())
    if pur_ids:
        await db.execute(delete(PurchaseLine).where(PurchaseLine.business_id == biz.id,
                                                    PurchaseLine.purchase_id.in_(pur_ids)))
        await db.execute(delete(Purchase).where(Purchase.business_id == biz.id, Purchase.id.in_(pur_ids)))
    await db.flush()

    for item_id in info.get("items") or []:
        used = (await db.execute(select(StockMovement.id).where(
            StockMovement.business_id == biz.id, StockMovement.item_id == item_id).limit(1))).first()
        if not used:
            await db.execute(delete(Item).where(Item.business_id == biz.id, Item.id == item_id))
    for pid in info.get("people") or []:
        used = (await db.execute(select(Entry.id).where(
            Entry.business_id == biz.id, Entry.person_id == pid).limit(1))).first()
        if not used:
            await db.execute(delete(Person).where(Person.business_id == biz.id, Person.id == pid))
    for sid in info.get("sites") or []:
        used = (await db.execute(select(StockMovement.id).where(
            StockMovement.business_id == biz.id, StockMovement.site_id == sid).limit(1))).first()
        if not used:
            await db.execute(delete(Site).where(Site.business_id == biz.id, Site.id == sid))
    await db.execute(delete(Insight).where(Insight.business_id == biz.id))
    prof = dict(biz.profile_json or {})
    prof.pop(KEY, None)
    biz.profile_json = prof
    await db.commit()
    return {**status(biz), "removed_entries": len(entry_ids)}
