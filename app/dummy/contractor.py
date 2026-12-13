"""Contractor / construction demo notebook: two running sites, daily labour, material bought and
used per site, client running bills and payments, a building-material supplier.

Demo moments:
- Insights: this week's wages due (Saturday), cement running low at the Baner site, ₹ to collect
  from clients (Joshi Builders' running bill), Balaji Building Material bill unpaid.
- Sites: material in / used per site, labour per site.
- Labour: headcount every working day plus named mistri / helpers this week (half days too).
"""

from app.dummy.writer import Writer

DAYS = 30
WAGE = 700

MATERIALS = [  # name, unit, buy, aliases, category, low line
    ("cement", "bag", 380, ["sement", "ultratech", "सीमेंट", "सिमेंट"], "material", 20),
    ("reti", "brass", 6500, ["sand", "ret", "रेत", "वाळू"], "material", 1),
    ("sariya", "kg", 62, ["saria", "steel", "tmt", "सरिया"], "material", 200),
    ("eent", "pc", 8, ["int", "bricks", "brick", "ईंट", "वीट"], "material", 1000),
    ("gitti", "brass", 4200, ["khadi", "aggregate", "गिट्टी", "खडी"], "material", 1),
]


async def fill(w: Writer) -> None:
    labour = w.c.reg("labour")
    if labour is not None:
        m = w.c.reg_models[labour.id]
        if not (m.settings_json or {}).get("wage"):
            m.settings_json = {**(m.settings_json or {}), "wage": WAGE, "wage_type": "day"}
    patil = await w.person("Patil Saheb", "client", "9822200001")
    joshi = await w.person("Joshi Builders", "client", "9822200002")
    balaji = await w.person("Balaji Building Material", "supplier", "9822200003")
    kothrud = await w.site("Kothrud Bungalow", patil)
    baner = await w.site("Baner Apartment", joshi)
    for name, unit, buy, aliases, cat, low in MATERIALS:
        await w.item("material", name, unit, buy, None, aliases, cat, low)

    await w.purchase(balaji, "material", DAYS, [("cement", 150, "bag", 380), ("reti", 6, "brass", 6500),
                                                ("sariya", 1800, "kg", 62), ("gitti", 4, "brass", 4200)],
                     paid=150000, site=kothrud, bill_no="BBM-301")
    await w.purchase(balaji, "material", DAYS - 4, [("cement", 70, "bag", 385), ("eent", 9000, "pc", 8),
                                                    ("reti", 3, "brass", 6600)], paid=40000, site=baner,
                     bill_no="BBM-322")
    await w.purchase(balaji, "material", 9, [("cement", 40, "bag", 390), ("sariya", 600, "kg", 64)], site=kothrud,
                     bill_no="BBM-358")

    cement_left = {kothrud.id: 0, baner.id: 0}
    for d in range(DAYS, -1, -1):
        if (w.now.weekday() - d) % 7 == 6:
            continue  # Sunday off
        for site, crew in ((kothrud, (9, 14)), (baner, (5, 9))):
            w.add("labour", w.at(d, 9), {"count": w.rnd.randint(*crew), "status": "present", "site_id": site.id,
                                         "site": site.name})
            bags = w.rnd.randint(3, 6) if site is kothrud else w.rnd.randint(2, 4)
            w.add("material", w.at(d, 15), {"item": "cement", "qty": -bags, "unit": "bag", "source": "usage",
                                            "site_id": site.id, "site": site.name})
            cement_left[site.id] += bags
        if d % 3 == 0:
            w.add("material", w.at(d, 16), {"item": "eent", "qty": -w.rnd.choice([400, 600, 800]), "unit": "pc",
                                            "source": "usage", "site_id": baner.id, "site": baner.name})
        if d % 4 == 1:
            w.add("material", w.at(d, 16), {"item": "sariya", "qty": -w.rnd.choice([80, 120, 150]), "unit": "kg",
                                            "source": "usage", "site_id": kothrud.id, "site": kothrud.name})
        if d % 5 == 0:
            w.add("expenses", w.at(d, 12), {"note": w.rnd.choice(["diesel", "transport", "chai pani", "tools"]),
                                            "site_id": kothrud.id if d % 10 else baner.id},
                  w.rnd.choice([600, 800, 1500, 2200]))
    # Baner was sent 70 bags; keep it just under the low line today so the insight shows.
    over = cement_left[baner.id] - (70 - 6)
    if over > 0:
        w.add("material", w.at(12, 8), {"item": "cement", "qty": over, "unit": "bag", "source": "return",
                                       "note": "bags shifted from Kothrud", "site_id": baner.id, "site": baner.name})
        w.add("material", w.at(12, 8), {"item": "cement", "qty": -over, "unit": "bag", "source": "usage",
                                       "note": "bags shifted to Baner", "site_id": kothrud.id, "site": kothrud.name})

    # Named workers this week at Kothrud (wages due on Saturday).
    workers = [await w.person(n, "worker", ph) for n, ph in (("Raju Mistri", "9890200001"), ("Santosh", "9890200002"),
                                                             ("Mahesh", "9890200003"), ("Babu Helper", ""))]
    for i, wk in enumerate(workers):
        for d in range(min(w.now.weekday(), 5) + 1):
            w.add("labour", w.at(d, 9), {"status": "half" if (d + i) % 4 == 0 else "present", "site_id": kothrud.id,
                                         "site": kothrud.name}, person=wk)

    # Clients: running bills (they owe) and payments in.
    led = "client_payments"
    w.add(led, w.at(25, 12), {"flow": "credit", "note": "running bill 1", "site_id": kothrud.id}, 300000, 300000, patil)
    w.add(led, w.at(18, 17), {"flow": "in", "payment": "bank", "note": "RA bill 1"}, 300000, -300000, patil)
    w.add(led, w.at(6, 12), {"flow": "credit", "note": "running bill 2", "site_id": kothrud.id}, 220000, 220000, patil)
    w.add(led, w.at(3, 17), {"flow": "in", "payment": "upi", "note": "part"}, 120000, -120000, patil)
    w.add(led, w.at(21, 12), {"flow": "credit", "note": "running bill 1", "site_id": baner.id}, 180000, 180000, joshi)
    w.add(led, w.at(10, 17), {"flow": "in", "payment": "bank", "note": "part"}, 60000, -60000, joshi)
