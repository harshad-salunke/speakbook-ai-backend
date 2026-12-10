"""Finale maths (calc.py) and extraction post-processing — pure functions, no database."""

import json
from datetime import datetime, timedelta
from pathlib import Path

from app.services import calc, docflow, finance, scan
from app.services.calc import IST

FIX = Path(__file__).parent / "fixtures"


def _at(days_ago: int) -> datetime:
    return datetime.now(IST) - timedelta(days=days_ago)


def test_doc_totals_discount_advance_paid():
    r = calc.doc_totals([{"name": "aata", "qty": 5, "rate": 40}, {"name": "tel", "qty": 2, "rate": 180}],
                        discount=20, advance=100, paid=50)
    s = r.lines[-1]
    assert s["gross"] == 5 * 40 + 2 * 180 == 560
    assert s["net"] == 540 and r.value == s["due"] == 540 - 100 - 50
    assert "5 × 40 + 2 × 180" in r.working and r.working.endswith("= 390")


def test_purchase_check_recomputes_and_flags():
    ext = json.loads((FIX / "kirana_bill_1.json").read_text(encoding="utf-8"))
    norm = scan.normalize(ext)
    chk = calc.purchase_check(norm["lines"], norm["bill_total"])
    assert len(chk["lines"]) == 8
    parle = chk["lines"][6]
    assert parle["amount"] == 240 and parle["printed_amount"] == 250 and parle["amount_mismatch"]
    assert chk["total"] == sum(round(l["qty"] * l["rate"], 2) for l in norm["lines"])
    assert not chk["total_mismatch"]  # the printed total was right; only one line was misprinted
    wrong = calc.purchase_check(norm["lines"], norm["bill_total"] + 50)
    assert wrong["total_mismatch"] and wrong["difference"] == -50


def test_purchase_check_rate_from_line_total():
    chk = calc.purchase_check([{"item": "cement", "qty": 10, "rate": None, "amount": 3800}], None)
    assert chk["lines"][0]["rate"] == 380 and chk["total"] == 3800


def test_normalize_is_safe_with_bad_model_output():
    out = scan.normalize({"doc_type": "nonsense", "lines": [{"item": "", "qty": "x"}, {"item": "aata", "qty": "5",
                                                                                         "unit": "kilo", "rate": "₹40"}],
                          "bill_date": "05/12/2026", "bill_total": "1,200"})
    assert out["doc_type"] == "other" and out["bill_date"] == "" and out["bill_total"] == 1200
    assert out["lines"] == [{"raw_text": "aata", "item": "aata", "qty": 5.0, "unit": "kg", "rate": 40.0, "amount": None,
                             "confidence": 0.5}]


def test_every_fixture_recomputes():
    for f in sorted(FIX.glob("*_bill_*.json")):
        norm = scan.normalize(json.loads(f.read_text(encoding="utf-8")))
        assert norm["doc_type"] == "supplier_bill" and norm["lines"], f.name
        chk = calc.purchase_check(norm["lines"], norm["bill_total"])
        assert abs(chk["difference"]) <= 10, f.name  # fixtures print correct totals (one misprinted line max)
        assert (FIX / f.name.replace(".json", ".svg")).exists()


def test_classify_screen_text():
    assert scan.classify_text("₹500 received from Ramesh Patil via UPI") == "payment_screenshot"
    assert scan.classify_text("Meena: chest 34 waist 28") == "measurement_note"
    assert scan.classify_text("bhaiya 5 kg aata aur 1 litre tel bhej do") == "customer_order"
    assert scan.classify_text("Tax Invoice Bill No 22 Qty Rate Amount 10") == "supplier_bill"
    assert scan.classify_text("Kal milte hain") == "message"


def test_stock_level_adjust_resets():
    moves = [{"type": "in", "qty": 10, "occurred_at": _at(3)}, {"type": "out", "qty": -4, "occurred_at": _at(2)},
             {"type": "adjust", "qty": 0, "set_to": 25, "occurred_at": _at(1)}, {"type": "out", "qty": -5, "occurred_at": _at(0)}]
    assert calc.stock_level(moves) == 20


def test_learned_min_qty():
    outs = [{"type": "out", "qty": -4, "occurred_at": _at(d)} for d in range(14)]
    assert calc.learned_min_qty(outs) == round(4 * 14 / 14 * 3, 2) == 12.0
    assert calc.learned_min_qty([]) is None


