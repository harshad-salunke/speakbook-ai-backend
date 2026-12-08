"""Demo businesses (Phase 7): one per finale persona with ~30 days of realistic data, so Home
insights, Paisa, stock and bills have something to show. Dev / demo only (POST /v1/demo/seed and
scripts/seed_demo.py). Deterministic (fixed random seed) so a demo looks the same every time.
"""

import random
from datetime import datetime, timedelta, timezone

from app.core.clock import now_ist
from app.models import Business, Entry, Person, Purchase, PurchaseLine, Site
from app.services import calc, ledger, onboarding, store, turnctx
from app.services.calc import IST

NAMES = {
    "kirana": ("Sai Kirana Stores", "Ramesh Kulkarni"),
    "tailor": ("Meena Boutique", "Sunita Jadhav"),
    "contractor": ("Patil Constructions", "Vijay Patil"),
    "dairy": ("Shree Dudh Sankalan Kendra", "Ganpat More"),
}


def _day(days_ago: int, hour: int = 11) -> datetime:
    d = now_ist().replace(hour=hour, minute=random.randint(0, 59), second=0, microsecond=0)
    return (d - timedelta(days=days_ago)).astimezone(IST)


class _W:
    def __init__(self, c, biz):
        self.c, self.biz, self.people = c, biz, {}

    async def person(self, name: str, role: str = "", phone: str = "") -> Person:
        if name not in self.people:
            p = await store.get_or_create_person(self.c.db, self.biz, name, self.c.people)
            p.role = role or p.role
            p.phone = phone or p.phone
            self.people[name] = p
        return self.people[name]

    def add(self, reg_key: str, at: datetime, values: dict, amount: float = 0, delta: float = 0, person=None):
        reg = self.c.reg(reg_key)
        if reg is None:
            return None
        e = Entry(business_id=self.biz.id, register_id=reg.id, person_id=person.id if person else None,
                  values_json={**values, "batch": store.new_batch(), "demo": True}, amount=round(amount, 2),
                  delta=round(delta, 2), occurred_at=at, source="app", created_by="demo")
        self.c.db.add(e)
        return e


async def seed(db, owner_id: str, persona: str, days: int = 30) -> Business:
    random.seed(42 + list(NAMES).index(persona))
    name, owner = NAMES[persona]
    biz = await onboarding.create_business(db, owner_id, {
        "business_type": persona, "business_name": name, "owner_name": owner, "languages": ["hi", "mr", "en"],
        "city": "Pune", "state": "Maharashtra", "phone": "9876543210", "upi_id": "demo@upi"})
    c = await turnctx.load(db, biz, owner_id, None, turnctx.scratch_session(), source="app")
    w = _W(c, biz)
    await {"kirana": _kirana, "tailor": _tailor, "contractor": _contractor, "dairy": _dairy}[persona](w, days)
    await db.commit()
    c = await turnctx.load(db, biz, owner_id, None, turnctx.scratch_session(), source="app")
    await ledger.sync(c)
    await db.commit()
    return biz


async def _purchase(w: _W, supplier: Person, reg_key: str, days_ago: int, lines: list[tuple], paid: float = 0,
                    site: Site | None = None, bill_no: str = ""):
    at = _day(days_ago, 10)
    total = round(sum(q * r for _, q, _, r in lines), 2)
    p = Purchase(business_id=w.biz.id, supplier_person_id=supplier.id, site_id=site.id if site else None,
                 bill_no=bill_no or f"D-{days_ago:02d}", bill_date=at.astimezone(IST).date().isoformat(),
                 total_computed=total, total_on_bill=total, paid_amount=paid, created_at=at)
    w.c.db.add(p)
    await w.c.db.flush()
    for item, q, unit, rate in lines:
        w.c.db.add(PurchaseLine(purchase_id=p.id, business_id=w.biz.id, raw_text=f"{item} {q} {unit}", qty=q, unit=unit,
                                rate=rate, amount=round(q * rate, 2)))
        v = {"item": item, "qty": q, "unit": unit, "buy_rate": rate, "purchase_id": p.id, "source": "purchase"}
        if site:
            v.update({"site_id": site.id, "site": site.name})
        w.add(reg_key, at, v, amount=q * rate)
    led = w.c.reg("udhaar") or next(iter(w.c.kinds("ledger")), None)
    if led:
        w.add(led.key, at, {"flow": "purchase", "note": f"purchase {p.bill_no}", "purchase_id": p.id}, total, -total, supplier)
        if paid:
            w.add(led.key, at + timedelta(minutes=5), {"flow": "out", "note": "paid", "purchase_id": p.id}, paid, paid, supplier)


