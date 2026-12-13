"""Shared helpers for the dummy-data seeders: people, stock items, entries and purchase bills for
the signed-in owner's *current* business. Everything written here is marked so it can be removed
again (Entry.created_by == "dummy", Purchase.batch == "dummy", and the ids of people, items and
sites this created are kept in business.profile_json["dummy_data"])."""

import random
from datetime import datetime, timedelta

from app.models import Business, Entry, Item, Person, Purchase, PurchaseLine, Site
from app.services import ledger, store
from app.services.calc import IST, now_ist

MARK = "dummy"


class Writer:
    def __init__(self, c, biz: Business, seed: int = 42):
        self.c, self.biz = c, biz
        self.rnd = random.Random(seed)  # deterministic: the demo looks the same every time
        self.now = now_ist()
        self.people: dict[str, Person] = {}
        self.items: dict[str, Item] = {}
        self.new_people: list[str] = []
        self.new_items: list[str] = []
        self.new_sites: list[str] = []
        self._had_people = {p.id for p in c.people}

    # ── time ──────────────────────────────────────────────────────────────────────────────
    def at(self, days_ago: int, hour: int = 11, minute: int | None = None) -> datetime:
        """A moment `days_ago` days back at `hour` IST; never in the future (today's evening
        entries made in the morning land a few minutes ago instead)."""
        m = self.rnd.randint(0, 59) if minute is None else minute
        d = (self.now - timedelta(days=days_ago)).replace(hour=hour, minute=m, second=0, microsecond=0)
        latest = self.now - timedelta(minutes=5)
        return min(d, latest).astimezone(IST)

    def day(self, days_ago: int) -> str:
        return (self.now - timedelta(days=days_ago)).date().isoformat()

    # ── people, items, sites ──────────────────────────────────────────────────────────────
    async def person(self, name: str, role: str = "customer", phone: str = "") -> Person:
        if name in self.people:
            return self.people[name]
        p = await store.get_or_create_person(self.c.db, self.biz, name, self.c.people)
        if p.id not in self._had_people:  # never overwrite the owner's own contacts
            p.role = role
            p.phone = phone or p.phone
            self.new_people.append(p.id)
            self._had_people.add(p.id)
        self.people[name] = p
        return p

    async def item(self, reg_key: str, name: str, unit: str, buy: float | None, sell: float | None,
                   aliases: list[str] = (), category: str = "", min_qty: float | None = None) -> Item | None:
        reg = self.c.reg(reg_key)
        if reg is None:
            return None
        before = {i.id for i in await ledger.all_items(self.c)}
        it = await ledger.resolve_item(self.c, name, unit, reg.id)
        if it.id not in before:
            self.new_items.append(it.id)
        it.unit = unit
        it.aliases = list(dict.fromkeys([*(it.aliases or []), *aliases]))
        it.category = category or it.category
        it.sell_price = float(sell) if sell else None
        it.last_buy_price = float(buy) if buy else it.last_buy_price
        it.min_qty = min_qty
        it.register_id = it.register_id or reg.id
        self.items[name] = it
        await self.c.db.flush()
        return it

    async def site(self, name: str, client: Person | None = None) -> Site:
        before = {s.id for s in await ledger.all_sites(self.c)}
        s = await ledger.get_or_create_site(self.c, name)
        if s.id not in before:
            self.new_sites.append(s.id)
            if client is not None:
                s.client_person_id = client.id
        return s

    # ── entries ───────────────────────────────────────────────────────────────────────────
    def add(self, reg_key: str, at: datetime, values: dict, amount: float = 0, delta: float = 0,
            person: Person | None = None) -> Entry | None:
        reg = self.c.reg(reg_key)
        if reg is None:  # the owner removed this register: skip, never fail the whole fill
            return None
        e = Entry(business_id=self.biz.id, register_id=reg.id, person_id=person.id if person else None,
                  values_json={**values, "batch": store.new_batch(), MARK: True}, amount=round(amount, 2),
                  delta=round(delta, 2), occurred_at=at, source="app", created_by=MARK)
        self.c.db.add(e)
        return e

    def ledger_key(self) -> str | None:
        reg = next(iter(self.c.kinds("ledger")), None)
        return reg.key if reg else None

    async def purchase(self, supplier: Person, reg_key: str, days_ago: int, lines: list[tuple], paid: float = 0,
                       site: Site | None = None, bill_no: str = "") -> Purchase | None:
        """A supplier bill: lines are (item name, qty, unit, buy rate). Adds the stock-in entries,
        the supplier's payable on the ledger and, when `paid`, the part already paid."""
        if self.c.reg(reg_key) is None:
            return None
        at = self.at(days_ago, 10)
        total = round(sum(q * r for _, q, _, r in lines), 2)
        p = Purchase(business_id=self.biz.id, supplier_person_id=supplier.id, site_id=site.id if site else None,
                     bill_no=bill_no or f"DM-{days_ago:02d}", bill_date=at.date().isoformat(),
                     total_computed=total, total_on_bill=total, paid_amount=paid, created_at=at, batch=MARK)
        self.c.db.add(p)
        await self.c.db.flush()
        for name, q, unit, rate in lines:
            it = self.items.get(name)
            self.c.db.add(PurchaseLine(purchase_id=p.id, business_id=self.biz.id, item_id=it.id if it else None,
                                       raw_text=f"{name} {q:g} {unit}", qty=q, unit=unit, rate=rate,
                                       amount=round(q * rate, 2)))
            v = {"item": name, "qty": q, "unit": unit, "buy_rate": rate, "purchase_id": p.id, "source": "purchase"}
            if site:
                v.update({"site_id": site.id, "site": site.name})
            self.add(reg_key, at, v, amount=q * rate)
        led = self.ledger_key()
        if led:
            self.add(led, at, {"flow": "purchase", "note": f"bill {p.bill_no}", "purchase_id": p.id}, total, -total,
                     supplier)
            if paid:
                self.add(led, at + timedelta(minutes=5), {"flow": "out", "note": "paid", "purchase_id": p.id,
                                                          "payment": "upi"}, paid, paid, supplier)
        return p

    def created(self) -> dict:
        return {"people": self.new_people, "items": self.new_items, "sites": self.new_sites}