def test_ageing_pays_oldest_first():
    rows = [{"delta": 500, "occurred_at": _at(40)}, {"delta": 300, "occurred_at": _at(10)},
            {"delta": 200, "occurred_at": _at(2)}, {"delta": -600, "occurred_at": _at(1)}]
    ag = calc.ageing(rows)
    assert ag["due"] == 400
    assert ag["buckets"] == {"0-7": 200.0, "8-30": 200.0, "30+": 0.0}  # the 500 was paid off first
    assert ag["oldest_days"] == 10


def test_profit_cogs_galla():
    cg = calc.cogs([{"qty": -5, "buy_price": 38}, {"qty": -2, "buy_price": 145}, {"qty": -1, "buy_price": None}])
    assert cg.value == 5 * 38 + 2 * 145 and cg.lines[0]["missing_cost"] == 1
    p = calc.profit(1000, cg.value, 100)
    assert p.value == 1000 - 480 - 100 and p.working.endswith("= 420")
    g = calc.galla(500, 7000, 1450, 0, 8450)
    assert g.lines[0]["expected"] == 8950 and g.value == -500


def test_milk_rate_chart_and_weekly_labour():
    chart = [{"fat": 3.0, "rate": 33}, {"fat": 4.0, "rate": 40}, {"fat": 4.5, "rate": 44}]
    assert calc.milk_rate(chart, 4.2) == 40 and calc.milk_rate(chart, 4.5) == 44 and calc.milk_rate(chart, 2.5) == 33
    assert calc.milk_rate(chart, None, flat=38) == 38
    r = calc.weekly_labour([{"worker": "Ramesh", "full": 5, "half": 1}, {"worker": "Suresh", "full": 6, "half": 0}],
                           600, {"Ramesh": 500})
    assert [x["pay"] for x in r.lines] == [5 * 600 + 300 - 500, 3600] and r.value == 2800 + 3600


def test_on_time_rate():
    rows = [{"delta": 1000, "occurred_at": _at(20)}, {"delta": -1000, "occurred_at": _at(5)},
            {"delta": 500, "occurred_at": _at(18)}]
    start, end = calc.period_range("all")
    assert finance.on_time_rate(rows, start, end) == round(100 * 1000 / 1500, 1)


def test_upi_text_parsing():
    assert finance.parse_upi("₹500 received from Ramesh Patil") == {"amount": 500.0, "payer": "Ramesh Patil"}
    assert finance.parse_upi("RAMESH PATIL has sent you Rs. 1,250.00") == {"amount": 1250.0, "payer": "Ramesh Patil"}
    assert finance.parse_upi("You paid ₹200 to Sharma Traders") is None


def test_reminder_schedule():
    assert finance.parse_schedule("har Monday Ramesh ko yaad dilao") == "weekly:0@10:00"
    assert finance.parse_schedule("roz 9 baje") == "daily@09:00"
    assert finance.parse_schedule("har mahine 5 tareekh") == "monthly:5@10:00"
    nxt = finance.next_run("weekly:0@10:00").astimezone(IST)
    assert nxt.weekday() == 0 and nxt > datetime.now(IST)


def test_edit_parsing():
    lines = [{"name": "aata", "qty": 5, "rate": 40}, {"name": "tel", "qty": 1, "rate": 180},
             {"name": "Parle-G", "qty": 2, "rate": 5}]
    assert docflow.parse_edit("tel 2 litre karo", lines) == [{"op": "set_qty", "index": 1, "value": 2.0, "unit": "L"}]
    assert docflow.parse_edit("Parle-G hata do", lines) == [{"op": "remove", "index": 2}]
    assert docflow.parse_edit("20 rupaye discount", lines) == [{"op": "discount", "value": 20.0}]
    assert docflow.parse_edit("naam Ramesh Patil likho", lines) == [{"op": "name", "value": "Ramesh Patil"}]
    assert docflow.parse_edit("advance 300 tha", lines) == [{"op": "advance", "value": 300.0}]
    assert docflow.parse_edit("Suresh ne kal 300 rupaye diye the dukaan pe", lines) == []


def test_weekly_labour_advance_never_below_zero():
    """An advance bigger than the wages: pay ₹0, the rest carries to the next bill (2026-12-11)."""
    r = calc.weekly_labour([{"worker": "Ramesh", "full": 2, "half": 0}], 600, {"Ramesh": 3500})
    assert r.lines[0]["pay"] == 0 and r.lines[0]["advance"] == 1200 and r.lines[0]["carry"] == 2300 and r.value == 0