async def _kirana(w: _W, days: int):
    sharma = await w.person("Sharma Traders", "supplier", "9822000001")
    gupta = await w.person("Gupta Wholesale", "supplier", "9822000002")
    prices = {"aata": (38, 45, "kg"), "tel": (145, 175, "L"), "cheeni": (41, 48, "kg"), "chawal": (48, 60, "kg"),
              "dal": (120, 140, "kg"), "biscuit": (4.5, 5, "pkt"), "sabun": (26, 32, "pc"), "chai patti": (90, 110, "pkt")}
    reg = w.c.reg("stock")
    w.c.reg_models[reg.id].settings_json = {**(w.c.reg_models[reg.id].settings_json or {}),
                                            "prices": {k: v[1] for k, v in prices.items()}}
    await _purchase(w, sharma, "stock", days, [("aata", 100, "kg", 38), ("tel", 40, "L", 145), ("cheeni", 60, "kg", 41),
                                               ("chawal", 80, "kg", 48), ("dal", 30, "kg", 120)], paid=8000)
    await _purchase(w, gupta, "stock", days - 2, [("biscuit", 200, "pkt", 4.5), ("sabun", 60, "pc", 26),
                                                  ("chai patti", 40, "pkt", 90)], paid=0)
    await _purchase(w, sharma, "stock", 10, [("aata", 50, "kg", 38), ("tel", 20, "L", 147), ("cheeni", 30, "kg", 42)])
    customers = [await w.person(n, "customer", ph) for n, ph in (("Ramesh Patil", "9890011111"), ("Kamla Bai", ""),
                                                                 ("Suresh More", "9890022222"), ("Sunita Shinde", "9890033333"))]
    for d in range(days, -1, -1):
        cash = 0.0
        for item, (buy, sell, unit) in prices.items():
            q = {"aata": random.randint(3, 6), "tel": random.randint(1, 3), "cheeni": random.randint(2, 4),
                 "biscuit": random.randint(5, 12)}.get(item, random.randint(0, 2))
            if q:
                w.add("stock", _day(d, 18), {"item": item, "qty": -q, "unit": unit, "sale": True, "source": "sale"})
                cash += q * sell
        w.add("sales", _day(d, 20), {"note": "galla", "payment": "upi" if d % 3 == 0 else "cash"}, round(cash, 0))
        if d % 4 == 0:
            w.add("expenses", _day(d, 13), {"note": random.choice(["bijli", "chai pani", "bhada", "packing"])},
                  random.choice([120, 250, 400, 600]))
        if d % 7 == 2:
            amt = random.choice([250, 400, 600])
            w.add("udhaar", _day(d, 12), {"flow": "credit", "note": "saman"}, amt, amt, customers[0])
        if d % 9 == 4:
            w.add("udhaar", _day(d, 17), {"flow": "in", "payment": "upi"}, 300, -300, customers[0])
        if d >= 25 and d % 7 == 0:  # Sunita came every week, then stopped
            w.add("udhaar", _day(d, 11), {"flow": "credit", "note": "saman"}, 300, 300, customers[3])
            w.add("udhaar", _day(d - 1, 11), {"flow": "in"}, 300, -300, customers[3])
    w.add("udhaar", _day(32), {"flow": "credit", "note": "saman"}, 1800, 1800, customers[1])
    w.add("udhaar", _day(6), {"flow": "credit", "note": "saman"}, 650, 650, customers[2])


