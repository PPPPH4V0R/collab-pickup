# Tests for MockPay, the stand-in payment provider (mockpay/app.py).
# Run from the project root: python -m pytest -q tests/test_mockpay.py
import pytest
from fastapi.testclient import TestClient
from mockpay import app as mockpay

client = TestClient(mockpay.app)
CHARGE = {"amount": "19.00", "currency": "CAD"}


@pytest.fixture(autouse=True)
def fresh_provider():
    mockpay.CHARGES.clear()
    mockpay.REFUNDS.clear()
    mockpay.state["mode"] = "ok"


def charge(key):
    return client.post("/charges", json=CHARGE, headers={"Idempotency-Key": key})


def set_mode(mode):
    assert client.post("/admin/mode", json={"mode": mode}).status_code == 200


def test_same_key_gives_the_same_charge():
    first, again = charge("charge-ord_1"), charge("charge-ord_1")
    assert (first.status_code, again.status_code) == (201, 200)
    assert first.json()["id"] == again.json()["id"]
    assert len(mockpay.CHARGES) == 1


def test_a_charge_can_be_looked_up_by_its_key():
    made = charge("charge-ord_1").json()
    assert client.get("/charges/charge-ord_1").json() == made
    assert client.get("/charges/charge-ord_2").status_code == 404


def test_decline_mode_declines_and_records_nothing():
    set_mode("decline")
    assert charge("charge-ord_1").status_code == 402
    assert mockpay.CHARGES == {}


def test_down_mode_answers_503_to_everything():
    set_mode("down")
    assert charge("charge-ord_1").status_code == 503
    assert client.get("/charges/charge-ord_1").status_code == 503


def test_refund_fail_mode_fails_refunds_only():
    set_mode("refund_fail")
    made = charge("charge-ord_1").json()
    refund = client.post("/refunds", json={"chargeId": made["id"]},
                         headers={"Idempotency-Key": "refund-ord_1"})
    assert refund.status_code == 503


def test_unknown_mode_is_refused():
    assert client.post("/admin/mode", json={"mode": "chaos"}).status_code == 400
