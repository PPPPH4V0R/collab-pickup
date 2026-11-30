# Gift waitlist demo: the Hero Set and the Snack Set both come with the Hero
# sticker, so they share its stock and its waitlist. A sticker that comes
# back goes to whoever has waited longest, whichever combo they ordered,
# never back to stock.
#
#   alice takes all 3 stickers with three Hero Sets -> bob orders a Snack Set
#   and waits -> alice orders another Hero Set and waits behind him -> alice
#   cancels one of her first orders -> the sticker goes to bob, who queued
#   first -> staff add one sticker -> it goes to alice's waiting order ->
#   bob's order is paid and the staff pickup queue says "Give Hero sticker"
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


def stickers():
    """The Hero sticker as the menu shows it (the same on both combos)."""
    menu = {i["id"]: i for i in httpx.get(f"{API}/menu").json()["items"]}
    hero, snack = (menu[c]["gifts"][0] for c in ("combo-hero-set", "combo-snack-set"))
    assert hero == snack                                  # one stock, one line
    return f"{hero['remaining']} in stock, {hero['waiting']} waiting"


def order(who, combo, wait=False):
    line = {"itemId": combo, "qty": 1, **({"waitForGift": True} if wait else {})}
    return httpx.post(f"{API}/orders", json={"lines": [line]},
                      headers={**who, "Idempotency-Key": str(uuid.uuid4())}).json()


def gift_state(bonus):
    name = bonus["giftName"]
    if bonus["included"]:
        return f"{name} included"
    if bonus["waiting"]:
        return f"{name}: on the waitlist, {bonus['ahead']} ahead"
    return f"{name} ran out"


def gift_of(who, order_id):
    return gift_state(httpx.get(f"{API}/orders/{order_id}", headers=who).json()["bonus"][0])


def wait_for_payment(who, order_id):
    for _ in range(100):
        worker.run_once()
        status = httpx.get(f"{API}/orders/{order_id}", headers=who).json()["status"]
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

    print("1. Alice buys three Hero Sets and takes every Hero sticker")
    alice_orders = [order(ALICE, "combo-hero-set")["orderId"] for _ in range(3)]
    show("Hero sticker", stickers())

    print("2. Bob orders a Snack Set and joins the sticker's waitlist")
    bob_order = order(BOB, "combo-snack-set", wait=True)
    show("bob's gift", gift_state(bob_order["bonus"][0]))

    print("3. Alice orders another Hero Set and waits too, behind bob")
    alice_waits = order(ALICE, "combo-hero-set", wait=True)
    show("alice's gift", gift_state(alice_waits["bonus"][0]))
    show("Hero sticker", f"{stickers()}  (one line for both combos)")

    print("4. Alice cancels one of her first Hero Sets")
    httpx.post(f"{API}/orders/{alice_orders[0]}/cancel", headers=ALICE)
    show("bob's gift", f"{gift_of(BOB, bob_order['orderId'])}  (he queued first)")
    show("alice's gift", gift_of(ALICE, alice_waits["orderId"]))
    show("Hero sticker", f"{stickers()}  (it never went back to stock)")

    print("5. Staff add one Hero sticker")
    stock = httpx.post(f"{API}/gifts/gift-hero-sticker/stock", json={"quantity": 1},
                       headers=STAFF).json()
    show("restock", f"{stock['toWaitlist']} to the waitlist, {stock['toStock']} to stock")
    show("alice's gift", gift_of(ALICE, alice_waits["orderId"]))
    show("Hero sticker", stickers())

    print("6. Bob's order is paid and reaches the kitchen")
    show("bob's order", wait_for_payment(BOB, bob_order["orderId"]))
    queue = httpx.get(f"{API}/staff/orders", headers=STAFF).json()["orders"]
    mine = next(o for o in queue if o["orderId"] == bob_order["orderId"])
    give = ", ".join(b["giftName"] for b in mine["bonus"] if b["included"])
    show("staff queue", f"{mine['customer']}: 1 Snack Set -- Give {give}")
