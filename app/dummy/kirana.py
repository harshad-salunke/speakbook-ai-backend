"""Kirana demo notebook: 30 days of counter sales, two suppliers, udhaar customers.

Built so each demo moment has something to show:
- Speaky, item NOT in the shop: "Parle-G", "Dettol soap", "Kurkure" are deliberately missing, so
  Speaky asks the owner ("do we have it?"). Good Day / Marie biscuits are stocked, so Parle-G's
  biscuit cousins are there for the owner to offer.
- Speaky, short stock: Maggi has 3 packets left; a customer asking for 5 makes Speaky ask the owner
  and offer Yippee noodles instead. Namak is out (0).
- Speaky, no price: ghee is in stock but has no selling price, so Speaky asks the owner the price.
- Speaky, normal: aata, chawal, tel, cheeni, dal… are priced and in stock: they go straight on the bill.
- Insights: namak out / cheeni and Maggi low (order), Kamla Bai's 32-day-old udhaar, Suresh More's
  promised date passed, Sunita Shinde stopped coming (lapsed), Gupta Wholesale bill unpaid, weekly
  profit (every item has a buy price), weekend sales higher, this week busier than last.
"""

from app.dummy.writer import Writer

DAYS = 30

# name, unit, buy, sell, aliases, category, (min, max) sold per day, stock left today, low-stock line
ITEMS = [
    ("aata", "kg", 38, 45, ["atta", "aashirvaad aata", "gehu aata", "आटा", "पीठ"], "grocery", (4, 8), 42, 15),
    ("chawal", "kg", 48, 60, ["rice", "basmati", "चावल", "तांदूळ"], "grocery", (2, 5), 38, 10),
    ("dal", "kg", 120, 140, ["toor dal", "daal", "तूर डाळ", "दाल"], "grocery", (1, 3), 18, 5),
    ("tel", "L", 145, 175, ["oil", "fortune tel", "fortune oil", "तेल"], "grocery", (2, 4), 26, 8),
    ("cheeni", "kg", 41, 48, ["sugar", "sakhar", "साखर", "चीनी"], "grocery", (3, 6), 4, 12),
    ("namak", "pkt", 18, 22, ["salt", "tata namak", "नमक", "मीठ"], "grocery", (1, 3), 0, 5),
    ("jeera", "kg", 220, 260, ["jira", "cumin", "जीरा", "जिरे"], "grocery", (0, 1), 6, 1),
    ("chai patti", "pkt", 90, 110, ["tea", "tata chai", "चाय पत्ती", "चहा पावडर"], "grocery", (1, 2), 20, 5),
    ("ghee", "kg", 520, None, ["desi ghee", "घी", "तूप"], "grocery", (0, 0), 8, 1),
    ("sabun", "pc", 26, 32, ["soap", "lux", "lux sabun", "साबुन", "साबण"], "home care", (1, 2), 30, 8),
    ("Surf Excel", "pkt", 95, 110, ["surf", "washing powder", "सर्फ"], "home care", (0, 1), 12, 3),
    ("Colgate", "pc", 45, 55, ["colgate paste", "toothpaste", "कोलगेट"], "personal care", (0, 2), 15, 4),
    ("Good Day biscuit", "pkt", 8, 10, ["good day", "गुड डे"], "snacks", (3, 6), 40, 10),
    ("Marie biscuit", "pkt", 22, 25, ["marie", "मारी"], "snacks", (1, 3), 25, 6),
    ("Maggi", "pkt", 12, 14, ["maggi noodles", "मैगी", "मॅगी"], "snacks", (2, 5), 3, 10),
    ("Yippee noodles", "pkt", 12, 14, ["yippee", "यिप्पी"], "snacks", (0, 2), 30, 6),
]
GROCERY_SUPPLIER = {"aata", "chawal", "dal", "tel", "cheeni", "namak", "jeera", "chai patti", "ghee"}
RESTOCK_DAY = 12
OPENING_DAY = 40  # opening stock bought before the 30-day window, so the month shows trading, not set-up


def _busy(w: Writer, d: int) -> float:
    """Weekends are busier; the last week busier than the one before (growth to show)."""
    weekend = (w.now.weekday() - d) % 7 in (5, 6)
    return (1.4 if weekend else 1.0) * (1.15 if d < 7 else 1.0)


