# Payment demo: one Hero Set order through each branch of the payment flow,
# against the real processes (API, payment worker, MockPay), printing what
# happens to the order and to the stock.
#
#   1. charge succeeds                    -> PAID
#   2. card declined                      -> FAILED, burger and gift back
#   3. MockPay answers too late           -> worker asks MockPay -> PAID, charged once
#   4. MockPay down, payment window ends  -> retries with backoff -> EXPIRED, stock back;
#                                            MockPay recovers, the late charge is refunded
#   5. paid order cancelled               -> CANCELLED, stock back -> REFUNDED
#   6. refund keeps failing               -> on the staff list of orders needing attention
#
# Failures are switched on MockPay itself (POST /admin/mode), never in our API.
# Needs the three processes running (start.bat). It resets the demo data first.
# Run from the project root: python scripts/payment_demo.py
# (API_URL and PAYMENT_URL can point it at other ports.)
import os
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # import app/ and seed.py

import httpx
from sqlalchemy import create_engine, text
from app.config import settings
import seed

API = os.environ.get("API_URL", "http://127.0.0.1:8000")
PAY = settings.payment_url
engine = create_engine(settings.database_url)
HERO_SET = {"lines": [{"itemId": "combo-hero-set", "qty": 1}]}


def login(username):
    token = httpx.post(f"{API}/auth/login", json={"username": username,
                                                  "password": seed.DEMO_PASSWORD})
    return {"Authorization": f"Bearer {token.json()['accessToken']}"}


def set_mode(mode):
    httpx.post(f"{PAY}/admin/mode", json={"mode": mode}).raise_for_status()


def stock():
    menu = {i["id"]: i for i in httpx.get(f"{API}/menu").json()["items"]}
    burgers, gifts = menu["burger-hero"]["available"], menu["combo-hero-set"]["bonusRemaining"]
    return f"{burgers} burgers on sale, {gifts} gift{'' if gifts == 1 else 's'} left"


def place():
    headers = {**ALICE, "Idempotency-Key": str(uuid.uuid4())}
    order = httpx.post(f"{API}/orders", json=HERO_SET, headers=headers).json()
    show("placed", f"{order['status']}, CAD {order['total']} -- {stock()}")
    return order["orderId"]


def status(order_id):
    return httpx.get(f"{API}/orders/{order_id}", headers=ALICE).json()["status"]


def outbox(order_id, kind):
    with engine.connect() as conn:
        return conn.execute(text("SELECT status, attempts, last_error FROM outbox"
                                 " WHERE order_id = :o AND kind = :k"),
                            {"o": order_id, "k": kind}).mappings().first()


def show(label, value):
    print(f"  {label:<13}: {value}")


def wait_until(check, what, timeout=40):
    """Poll until check() returns something true; give up after timeout."""
    start = time.time()
    while time.time() - start < timeout:
        result = check()
        if result:
            return result
        time.sleep(0.3)
    print(f"  !! still waiting for {what} after {timeout} s -- is the payment worker running?")
    sys.exit(1)


def wait_for_status(order_id, wanted):
    """Print every status the order goes through until it reaches `wanted`."""
    start, seen = time.time(), status(order_id)
    def reached():
        nonlocal seen
        now = status(order_id)
        if now != seen:
            show(f"+{time.time() - start:.1f} s", now)
            seen = now
        return now == wanted
    wait_until(reached, wanted)


def branch(title, mode):
    print(f"\n=== {title} (MockPay mode: {mode}) ===")
    set_mode(mode)
    show("stock before", stock())


# ---------- the six branches ----------

def charge_succeeds():
    branch("1. Charge succeeds", "ok")
    order_id = place()
    wait_for_status(order_id, "PAID")
    show("stock after", stock() + "  (the order keeps its burger and gift)")


def card_declined():
    branch("2. Card declined", "decline")
    order_id = place()
    wait_for_status(order_id, "FAILED")
    show("stock after", stock() + "  (given back)")


def answer_too_late():
    branch("3. MockPay answers after the worker's 2 s timeout", "timeout")
    order_id = place()
    wait_for_status(order_id, "PAID")
    key = f"charge-{order_id}"
    charge = httpx.get(f"{PAY}/charges/{key}").json()
    with engine.connect() as conn:
        ours = conn.execute(text("SELECT charge_id FROM orders WHERE id = :o"),
                            {"o": order_id}).scalar()
    show("MockPay", f"one charge for key {key}: {charge['id']}")
    show("our order", f"charge_id {ours} -- the worker asked instead of charging again")


def provider_down():
    branch("4. MockPay is down", "down")
    order_id = place()
    seen = 0
    def two_failed_tries():
        nonlocal seen
        entry = outbox(order_id, "CHARGE")
        if entry["attempts"] > seen:
            seen = entry["attempts"]
            show(f"try {seen}", f"failed ({entry['last_error']}), "
                                f"next try in {2 ** (seen - 1)} s")
        return seen >= 2
    wait_until(two_failed_tries, "two failed tries")
    with engine.begin() as conn:      # demo only: let the 15-minute payment window end now
        conn.execute(text("UPDATE orders SET payment_due_by = now() WHERE id = :o"),
                     {"o": order_id})
    show("time passes", "the payment window closes")
    wait_for_status(order_id, "EXPIRED")
    show("stock after", stock() + "  (given back)")
    print("  -- MockPay comes back; the charge still owed now goes through, too late --")
    set_mode("ok")
    wait_for_status(order_id, "REFUNDED")
    show("stock after", stock() + "  (unchanged: given back only once)")


def cancel_after_paying():
    branch("5. Customer cancels a paid order", "ok")
    order_id = place()
    wait_for_status(order_id, "PAID")
    cancelled = httpx.post(f"{API}/orders/{order_id}/cancel", headers=ALICE).json()
    show("cancel", cancelled["status"])
    show("stock now", stock() + "  (given back)")
    wait_for_status(order_id, "REFUNDED")


def refund_keeps_failing():
    branch("6. Refund keeps failing", "ok")
    order_id = place()
    wait_for_status(order_id, "PAID")
    set_mode("refund_fail")
    show("MockPay mode", "refund_fail")
    httpx.post(f"{API}/orders/{order_id}/cancel", headers=ALICE)
    show("cancel", status(order_id))
    staff = login("staff")
    def on_staff_list():
        entry = outbox(order_id, "REFUND")
        if entry["status"] == "FAILED":
            listed = httpx.get(f"{API}/staff/orders-needing-attention", headers=staff).json()
            return [o for o in listed["orders"] if o["orderId"] == order_id]
    [flagged] = wait_until(on_staff_list, "the refund to give up")
    show("refund", f"{outbox(order_id, 'REFUND')['last_error']}")
    show("staff list", f"{flagged['customer']}, {flagged['currency']} {flagged['total']}, "
                       f"charge {flagged['chargeId']} -- a person refunds it by hand")
    set_mode("ok")


if __name__ == "__main__":
    seed.reset(engine)
    ALICE = login("alice")
    print(f"Demo data reset. API {API}, MockPay {PAY}")
    charge_succeeds()
    card_declined()
    answer_too_late()
    provider_down()
    cancel_after_paying()
    refund_keeps_failing()
    print("\nMockPay is back in mode ok.")
