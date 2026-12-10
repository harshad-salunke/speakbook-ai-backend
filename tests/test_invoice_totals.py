"""U5 (PLAN M7): calc.invoice_totals, table-driven (docs/universal-billing-system.md §3.3).
Every number on a bill comes from here (rule 1); the model never computes money."""

import pytest

from app.services import calc

RAHUL = [{"name": "shirt", "qty": 2, "rate": 800}, {"name": "trouser", "qty": 1, "rate": 1200}]


def tot(lines, **kw):
    r = calc.invoice_totals(lines, **kw)
    return r, r.lines[-1]


@pytest.mark.parametrize("kw,total,due", [
    ({}, 2800, 2800),
    ({"bill_discount_pct": 5}, 2660, 2660),                                   # the brief's Rahul example
    ({"bill_discount_amt": 100}, 2700, 2700),
    ({"bill_discount_pct": 5, "charges": [{"label": "delivery", "amount": 500}]}, 3160, 3160),
    ({"advance": 1000}, 2800, 1800),
    ({"advance": 800, "paid": 2000}, 2800, 0),
])
def test_rahul_table(kw, total, due):
    r, s = tot(RAHUL, **kw)
    assert s["total"] == total and s["due"] == due and r.value == due


def test_working_reads_like_the_owner_would_say_it():
    r, _ = tot(RAHUL, bill_discount_pct=5, charges=[{"label": "delivery", "amount": 50}])
    assert r.working.startswith("2 × 800 + 1 × 1,200 = 2,800 − 5% (140) = 2,660 + 50 delivery = 2,710")


def test_percent_discount_reapplies_after_an_edit():
    _, before = tot(RAHUL, bill_discount_pct=5)
    _, after = tot([{**RAHUL[0], "qty": 3}, RAHUL[1]], bill_discount_pct=5)  # "shirt 3 karo"
    assert before["discount"] == 140 and after["discount"] == 180 and after["total"] == 3420


def test_line_discount():
    _, s = tot([{"name": "a", "qty": 2, "rate": 100, "discount": 20}])
    assert s["subtotal"] == 180


@pytest.mark.parametrize("mode,cgst,sgst,igst", [("intra", 45, 45, 0), ("inter", 0, 0, 90), ("none", 0, 0, 0)])
def test_gst_split(mode, cgst, sgst, igst):
    _, s = tot([{"name": "x", "qty": 1, "rate": 500, "tax_rate": 18}], tax_mode=mode)
    assert (s["cgst"], s["sgst"], s["igst"]) == (cgst, sgst, igst)
    assert s["total"] == 500 + cgst + sgst + igst


def test_gst_after_bill_discount_and_taxable_charge():
    _, s = tot([{"name": "x", "qty": 1, "rate": 1000, "tax_rate": 12}], bill_discount_pct=10, tax_mode="intra",
               charges=[{"label": "packing", "amount": 100, "taxable": True, "tax_rate": 18}])
    # (1000 − 100) × 12% = 108 ; 100 × 18% = 18 → tax 126 ; taxable 1000
    assert s["taxable"] == 1000 and s["tax"] == 126 and s["total"] == 1126


def test_round_off_to_the_rupee():
    _, s = tot([{"name": "x", "qty": 3, "rate": 33.33}])
    assert s["total"] == 100 and s["round_off"] == 0.01
    _, s = tot([{"name": "x", "qty": 3, "rate": 33.33}], round_off=False)
    assert s["total"] == 99.99 and s["round_off"] == 0


def test_decimal_has_no_float_drift_on_big_bills():
    _, s = tot([{"name": "x", "qty": 1000, "rate": 0.1}] * 3, round_off=False)
    assert s["total"] == 300.0


@pytest.mark.parametrize("bad", [
    {"lines": [{"qty": -1, "rate": 10}]},
    {"lines": [{"qty": 1, "rate": 10, "discount": 11}]},
    {"lines": RAHUL, "bill_discount_pct": 101},
    {"lines": RAHUL, "bill_discount_amt": 5000},
    {"lines": RAHUL, "advance": 3000},
    {"lines": RAHUL, "charges": [{"label": "x", "amount": -5}]},
    {"lines": RAHUL, "tax_mode": "vat"},
])
def test_refused(bad):
    lines = bad.pop("lines")
    with pytest.raises(ValueError):
        calc.invoice_totals(lines, **bad)


T = [f"2026-12-0{i}T10:00:00+05:30" for i in range(1, 6)]


def test_credit_left_fifo_and_bill_tagged_payment():
    from datetime import datetime

    at = [datetime.fromisoformat(x) for x in T]
    rows = [{"id": "b1", "delta": 1000, "occurred_at": at[0], "doc_id": "D1"},
            {"id": "b2", "delta": 500, "occurred_at": at[1], "doc_id": "D2"},
            {"id": "p0", "delta": -200, "occurred_at": at[1], "doc_id": "D2"},   # paid on bill D2 itself
            {"id": "p1", "delta": -1100, "occurred_at": at[2]}]                 # "Ramesh ne 1100 diye"
    left = calc.credit_left(rows)
    assert left == {"b1": 0.0, "b2": 200.0}
    assert calc.payment_status(1000, left["b1"]) == "paid"
    assert calc.payment_status(500, left["b2"]) == "partial"
    assert calc.payment_status(500, 500) == "unpaid"


def test_retention_on_a_running_bill():
    _, s = tot([{"name": "slab work", "qty": 1, "rate": 100000}], retention_pct=5, advance=20000)
    assert (s["total"], s["retention"], s["due"]) == (100000, 5000, 75000)
    r, _ = tot([{"name": "slab work", "qty": 1, "rate": 100000}], retention_pct=5)
    assert "5% retention (5,000)" in r.working and r.working.endswith("= 95,000 due")
    with pytest.raises(ValueError):
        calc.invoice_totals([{"qty": 1, "rate": 100}], retention_pct=25)
