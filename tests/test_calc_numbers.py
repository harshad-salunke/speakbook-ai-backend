from datetime import datetime, timezone

import pytest

from app.services import calc
from app.services.numbers import fmt_money, numbers_in


@pytest.mark.parametrize("spoken,value", [
    ("dhai sau", 250), ("saade 14", 14.5), ("saade teen sau", 350), ("dedh hazaar", 1500),
    ("do hazaar paanch sau", 2500), ("₹4,500", 4500), ("250 rupaye", 250), ("fat 4.2", 4.2),
    ("साढ़े 14", 14.5), ("२५०", 250), ("5k", 5000), ("sava sau", 125),
])
def test_spoken_numbers(spoken, value):
    assert numbers_in(spoken) == [value]


def test_give_is_not_two():
    assert numbers_in("Ramesh ko 100 de do") == [100]


@pytest.mark.parametrize("spoken,values", [
    ("तेल शंभर रुपये", [100]), ("tel shambhar rupaye", [100]), ("tel sau rupaye", [100]),
    ("hazaar ka maal", [1000]), ("sau pachaas", [150]), ("एक लिटर तेल शंभर रुपयाला", [1, 100]),
    ("sau do", [100]), ("so tell me", []), ("she said", []),
])
def test_number_word_said_alone(spoken, values):
    assert numbers_in(spoken) == values


def test_indian_grouping():
    assert fmt_money(123456) == "₹1,23,456"
    assert fmt_money(16450) == "₹16,450"
    assert fmt_money(-150) == "−₹150"


def _e(delta=0.0, amount=0.0, values=None):
    return {"delta": delta, "amount": amount, "values": values or {},
            "occurred_at": datetime.now(timezone.utc), "person_id": "p"}


def test_balance_working():
    r = calc.balance([_e(250), _e(-100)])
    assert r.value == 150 and r.working == "250 − 100"


def test_labour_wage_matches_prd():
    rows = [_e(values={"status": "present"})] * 22 + [_e(values={"status": "half"})] * 3
    r = calc.labour_wage(rows, 700, "day", half_label="आधे दिन")
    assert r.value == 16450
    assert r.working == "22 × ₹700 + 3 आधे दिन × ₹350"


def test_bill_total():
    r = calc.bill([{"name": "aata", "qty": 5, "price": 40}, {"name": "tel", "qty": 1, "price": 205}])
    assert r.value == 405


def test_order_slip_with_advance():
    r = calc.bill([{"name": "blouse", "qty": 2, "price": 500}], paid=300)
    assert r.value == 700


def test_stock_set_resets_level():
    rows = [_e(values={"item": "cement", "qty": 40, "unit": "bag"}),
            _e(values={"item": "cement", "qty": -10}), _e(values={"item": "cement", "qty": 18, "set": True})]
    assert calc.stock_levels(rows)["cement"]["qty"] == 18


def test_maid_salary():
    rows = [_e(values={"status": "absent"})] * 3
    r = calc.maid_salary(rows, 3000)
    assert r.value == 2700