async def fill(w: Writer) -> None:
    sharma = await w.person("Sharma Traders", "supplier", "9822000001")
    gupta = await w.person("Gupta Wholesale", "supplier", "9822000002")
    for name, unit, buy, sell, aliases, cat, _, _, low in ITEMS:
        await w.item("stock", name, unit, buy, sell, aliases, cat, low)

    # Sales first, so the opening purchase can be sized to land exactly on today's stock.
    sold: dict[str, dict[int, float]] = {}
    for name, unit, buy, sell, *_rest in ITEMS:
        lo, hi = _rest[2]
        sold[name] = {}
        for d in range(DAYS, -1, -1):
            q = round(w.rnd.randint(lo, hi) * _busy(w, d)) if hi else 0
            if q:
                sold[name][d] = q
    # Today's left-over is the target; namak sold out yesterday, nothing sold of it today.
    sold["namak"].pop(0, None)

    restock: dict[str, float] = {}
    opening: dict[str, float] = {}
    for name, unit, buy, sell, aliases, cat, rng, left, low in ITEMS:
        after = sum(q for d, q in sold[name].items() if d < RESTOCK_DAY)
        restock[name] = round(after * 0.6) if name in GROCERY_SUPPLIER and after else 0
        opening[name] = left + sum(sold[name].values()) - restock[name]

    by = {i[0]: i for i in ITEMS}
    grocery = [(n, opening[n], by[n][1], by[n][2]) for n in by if n in GROCERY_SUPPLIER]
    other = [(n, opening[n], by[n][1], by[n][2]) for n in by if n not in GROCERY_SUPPLIER]
    g1 = await w.purchase(sharma, "stock", OPENING_DAY, grocery, bill_no="ST-1182")
    if g1:  # opening grocery bill fully paid (two payments)
        await _pay(w, sharma, OPENING_DAY - 1, round(g1.total_computed * 0.6), g1.id)
        await _pay(w, sharma, 25, g1.total_computed - round(g1.total_computed * 0.6), g1.id)
    await w.purchase(gupta, "stock", OPENING_DAY - 2, other, paid=3000, bill_no="GW-4410")  # still owed
    re = [(n, restock[n], by[n][1], by[n][2]) for n in by if restock[n]]
    await w.purchase(sharma, "stock", RESTOCK_DAY, re, paid=round(sum(q * r for _, q, _, r in re) * 0.5),
                     bill_no="ST-1240")

    for d in range(DAYS, -1, -1):
        cash = 0.0
        for name, unit, buy, sell, *_ in ITEMS:
            q = sold[name].get(d)
            if q:
                w.add("stock", w.at(d, 19), {"item": name, "qty": -q, "unit": unit, "sale": True, "source": "sale"})
                cash += q * (sell or 0)
        if cash:
            w.add("sales", w.at(d, 21), {"note": "galla", "payment": "upi" if d % 3 == 0 else "cash"}, round(cash))
        if d % 5 == 1:
            w.add("expenses", w.at(d, 13), {"note": w.rnd.choice(["chai pani", "packing bags", "auto bhada"])},
                  w.rnd.choice([150, 220, 300]))
    w.add("expenses", w.at(26, 12), {"note": "dukan bhada"}, 8000)
    w.add("expenses", w.at(16, 12), {"note": "bijli bill"}, 2350)
    w.add("expenses", w.at(20, 17), {"note": "helper pagar"}, 3000)
    await _udhaar(w)


async def _pay(w: Writer, supplier, days_ago: int, amount: float, purchase_id: str) -> None:
    led = w.ledger_key()
    if led and amount > 0:
        w.add(led, w.at(days_ago, 16), {"flow": "out", "note": "paid", "purchase_id": purchase_id, "payment": "upi"},
              amount, amount, supplier)


async def _udhaar(w: Writer) -> None:
    ramesh = await w.person("Ramesh Patil", "customer", "9890011111")
    kamla = await w.person("Kamla Bai", "customer")
    suresh = await w.person("Suresh More", "customer", "9890022222")
    sunita = await w.person("Sunita Shinde", "customer", "9890033333")
    anil = await w.person("Anil Jadhav", "customer", "9890044444")
    priya = await w.person("Priya Kulkarni", "customer", "9890055555")

    def credit(p, d, amt, note="saman", **kw):
        w.add("udhaar", w.at(d, 12), {"flow": "credit", "note": note, **kw}, amt, amt, p)

    def paid(p, d, amt, how="cash"):
        w.add("udhaar", w.at(d, 18), {"flow": "in", "payment": how}, amt, -amt, p)

    # Ramesh: regular, buys on credit every week, pays some back: ₹1,450 due.
    for d, amt in ((27, 650), (20, 480), (13, 720), (6, 540), (2, 360)):
        credit(ramesh, d, amt)
    paid(ramesh, 18, 800, "upi")
    paid(ramesh, 9, 500)
    # Kamla Bai: ₹1,800 a month ago, nothing back: the oldest due.
    credit(kamla, 32, 1800, "mahine ka saman")
    # Suresh: promised to pay by a date that has passed.
    credit(suresh, 6, 650, due=w.day(2))
    # Sunita: came every week for a month, then stopped (lapsed customer).
    for d in (56, 49, 42, 35, 28):
        credit(sunita, d, 300)
        paid(sunita, d, 300, "upi")
    # Anil: credit and settled (shows a clean account).
    credit(anil, 15, 900)
    paid(anil, 8, 900, "upi")
    # Priya: small fresh due.
    credit(priya, 1, 240)