async def _tailor(w: _W, days: int):
    shree = await w.person("Shree Fabrics", "supplier", "9822100001")
    await _purchase(w, shree, "materials", days, [("kapda", 60, "m", 120), ("lining", 40, "m", 45), ("button", 300, "pc", 2),
                                                  ("dhaga", 30, "roll", 15)], paid=5000)
    orders = [("Meena Deshmukh", "blouse", 2, 500, 0), ("Kavita Pawar", "kurti", 1, 450, 1), ("Asha Gaikwad", "suit", 1, 800, 3),
              ("Rekha Joshi", "lehenga", 1, 2500, -2), ("Pooja Kale", "blouse", 1, 500, 5), ("Neha Sawant", "dress", 2, 700, 0)]
    today = calc.now_ist().date()
    for i, (n, item, q, rate, due_in) in enumerate(orders):
        p = await w.person(n, "customer", f"98901{i:05d}")
        made = _day(12 - i)
        w.add("measurements", made, {"chest": random.choice([32, 34, 36]), "waist": random.choice([26, 28, 30]),
                                     "sleeve": 14.5, "length": 15})
        w.c.db.add(Entry(business_id=w.biz.id, register_id=w.c.reg("measurements").id, person_id=p.id,
                         values_json={"chest": 34, "waist": 28, "batch": store.new_batch()}, occurred_at=made,
                         source="app", created_by="demo"))
        w.add("orders", made, {"item": item, "qty": q, "price": rate, "status": "pending",
                               "due": (today + timedelta(days=due_in)).isoformat()}, q * rate, q * rate, p)
        w.add("payments", made, {"flow": "in", "note": "advance"}, 300, -300, p)
        w.add("materials", made + timedelta(hours=2), {"item": "kapda", "qty": -1.5 * q, "unit": "m", "source": "usage",
                                                      "note": f"order {n}"})
    for d in range(days, 14, -3):  # delivered, paid orders of the month
        p = await w.person(random.choice(["Lata Shinde", "Vaishali Mane", "Shobha Patil"]), "customer")
        amt = random.choice([450, 500, 800])
        w.add("orders", _day(d), {"item": "blouse", "qty": 1, "price": amt, "status": "delivered"}, amt, amt, p)
        w.add("payments", _day(d - 2), {"flow": "in"}, amt, -amt, p)


async def _contractor(w: _W, days: int):
    reg = w.c.reg("labour")
    w.c.reg_models[reg.id].settings_json = {**(w.c.reg_models[reg.id].settings_json or {}), "wage": 600, "wage_type": "day"}
    kothrud = Site(business_id=w.biz.id, name="Kothrud")
    baner = Site(business_id=w.biz.id, name="Baner")
    w.c.db.add_all([kothrud, baner])
    await w.c.db.flush()
    patil = await w.person("Patil Saheb", "client", "9822200001")
    joshi = await w.person("Joshi Builders", "client", "9822200002")
    kothrud.client_person_id, baner.client_person_id = patil.id, joshi.id
    balaji = await w.person("Balaji Building Material", "supplier", "9822200003")
    await _purchase(w, balaji, "material", days, [("cement", 120, "bag", 380), ("reti", 6, "brass", 6500),
                                                  ("sariya", 1500, "kg", 62)], paid=50000, site=kothrud, bill_no="BBM-301")
    await _purchase(w, balaji, "material", days - 5, [("cement", 60, "bag", 385), ("eent", 8000, "pc", 8)], site=baner,
                    bill_no="BBM-322")
    for d in range(days, -1, -1):
        for site in (kothrud, baner):
            if (now_ist() - timedelta(days=d)).weekday() == 6:
                continue  # Sunday off
            n = random.randint(8, 14) if site is kothrud else random.randint(5, 9)
            w.add("labour", _day(d, 9), {"count": n, "status": "present", "site_id": site.id, "site": site.name})
            w.add("material", _day(d, 15), {"item": "cement", "qty": -random.randint(2, 5), "unit": "bag", "source": "usage",
                                            "site_id": site.id, "site": site.name})
        if d % 5 == 0:
            w.add("expenses", _day(d, 12), {"note": random.choice(["diesel", "chai pani", "transport"]), "site_id": kothrud.id},
                  random.choice([800, 1500, 600]))
    w.add("client_payments", _day(20), {"flow": "credit", "note": "running bill 1"}, 250000, 250000, patil)
    w.add("client_payments", _day(3), {"flow": "in", "payment": "upi"}, 150000, -150000, patil)
    w.add("client_payments", _day(8), {"flow": "credit", "note": "running bill 1"}, 120000, 120000, joshi)
    workers = [await w.person(n, "worker") for n in ("Raju", "Santosh", "Mahesh")]
    for i, wk in enumerate(workers):
        for d in range(6):
            w.add("labour", _day(d, 9), {"status": "half" if (d + i) % 5 == 0 else "present", "site_id": kothrud.id,
                                         "site": kothrud.name}, person=wk)
        w.add("client_payments", _day(2), {"flow": "out", "note": "advance"}, 500, 500, wk)


