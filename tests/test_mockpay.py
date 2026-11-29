# Tests for MockPay, the stand-in payment provider (mockpay/app.py).
# Failures are forced per request with X-Demo-* headers.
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


def charge(key, **demo):
    return client.post("/charges", json=CHARGE, headers={"Idempotency-Key": key, **demo})


def refund(key, charge_id, **demo):
    return client.post("/refunds", json={"chargeId": charge_id},
                       headers={"Idempotency-Key": key, **demo})


def test_same_key_gives_the_same_charge():
    first, again = charge("charge-ord_1"), charge("charge-ord_1")
    assert (first.status_code, again.status_code) == (201, 200)
    assert first.json()["id"] == again.json()["id"]
    assert len(mockpay.CHARGES) == 1


def test_a_charge_needs_an_idempotency_key():
    assert client.post("/charges", json=CHARGE).status_code == 422


def test_a_charge_can_be_looked_up_by_its_key():
    made = charge("charge-ord_1").json()
    assert client.get("/charges/charge-ord_1").json() == made
    assert client.get("/charges/charge-ord_2").status_code == 404


def test_decline_header_declines_and_records_nothing():
    assert charge("charge-ord_1", **{"X-Demo-Fail": "decline"}).status_code == 402
    assert mockpay.CHARGES == {}


def test_unavailable_header_answers_503_and_records_nothing():
    down = {"X-Demo-Fail": "unavailable"}
    assert charge("charge-ord_1", **down).status_code == 503
    assert client.get("/charges/charge-ord_1", headers=down).status_code == 503
    assert mockpay.CHARGES == {}


def test_refund_header_fails_the_refund_only():
    made = charge("charge-ord_1").json()
    assert refund("refund-ord_1", made["id"], **{"X-Demo-Fail": "refund"}).status_code == 503
    assert refund("refund-ord_1", made["id"]).status_code == 201
    assert refund("refund-ord_1", made["id"]).status_code == 200      # same key, same refund
    assert len(mockpay.REFUNDS) == 1


def test_timeout_header_still_makes_the_charge(monkeypatch):
    naps = []
    monkeypatch.setattr(mockpay.time, "sleep", naps.append)          # do not really wait
    assert charge("charge-ord_1", **{"X-Demo-Fail": "timeout"}).status_code == 201
    assert naps == [10]                             # the answer would come after 10 s
    assert "charge-ord_1" in mockpay.CHARGES        # but the money was taken


def test_slow_header_delays_lookups_too(monkeypatch):
    naps = []
    monkeypatch.setattr(mockpay.time, "sleep", naps.append)
    client.get("/charges/charge-ord_1", headers={"X-Demo-Slow": "3"})
    assert naps == [3.0]
