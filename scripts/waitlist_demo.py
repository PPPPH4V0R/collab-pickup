# Waitlist demo: a returned unit goes straight to the first person waiting,
# never back on sale; they claim it, pay, and staff hand it over.
#
#   alice buys every Hero Burger -> bob joins the waitlist -> alice cancels one
#   -> the burger is held for bob, the menu still shows 0 (alice cannot buy it)
#   -> bob claims it -> the payment worker charges it -> staff take it through
#   PREPARING, READY and PICKED_UP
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


def burgers_on_sale():
    menu = {i["id"]: i for i in httpx.get(f"{API}/menu").json()["items"]}
    return menu["burger-hero"]["available"]


def order_burgers(who, qty):
    return httpx.post(f"{API}/orders", json={"lines": [{"itemId": "burger-hero", "qty": qty}]},
                      headers={**who, "Idempotency-Key": str(uuid.uuid4())})


def bobs_entry():
    return httpx.get(f"{API}/waitlist", headers=BOB).json()["entries"][0]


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

    print("1. Alice buys every Hero Burger on sale")
    alice_orders = [order_burgers(ALICE, qty).json()["orderId"] for qty in (2, 2, 2, 2, 1, 1)]
    show("burgers on sale", burgers_on_sale())

    print("2. Bob joins the waitlist")
    entry = httpx.post(f"{API}/items/burger-hero/waitlist", headers=BOB).json()
    show("bob's entry", entry["status"])

    print("3. Alice cancels a one-burger order")
    httpx.post(f"{API}/orders/{alice_orders[-1]}/cancel", headers=ALICE)
    entry = bobs_entry()
    show("bob's entry", f"{entry['status']}, held until {entry['heldUntil']}")
    show("burgers on sale", f"{burgers_on_sale()}  (the unit went to bob, not back on sale)")
    again = order_burgers(ALICE, 1).json()
    show("alice orders 1", f"{again['error']['code']}  (she cannot take bob's unit)")

    print("4. Bob claims the held burger")
    order = httpx.post(f"{API}/waitlist/{entry['entryId']}/claim", headers=BOB).json()
    show("bob's order", f"{order['status']}, CAD {order['total']}, ready by {order['readyBy']}")
    show("after payment", wait_for_payment(order["orderId"]))
    show("bob's entry", bobs_entry()["status"])

    print("5. Staff hand it over")
    for _ in range(3):
        moved = httpx.post(f"{API}/staff/orders/{order['orderId']}/advance", headers=STAFF).json()
        show("staff", moved["status"])