async def _dairy(w: _W, days: int):
    coll = w.c.reg("milk")
    chart = [{"fat": 3.0, "rate": 33}, {"fat": 3.5, "rate": 36}, {"fat": 4.0, "rate": 40}, {"fat": 4.5, "rate": 44},
             {"fat": 5.0, "rate": 48}, {"fat": 6.0, "rate": 55}]
    w.c.reg_models[coll.id].settings_json = {**(w.c.reg_models[coll.id].settings_json or {}), "rate_chart": chart,
                                             "sell_rate": 56}
    farmers = [await w.person(n, "farmer", ph) for n, ph in (("Shankar Jadhav", "9890044444"), ("Ganesh Kale", ""),
                                                             ("Sita Pawar", "9890055555"), ("Dattu More", ""))]
    for d in range(days, -1, -1):
        for f_i, f in enumerate(farmers):
            for shift, hour in (("morning", 6), ("evening", 18)):
                litres = round(random.uniform(3, 9) + f_i, 1)
                fat = round(random.uniform(3.6, 5.2), 1)
                rate = calc.milk_rate(chart, fat)
                w.add("milk", _day(d, hour), {"shift": shift, "litres": litres, "fat": fat, "rate": rate, "rate_from": "chart"},
                      litres * rate, -litres * rate, f)
        w.add("milk_sales", _day(d, 20), {"note": "dudh sangh", "payment": "upi"}, round(random.uniform(9000, 12000), 0))
        if d % 7 == 0 and d:
            for f in farmers:
                w.add("farmer_payments", _day(d, 19), {"flow": "out", "note": "weekly payment"}, 1500, 1500, f)
    agro = await w.person("Godrej Agrovet Dealer", "supplier", "9822300001")
    await _purchase(w, agro, "feed", days, [("pashu aahar", 40, "bag", 1340), ("khal", 300, "kg", 32),
                                            ("mineral mixture", 25, "kg", 90)], paid=20000)
    feed = w.c.reg("feed")
    w.c.reg_models[feed.id].settings_json = {**(w.c.reg_models[feed.id].settings_json or {}),
                                             "prices": {"pashu aahar": 1450, "khal": 36, "mineral mixture": 110}}
    for d in range(days - 1, 0, -3):
        f = random.choice(farmers)
        w.add("feed", _day(d, 8), {"item": "pashu aahar", "qty": -random.randint(1, 2), "unit": "bag", "sale": True, "source": "sale"})
        w.add("farmer_payments", _day(d, 8), {"flow": "credit", "note": "pashu aahar"}, 1450, 1450, f)
