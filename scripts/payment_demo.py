# Payment demo: one Hero Set order through each branch of the payment flow,
# printing what happens to the order and to the stock.
#
#   1. charge succeeds                    -> PAID
#   2. card declined                      -> FAILED, burger and gift back
#   3. MockPay answers too late           -> worker asks MockPay -> PAID, charged once
#   4. MockPay down, payment window ends  -> retries with backoff -> EXPIRED, stock back;
#                                            MockPay recovers: no charge is sent for it
#   5. charged, but no answer at all,     -> EXPIRED, stock back; MockPay answers again:
#      payment window ends                   the worker finds the charge and refunds it
#   6. charged, but no answer for all     -> FAILED, stock back (nobody waits); the worker
#      5 tries                               keeps looking: finds the charge -> REFUNDED
#   7. paid order cancelled               -> CANCELLED, stock back -> REFUNDED
#   8. refund keeps failing               -> on the staff list of orders needing attention
#
# Like the course's demo, the payment worker runs INSIDE this script, with a
# payment client that adds X-Demo-* headers to its calls so MockPay fails on
# purpose (see mockpay/app.py). The worker and the API have no demo code.
# Needs the API and MockPay running (start.bat), but NOT the "Payment worker"
# window: close it first, or it takes the orders before this script's worker.
# It resets the demo data first.
# Run from the project root: python scripts/payment_demo.py
# (API_URL and PAYMENT_URL can point it at other ports.)
import os
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # import app/ and seed.py

import httpx
from sqlalchemy import text
from app import logs
from app.config import settings
from app.payment import PaymentClient
from app.postgres_repository import PostgresRepository, make_engine
from app.worker import Worker
import seed

API = os.environ.get("API_URL", "http://127.0.0.1:8000")
PAY = settings.payment_url
engine = make_engine(settings.database_url)
HERO_SET = {"lines": [{"itemId": "combo-hero-set", "qty": 1}]}

# The demo headers MockPay understands.
DECLINE = {"X-Demo-Fail": "decline"}
TIMEOUT = {"X-Demo-Fail": "timeout"}          # charge made, answer after 10 s
UNAVAILABLE = {"X-Demo-Fail": "unavailable"}  # 503, as if MockPay were down
REFUND_FAILS = {"X-Demo-Fail": "refund"}
SLOW = {"X-Demo-Slow": "3"}                   # answer after 3 s: past the worker's 2 s
NO_ANSWER = {**TIMEOUT, **SLOW}               # charge made, but no call ever answers in time


class DemoPaymentClient(PaymentClient):
    """The real client, plus the X-Demo-* headers the current branch asks for.
    demo: {call: headers}, call being "charge", "find_charge" or "refund"."""
    def __init__(self, base_url):
        super().__init__(base_url)
        self.demo = {}

    def extra_headers(self, call):
        return self.demo.get(call, {})


payment = DemoPaymentClient(PAY)
worker = Worker(PostgresRepository(engine), payment)


def login(username):
    token = httpx.post(f"{API}/auth/login", json={"username": username,
                                                  "password": seed.DEMO_PASSWORD})
    return {"Authorization": f"Bearer {token.json()['accessToken']}"}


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
        return conn.execute(text("SELECT status, attempts, last_error,"
                                 " EXTRACT(EPOCH FROM next_attempt_at - now()) AS retry_in"
                                 " FROM outbox WHERE order_id = :o AND kind = :k"),
                            {"o": order_id, "k": kind}).mappings().first()


def show(label, value):
    print(f"  {label:<13}: {value}")


def wait_until(check, what, timeout=60):
    """Run the worker round after round until check() returns something true."""
    start = time.time()
    while time.time() - start < timeout:
        worker.run_once()
        result = check()
        if result:
            return result
        time.sleep(0.2)
    print(f"  !! still waiting for {what} after {timeout} s -- "
          f"is the 'Payment worker' window still open? Close it and run again.")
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


def branch(title, demo, said):
    """Start a branch: tell the payment client which headers to send."""
    print(f"\n=== {title} ({said}) ===")
    payment.demo = demo
    show("stock before", stock())


# ---------- the eight branches ----------

def charge_succeeds():
    branch("1. Charge succeeds", {}, "no demo headers")
    order_id = place()
    wait_for_status(order_id, "PAID")
    show("stock after", stock() + "  (the order keeps its burger and gift)")


def card_declined():
    branch("2. Card declined", {"charge": DECLINE}, "charges: X-Demo-Fail: decline")
    order_id = place()
    wait_for_status(order_id, "FAILED")
    show("stock after", stock() + "  (given back)")


def answer_too_late():
    branch("3. MockPay answers after the worker's 2 s timeout", {"charge": TIMEOUT},
           "charges: X-Demo-Fail: timeout")
    order_id = place()
    wait_for_status(order_id, "PAID")
    key = f"charge-{order_id}"
    charge = httpx.get(f"{PAY}/charges/{key}").json()
    with engine.connect() as conn:
        ours = conn.execute(text("SELECT charge_id FROM orders WHERE id = :o"),
                            {"o": order_id}).scalar()
    show("MockPay", f"one charge for key {key}: {charge['id']}")
    show("our order", f"charge_id {ours} -- the worker asked instead of charging again")


