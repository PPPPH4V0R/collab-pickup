# Gift waitlist demo: a bonus gift that comes back goes straight to the first
# order waiting for one, never back to stock.
#
#   alice takes every Hero Set gift -> bob orders a Hero Set and waits for a
#   gift -> alice cancels one order -> bob's order now includes the gift,
#   stock is still 0 -> bob's order is paid -> the staff pickup queue says
#   "Give 1 bonus gift"
#
# Needs the API and MockPay running (start.bat). It runs a payment worker in
# this script, so it works with or without the "Payment worker" window.
# It resets the demo data first.
# Run from the project root: python scripts/waitlist_demo.py
# (API_URL and PAYMENT_URL can point it at other ports.)
import os
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # import app/ and seed.py

import httpx
from app import logs
from app.config import settings
from app.payment import PaymentClient
from app.postgres_repository import PostgresRepository, make_engine
from app.worker import Worker
import seed

API = os.environ.get("API_URL", "http://127.0.0.1:8000")
engine = make_engine(settings.database_url)
worker = Worker(PostgresRepository(engine), PaymentClient(settings.payment_url))


def login(username):
    token = httpx.post(f"{API}/auth/login", json={"username": username,
                                                  "password": seed.DEMO_PASSWORD})
    return {"Authorization": f"Bearer {token.json()['accessToken']}"}


def show(label, value):
    print(f"  {label:<16}: {value}")


def hero_set():
    menu = {i["id"]: i for i in httpx.get(f"{API}/menu").json()["items"]}
    return menu["combo-hero-set"]


def gifts():
    combo = hero_set()
    return f"{combo['bonusRemaining']} in stock, {combo['giftWaitlistLength']} waiting"


def order(who, wait=False):
    line = {"itemId": "combo-hero-set", "qty": 1, **({"waitForGift": True} if wait else {})}
    return httpx.post(f"{API}/orders", json={"lines": [line]},
                      headers={**who, "Idempotency-Key": str(uuid.uuid4())}).json()


def gift_state(bonus):
    if bonus["included"]:
        return "Included"
    if bonus["waiting"]:
        return f"On the waitlist, {bonus['ahead']} ahead"
    return "Ran out"


def bobs_gift(order_id):
    return gift_state(httpx.get(f"{API}/orders/{order_id}", headers=BOB).json()["bonus"][0])


def wait_for_payment(order_id):
    for _ in range(100):
        worker.run_once()
        status = httpx.get(f"{API}/orders/{order_id}", headers=BOB).json()["status"]
        if status != "PENDING_PAYMENT":
            return status
        time.sleep(0.2)
    print("  !! the payment did not go through -- is MockPay running?")
    sys.exit(1)


if __name__ == "__main__":
    logs.enabled = False          # the worker's JSON log lines would hide the report
    seed.reset(engine)
    ALICE, BOB, STAFF = login("alice"), login("bob"), login("staff")
    print(f"Demo data reset. API {API}\n")

    print("1. Alice buys three Hero Sets and takes every bonus gift")
    alice_orders = [order(ALICE)["orderId"] for _ in range(3)]
    show("Hero Set gifts", gifts())

    print("2. Bob orders a Hero Set and joins the gift waitlist")
    bob_order = order(BOB, wait=True)
    show("bob's gift", gift_state(bob_order["bonus"][0]))
    show("Hero Set gifts", gifts())

    print("3. Alice cancels one order")
    httpx.post(f"{API}/orders/{alice_orders[0]}/cancel", headers=ALICE)
    show("bob's gift", f"{bobs_gift(bob_order['orderId'])}  (the returned gift went to his order)")
    show("Hero Set gifts", f"{gifts()}  (it never went back to stock)")

    print("4. Bob's order is paid and reaches the kitchen")
    show("bob's order", wait_for_payment(bob_order["orderId"]))
    queue = httpx.get(f"{API}/staff/orders", headers=STAFF).json()["orders"]
    mine = next(o for o in queue if o["orderId"] == bob_order["orderId"])
    to_give = sum(b["included"] for b in mine["bonus"])
    show("staff queue", f"{mine['customer']}: 1 Hero Set -- Give {to_give} bonus gift")
