"""Tailor demo notebook: customers with measurements, orders across every state, advances and
dues, a fabric supplier, and the material stock that orders use up.

Demo moments:
- Insights: deliveries due today (Meena's 2 blouses, Neha's dress), late orders (Rekha's lehenga,
  Swati's salwar), money to collect, zip and lining running low, Shree Fabrics bill unpaid.
- Orders tab: pending / ready / delivered orders with due dates and advances.
- Speaky (tailor intake): the rate card (blouse, kurti, suit, lehenga…) answers prices; a returning
  customer's measurements are already on file. "Sherwani" is not on the rate card, so Speaky asks
  the owner.
"""

from datetime import timedelta

from app.dummy.writer import Writer

DAYS = 30

MATERIALS = [  # name, unit, buy, aliases, category, bought, left today, low line
    ("kapda", "m", 120, ["fabric", "cloth", "कपड़ा", "कापड"], "fabric", 140, 34, 10),
    ("lining", "m", 45, ["astar", "अस्तर"], "fabric", 50, 6, 10),
    ("button", "pc", 2, ["buttons", "batan", "बटन"], "trims", 400, 210, 50),
    ("dhaga", "roll", 15, ["thread", "धागा", "दोरा"], "trims", 40, 22, 5),
    ("zip", "pc", 6, ["zipper", "chain", "ज़िप", "चेन"], "trims", 60, 4, 10),
    ("lace", "m", 18, ["border", "लेस"], "trims", 60, 31, 8),
]

# name, phone, garment, qty, rate, due in days (negative = late), status, made days ago, measurements
ORDERS = [
    ("Meena Deshmukh", "9890100001", "blouse", 2, 500, 0, "pending", 9,
     {"chest": 34, "waist": 28, "shoulder": 14, "sleeve": 10, "length": 15}),
    ("Neha Sawant", "9890100002", "dress", 1, 700, 0, "ready", 8,
     {"chest": 32, "waist": 27, "hip": 36, "length": 42}),
    ("Kavita Pawar", "9890100003", "kurti", 1, 450, 1, "pending", 6,
     {"chest": 36, "waist": 30, "hip": 38, "sleeve": 16, "length": 40}),
    ("Asha Gaikwad", "9890100004", "suit", 1, 800, 3, "pending", 5,
     {"chest": 38, "waist": 32, "hip": 40, "length": 44}),
    ("Pooja Kale", "9890100005", "blouse", 1, 500, 5, "pending", 3,
     {"chest": 33, "waist": 27, "shoulder": 13.5, "sleeve": 9, "length": 14.5}),
    ("Rekha Joshi", "9890100006", "lehenga", 1, 2500, -2, "pending", 14,
     {"waist": 29, "hip": 39, "length": 41}),
    ("Swati Mane", "9890100007", "salwar", 2, 350, -1, "pending", 10,
     {"waist": 30, "hip": 40, "length": 39}),
    ("Anjali Shinde", "9890100008", "kurta", 1, 500, 2, "pending", 4,
     {"chest": 40, "shoulder": 17, "sleeve": 24, "length": 42, "neck": 15}),
]
USE = {"blouse": (1.0, "lining"), "dress": (2.5, "lining"), "kurti": (2.25, None), "suit": (3.5, "lining"),
       "lehenga": (6.0, "lining"), "salwar": (2.5, None), "kurta": (2.75, None)}


async def fill(w: Writer) -> None:
    shree = await w.person("Shree Fabrics", "supplier", "9822100001")
    for name, unit, buy, aliases, cat, _, _, low in MATERIALS:
        await w.item("materials", name, unit, buy, None, aliases, cat, low)
    await w.purchase(shree, "materials", DAYS, [(n, b, u, r) for n, u, r, _, _, b, _, _ in MATERIALS],
                     paid=8000, bill_no="SF-2291")

    today = w.now.date()
    used = {m[0]: 0.0 for m in MATERIALS}
    for name, phone, garment, q, rate, due_in, status, made, sizes in ORDERS:
        p = await w.person(name, "customer", phone)
        at = w.at(made, 12)
        w.add("measurements", at, {**sizes, "garment": garment}, person=p)
        w.add("orders", at + timedelta(minutes=10), {"item": garment, "qty": q, "price": rate, "status": status,
                                                     "due": (today + timedelta(days=due_in)).isoformat()},
              q * rate, q * rate, p)
        adv = 500 if rate * q >= 1000 else 200
        w.add("payments", at + timedelta(minutes=12), {"flow": "in", "note": "advance", "payment": "cash"},
              adv, -adv, p)
        metres, extra = USE[garment]
        _use(w, used, "kapda", metres * q, made, name)
        if extra:
            _use(w, used, extra, round(metres * 0.6 * q, 1), made, name)
        _use(w, used, "dhaga", 1, made, name)
        _use(w, used, "button" if garment in ("blouse", "kurta", "kurti") else "zip", 6 if garment == "blouse" else 1,
             made, name)

    # Delivered and paid orders of the month (income, regulars).
    regulars = [("Lata Shinde", "9890100011"), ("Vaishali Mane", "9890100012"), ("Shobha Patil", "9890100013"),
                ("Meena Deshmukh", "9890100001")]
    for d in range(DAYS - 1, 0, -1):
        if w.rnd.random() < 0.3:
            continue
        n, ph = w.rnd.choice(regulars)
        p = await w.person(n, "customer", ph)
        garment, rate = w.rnd.choice([("blouse", 500), ("kurti", 450), ("suit", 800), ("dress", 700)])
        w.add("orders", w.at(d + 6, 11), {"item": garment, "qty": 1, "price": rate, "status": "delivered",
                                          "due": (today - timedelta(days=d)).isoformat()}, rate, rate, p)
        w.add("payments", w.at(d, 17), {"flow": "in", "note": "delivery", "payment": w.rnd.choice(["cash", "upi"])},
              rate, -rate, p)
        _use(w, used, "kapda", USE[garment][0], d + 6, n)
    # One delivered order not fully paid yet.
    lata = await w.person("Lata Shinde", "customer", "9890100011")
    w.add("orders", w.at(18, 11), {"item": "suit", "qty": 1, "price": 800, "status": "delivered",
                                   "due": (today - timedelta(days=12)).isoformat()}, 800, 800, lata)
    w.add("payments", w.at(12, 17), {"flow": "in", "note": "part payment", "payment": "upi"}, 300, -300, lata)

    # Top the leftovers to the planned "left today" with a few alteration / sample usages.
    for name, unit, buy, aliases, cat, bought, left, low in MATERIALS:
        rest = round(bought - used[name] - left, 2)
        if rest > 0:
            w.add("materials", w.at(2, 15), {"item": name, "qty": -rest, "unit": unit, "source": "usage",
                                             "note": "alteration / samples"})


def _use(w: Writer, used: dict, item: str, qty: float, days_ago: int, who: str) -> None:
    unit = next(m[1] for m in MATERIALS if m[0] == item)
    w.add("materials", w.at(days_ago, 15), {"item": item, "qty": -qty, "unit": unit, "source": "usage",
                                            "note": f"order {who}"})
    used[item] = used.get(item, 0) + qty