def watch_tries(order_id, tries):
    """Print each failed charge try until there have been `tries` of them."""
    seen = 0
    def enough():
        nonlocal seen
        entry = outbox(order_id, "CHARGE")
        if entry["attempts"] > seen:
            seen = entry["attempts"]
            # The wait is 1, 2, 4, 8 s with random jitter (x0.5 to x1.5).
            show(f"try {seen}", f"failed ({entry['last_error']}), "
                                f"next try in {float(entry['retry_in']):.1f} s")
        return seen >= tries
    wait_until(enough, f"{tries} failed tries")


def close_payment_window(order_id):
    with engine.begin() as conn:      # demo only: let the 15-minute payment window end now
        conn.execute(text("UPDATE orders SET payment_due_by = now() WHERE id = :o"),
                     {"o": order_id})
    show("time passes", "the payment window closes")
    wait_for_status(order_id, "EXPIRED")
    show("stock after", stock() + "  (given back)")


def provider_down():
    branch("4. MockPay is down until the payment window closes",
           {"charge": UNAVAILABLE, "find_charge": UNAVAILABLE}, "every call: X-Demo-Fail: unavailable")
    order_id = place()
    watch_tries(order_id, 2)
    close_payment_window(order_id)
    print("  -- MockPay comes back (no more demo headers) --")
    payment.demo = {}
    wait_until(lambda: outbox(order_id, "CHARGE")["status"] == "SKIPPED", "the charge to be dropped")
    show("charge", "not sent: the order had expired, and MockPay has no charge from an earlier try")
    show("order", f"{status(order_id)} -- never charged, nothing to refund")


def charged_but_never_told():
    branch("5. The charge is made, but no answer comes, not even to a lookup",
           {"charge": NO_ANSWER, "find_charge": SLOW}, "charges: timeout; every call: X-Demo-Slow: 3")
    order_id = place()
    watch_tries(order_id, 1)
    close_payment_window(order_id)
    print("  -- MockPay answers again (no more demo headers) --")
    payment.demo = {}
    wait_for_status(order_id, "REFUNDED")
    charge = httpx.get(f"{PAY}/charges/charge-{order_id}").json()
    show("MockPay", f"charge {charge['id']} was made by try 1; the worker only looked it up,")
    show("", "sent no new charge, and refunded it because the order had expired")
    show("stock after", stock() + "  (unchanged: given back only once)")


def never_confirmed():
    branch("6. The charge is made, but no answer comes for all 5 tries",
           {"charge": NO_ANSWER, "find_charge": SLOW}, "charges: timeout; every call: X-Demo-Slow: 3")
    order_id = place()
    watch_tries(order_id, 4)
    wait_for_status(order_id, "FAILED")
    show("stock after", stock() + "  (given back: nobody waits for an unknown payment)")
    print("  -- MockPay answers again; the worker is still checking for the money --")
    payment.demo = {}
    wait_for_status(order_id, "REFUNDED")
    charge = httpx.get(f"{PAY}/charges/charge-{order_id}").json()
    show("MockPay", f"charge {charge['id']} from try 1 was found and refunded")


def cancel_after_paying():
    branch("7. Customer cancels a paid order", {}, "no demo headers")
    order_id = place()
    wait_for_status(order_id, "PAID")
    cancelled = httpx.post(f"{API}/orders/{order_id}/cancel", headers=ALICE).json()
    show("cancel", cancelled["status"])
    show("stock now", stock() + "  (given back)")
    wait_for_status(order_id, "REFUNDED")


def refund_keeps_failing():
    branch("8. Refund keeps failing", {"refund": REFUND_FAILS}, "refunds: X-Demo-Fail: refund")
    order_id = place()
    wait_for_status(order_id, "PAID")
    httpx.post(f"{API}/orders/{order_id}/cancel", headers=ALICE)
    show("cancel", status(order_id))
    staff = login("staff")
    def on_staff_list():
        entry = outbox(order_id, "REFUND")
        if entry and entry["status"] == "FAILED":
            listed = httpx.get(f"{API}/staff/orders-needing-attention", headers=staff).json()
            return [o for o in listed["orders"] if o["orderId"] == order_id]
    [flagged] = wait_until(on_staff_list, "the refund to give up")
    show("refund", f"{outbox(order_id, 'REFUND')['last_error']}")
    show("staff list", f"{flagged['customer']}, {flagged['currency']} {flagged['total']}, "
                       f"charge {flagged['chargeId']} -- a person refunds it by hand")


if __name__ == "__main__":
    print("The payment worker runs inside this script: close the 'Payment worker' window first.")
    logs.enabled = False          # the worker's JSON log lines would hide the report
    seed.reset(engine)
    ALICE = login("alice")
    print(f"Demo data reset. API {API}, MockPay {PAY}")
    charge_succeeds()
    card_declined()
    answer_too_late()
    provider_down()
    charged_but_never_told()
    never_confirmed()
    cancel_after_paying()
    refund_keeps_failing()
