# Tests for the HTTP layer with FastAPI's TestClient (no server needed).
# Tokens are made with auth.issue(), so no password is needed; these
# requests are all refused at the door before they reach the database.
# Run from the project root: python -m pytest -q tests/test_api.py
import json
import secrets
from fastapi.testclient import TestClient
from sqlalchemy import text
from app.auth import issue, verify
from app.main import app, repo

engine = repo.engine

client = TestClient(app)
ALICE = {"Authorization": f"Bearer {issue('u-alice', 'customer')}"}
STAFF = {"Authorization": f"Bearer {issue('u-staff', 'staff')}"}
NEW_BATCH = {"releaseAt": "2026-11-13T09:00:00-05:00", "quantity": 5}
HERO_SET = {"lines": [{"itemId": "combo-hero-set", "qty": 1}]}


def assert_error_shape(response, code):
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "details"}
    assert body["error"]["code"] == code


def test_no_token_gives_401():
    response = client.get("/orders")
    assert response.status_code == 401
    assert_error_shape(response, "UNAUTHENTICATED")


def test_garbage_token_gives_401():
    response = client.get("/orders", headers={"Authorization": "Bearer not.a.token"})
    assert response.status_code == 401
    assert_error_shape(response, "INVALID_TOKEN")


def test_customer_on_staff_route_gives_403():
    response = client.post("/items/burger-hero/batches", json=NEW_BATCH, headers=ALICE)
    assert response.status_code == 403
    assert_error_shape(response, "FORBIDDEN")


def test_missing_idempotency_key_gives_400():
    response = client.post("/orders", json=HERO_SET, headers=ALICE)
    assert response.status_code == 400
    assert_error_shape(response, "VALIDATION_ERROR")


def test_quantity_zero_gives_400():
    response = client.post("/orders", json={"lines": [{"itemId": "fries", "qty": 0}]},
                           headers={**ALICE, "Idempotency-Key": "k1"})
    assert response.status_code == 400
    assert_error_shape(response, "VALIDATION_ERROR")


def test_control_character_in_an_id_gives_400_not_500():
    # PostgreSQL text cannot hold NUL; the contract's id pattern stops it first.
    response = client.post("/orders", json={"lines": [{"itemId": "fries\x00", "qty": 1}]},
                           headers={**ALICE, "Idempotency-Key": "k1"})
    assert response.status_code == 400
    assert_error_shape(response, "VALIDATION_ERROR")


def test_unknown_url_uses_the_same_error_shape():
    response = client.get("/no-such-page")
    assert response.status_code == 404
    assert_error_shape(response, "HTTP_ERROR")


# ---------- registration (these four reach the database) ----------

def new_username():
    return f"carol_{secrets.token_hex(4)}"     # unique on every run


def test_register_gives_201_and_a_token_that_can_order():
    response = client.post("/auth/register",
                           json={"username": new_username(), "password": "long-enough"})
    assert response.status_code == 201
    carol = {"Authorization": f"Bearer {response.json()['accessToken']}"}
    order = client.post("/orders", json={"lines": [{"itemId": "fries", "qty": 1}]},
                        headers={**carol, "Idempotency-Key": secrets.token_hex(8)})
    assert order.status_code == 201


def test_register_taken_username_gives_409():
    body = {"username": new_username(), "password": "long-enough"}
    client.post("/auth/register", json=body)
    response = client.post("/auth/register", json=body)
    assert response.status_code == 409
    assert_error_shape(response, "USERNAME_TAKEN")


def test_register_short_password_gives_400():
    response = client.post("/auth/register", json={"username": new_username(), "password": "short"})
    assert response.status_code == 400
    assert_error_shape(response, "VALIDATION_ERROR")


def test_register_cannot_ask_for_the_staff_role():
    response = client.post("/auth/register", json={
        "username": new_username(), "password": "long-enough", "role": "staff"})
    assert response.status_code == 201
    assert verify(response.json()["accessToken"])["role"] == "customer"


# ---------- staff: new menu items (the 201 / 409 / 422 ones reach the database) ----------

def new_combo_body():
    return {"id": f"duo_{secrets.token_hex(4)}", "name": "Blue Duo", "kind": "combo",
            "price": "9.50", "components": [{"itemId": "drink-blue-soda", "qty": 2}],
            "bonusGifts": 2}


def test_customer_cannot_add_menu_items():
    response = client.post("/items", json=new_combo_body(), headers=ALICE)
    assert response.status_code == 403
    assert_error_shape(response, "FORBIDDEN")


def test_staff_add_a_combo_gives_201_and_a_menu_entry():
    body = new_combo_body()
    response = client.post("/items", json=body, headers=STAFF)
    assert response.status_code == 201
    entry = response.json()
    assert (entry["id"], entry["kind"], entry["bonusRemaining"]) == (body["id"], "combo", 2)


def test_staff_add_an_existing_id_gives_409():
    body = new_combo_body()
    client.post("/items", json=body, headers=STAFF)
    response = client.post("/items", json=body, headers=STAFF)
    assert response.status_code == 409
    assert_error_shape(response, "ITEM_ID_TAKEN")


def test_combo_inside_a_combo_gives_422():
    body = {**new_combo_body(), "components": [{"itemId": "combo-hero-set", "qty": 1}]}
    response = client.post("/items", json=body, headers=STAFF)
    assert response.status_code == 422
    assert_error_shape(response, "INVALID_ITEM")


def test_price_must_be_a_money_string():
    response = client.post("/items", json={**new_combo_body(), "price": "9.999"}, headers=STAFF)
    assert response.status_code == 400
    assert_error_shape(response, "VALIDATION_ERROR")


# ---------- web pages (static files, not part of the contract) ----------

def test_the_four_pages_are_served():
    for path in ["/login", "/staff/login", "/customer", "/checkout", "/staff"]:
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.headers["content-type"].startswith("text/html")


def test_pages_and_their_files_are_never_cached():
    for path in ["/login", "/staff/login", "/customer", "/checkout", "/staff",
                 "/static/style.css", "/static/api.js", "/static/customer.js"]:
        assert client.get(path).headers.get("cache-control") == "no-store", path


def test_api_responses_are_not_marked_no_store():
    assert "cache-control" not in client.get("/healthz").headers


def test_home_redirects_to_the_customer_sign_in():
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "/login"


def test_liveness_needs_nothing():
    assert client.get("/healthz").json() == {"status": "alive"}


# ---------- staff: orders needing attention ----------

def test_customer_cannot_see_orders_needing_attention():
    response = client.get("/staff/orders-needing-attention", headers=ALICE)
    assert response.status_code == 403
    assert_error_shape(response, "FORBIDDEN")


def test_staff_see_orders_needing_attention():
    response = client.get("/staff/orders-needing-attention", headers=STAFF)
    assert response.status_code == 200
    assert isinstance(response.json()["orders"], list)


def test_customer_cannot_see_or_move_the_pickup_queue():
    assert client.get("/staff/orders", headers=ALICE).status_code == 403
    response = client.post("/staff/orders/ord_1/advance", headers=ALICE)
    assert response.status_code == 403
    assert_error_shape(response, "FORBIDDEN")


def test_staff_advancing_an_unknown_order_gives_404():
    response = client.post("/staff/orders/ord_missing/advance", headers=STAFF)
    assert response.status_code == 404
    assert_error_shape(response, "ORDER_NOT_FOUND")


def test_scheduled_gifts_need_a_time_zone():
    response = client.post("/items/combo-hero-set/bonus-gifts", headers=STAFF,
                           json={"quantity": 3, "releaseAt": "2026-12-01T14:00:00"})
    assert response.status_code == 400
    assert_error_shape(response, "VALIDATION_ERROR")


# ---------- combo choices ----------

def test_a_release_time_near_year_1_gives_400_not_500():
    # Such a time could be stored but not read back in every time zone.
    for path in ("/items/burger-hero/batches", "/items/combo-hero-set/bonus-gifts"):
        response = client.post(path, json={"releaseAt": "0001-01-01T00:00:00+05:00",
                                           "quantity": 1}, headers=STAFF)
        assert response.status_code == 400
        assert_error_shape(response, "VALIDATION_ERROR")


def test_an_invalid_choice_gives_422():
    # Reaches the database: the menu decides which choices exist.
    response = client.post("/orders", headers={**ALICE, "Idempotency-Key": secrets.token_hex(8)},
                           json={"lines": [{"itemId": "combo-hero-set", "qty": 1,
                                            "choices": {"drink": "fries"}}]})
    assert response.status_code == 422
    assert_error_shape(response, "INVALID_CHOICE")


def test_a_choice_must_look_like_an_id():
    response = client.post("/orders", headers={**ALICE, "Idempotency-Key": "k"},
                           json={"lines": [{"itemId": "combo-hero-set", "qty": 1,
                                            "choices": {"drink": "a b"}}]})
    assert response.status_code == 400


# ---------- order rules ----------

def test_customers_cannot_change_order_rules():
    assert client.post("/order-rules", headers=ALICE,
                       json={"category": "drink", "minQty": 1}).status_code == 403
    assert client.get("/order-rules", headers=ALICE).status_code == 403


def test_order_breaking_a_rule_gives_422():
    # Reaches the database: adds a rule, orders fries only, removes the rule.
    rule = client.post("/order-rules", headers=STAFF, json={"category": "drink", "minQty": 1})
    assert rule.status_code == 201
    try:
        response = client.post("/orders", headers={**ALICE, "Idempotency-Key": secrets.token_hex(8)},
                               json={"lines": [{"itemId": "fries", "qty": 1}]})
        assert response.status_code == 422
        assert_error_shape(response, "ORDER_RULE_VIOLATION")
        assert response.json()["error"]["message"] == "Each order needs at least 1 drink."
    finally:
        client.delete(f"/order-rules/{rule.json()['ruleId']}", headers=STAFF)


# ---------- the gift waitlist ----------

def test_staff_cannot_use_the_gift_waitlist():
    assert client.get("/waitlist", headers=STAFF).status_code == 403
    assert client.delete("/waitlist/1", headers=STAFF).status_code == 403


def test_waitlist_entry_id_must_be_a_number():
    response = client.delete("/waitlist/abc", headers=ALICE)
    assert response.status_code == 400
    assert_error_shape(response, "VALIDATION_ERROR")


def test_waiting_for_a_gift_on_a_single_item_gives_422():
    # Reaches the database (reads the menu); refused by the domain rule.
    response = client.post("/orders", headers={**ALICE, "Idempotency-Key": secrets.token_hex(8)},
                           json={"lines": [{"itemId": "fries", "qty": 1, "waitForGift": True}]})
    assert response.status_code == 422
    assert_error_shape(response, "WAITLIST_NOT_ALLOWED")


def test_leaving_an_entry_that_is_not_yours_gives_404():
    response = client.delete("/waitlist/999999999", headers=ALICE)
    assert response.status_code == 404
    assert_error_shape(response, "WAITLIST_ENTRY_NOT_FOUND")


# ---------- correlation id ----------

# ---------- staff: bonus gifts ----------

def new_gift_body(**extra):
    return {"id": f"gift-{secrets.token_hex(4)}", "name": "Cape", "quantity": 2, **extra}


def test_customers_cannot_see_or_add_gifts():
    assert client.get("/gifts", headers=ALICE).status_code == 403
    response = client.post("/gifts", json=new_gift_body(), headers=ALICE)
    assert response.status_code == 403
    assert_error_shape(response, "FORBIDDEN")


def test_staff_add_a_gift_then_the_same_id_gives_409():
    body = new_gift_body()
    response = client.post("/gifts", json=body, headers=STAFF)
    assert response.status_code == 201
    assert (response.json()["giftId"], response.json()["remaining"]) == (body["id"], 2)
    again = client.post("/gifts", json=body, headers=STAFF)
    assert again.status_code == 409
    assert_error_shape(again, "GIFT_ID_TAKEN")


def test_stock_for_an_unknown_gift_gives_404():
    response = client.post("/gifts/gift-nope/stock", json={"quantity": 1}, headers=STAFF)
    assert response.status_code == 404
    assert_error_shape(response, "GIFT_NOT_FOUND")


def test_a_combo_with_two_gifts_links_them_and_the_old_route_gives_422():
    first = client.post("/gifts", json=new_gift_body(), headers=STAFF).json()["giftId"]
    second = client.post("/gifts", json=new_gift_body(quantity=0), headers=STAFF).json()["giftId"]
    body = {**new_combo_body(), "gifts": [{"giftId": first, "qty": 1}, {"giftId": second, "qty": 1}]}
    del body["bonusGifts"]
    response = client.post("/items", json=body, headers=STAFF)
    assert response.status_code == 201
    entry = response.json()
    assert [g["giftId"] for g in entry["gifts"]] == sorted([first, second])
    assert (entry["bonusRemaining"], entry["bonusAvailable"]) == (0, False)  # the second ran out
    old = client.post(f"/items/{body['id']}/bonus-gifts", json={"quantity": 1}, headers=STAFF)
    assert old.status_code == 422
    assert_error_shape(old, "COMBO_GIFT_AMBIGUOUS")


def test_linking_a_gift_that_does_not_exist_gives_422():
    body = {**new_combo_body(), "gifts": [{"giftId": "gift-nope", "qty": 1}]}
    del body["bonusGifts"]
    response = client.post("/items", json=body, headers=STAFF)
    assert response.status_code == 422
    assert_error_shape(response, "INVALID_ITEM")


# ---------- staff: hiding items and editing combos ----------

def new_single(headers=STAFF):
    body = {"id": f"tea_{secrets.token_hex(4)}", "name": "Tea", "kind": "single",
            "price": "3.00", "limited": False}
    client.post("/items", json=body, headers=headers)
    return body["id"]


def test_customers_cannot_hide_or_edit():
    assert client.patch("/items/fries", json={"hidden": True}, headers=ALICE).status_code == 403
    response = client.post("/items/combo-hero-set/replace", json=new_combo_body(), headers=ALICE)
    assert response.status_code == 403
    assert_error_shape(response, "FORBIDDEN")


def test_hiding_an_unknown_item_gives_404():
    response = client.patch("/items/nope-404", json={"hidden": True}, headers=STAFF)
    assert response.status_code == 404
    assert_error_shape(response, "ITEM_NOT_FOUND")


def test_a_hidden_item_is_off_the_menu_and_ordering_it_gives_422():
    tea = new_single()
    hidden = client.patch(f"/items/{tea}", json={"hidden": True}, headers=STAFF)
    assert (hidden.status_code, hidden.json()["hidden"], hidden.json()["usedByCombos"]) ==         (200, True, [])
    public = [i["id"] for i in client.get("/menu").json()["items"]]
    as_customer = [i["id"] for i in client.get("/menu?includeHidden=true",
                                               headers=ALICE).json()["items"]]
    as_staff = [i["id"] for i in client.get("/menu?includeHidden=true",
                                            headers=STAFF).json()["items"]]
    assert tea not in public and tea not in as_customer and tea in as_staff
    response = client.post("/orders", json={"lines": [{"itemId": tea, "qty": 1}]},
                           headers={**ALICE, "Idempotency-Key": secrets.token_hex(8)})
    assert response.status_code == 422
    assert_error_shape(response, "ITEM_HIDDEN")


def test_editing_a_combo_gives_201_then_the_old_one_is_hidden():
    old = new_combo_body()
    client.post("/items", json=old, headers=STAFF)
    tea = new_single()
    new = {**new_combo_body(), "components": [{"itemId": "drink-blue-soda", "qty": 1}],
           "slots": [{"slot": "drink", "default": "drink-blue-soda", "options": [tea]}]}
    response = client.post(f"/items/{old['id']}/replace", json=new, headers=STAFF)
    assert response.status_code == 201
    assert response.json()["choices"][0]["optionNames"] == ["Blue Soda", "Tea"]
    again = client.post(f"/items/{old['id']}/replace", json=new_combo_body(), headers=STAFF)
    assert again.status_code == 422
    assert_error_shape(again, "ITEM_HIDDEN")


def test_editing_into_a_taken_id_gives_409_and_changes_nothing():
    old = new_combo_body()
    client.post("/items", json=old, headers=STAFF)
    response = client.post(f"/items/{old['id']}/replace",
                           json={**new_combo_body(), "id": "combo-snack-set"}, headers=STAFF)
    assert response.status_code == 409
    assert_error_shape(response, "ITEM_ID_TAKEN")
    menu = [i["id"] for i in client.get("/menu").json()["items"]]
    assert old["id"] in menu


def test_editing_what_is_not_a_combo_gives_404_or_422():
    missing = client.post("/items/nope-404/replace", json=new_combo_body(), headers=STAFF)
    assert missing.status_code == 404
    assert_error_shape(missing, "ITEM_NOT_FOUND")
    single = client.post("/items/fries/replace", json=new_combo_body(), headers=STAFF)
    assert single.status_code == 422
    assert_error_shape(single, "NOT_A_COMBO")


def test_a_choice_with_a_hidden_option_gives_422():
    tea = new_single()
    client.patch(f"/items/{tea}", json={"hidden": True}, headers=STAFF)
    body = {**new_combo_body(), "components": [{"itemId": "drink-blue-soda", "qty": 1}],
            "slots": [{"slot": "drink", "default": "drink-blue-soda", "options": [tea]}]}
    response = client.post("/items", json=body, headers=STAFF)
    assert response.status_code == 422
    assert_error_shape(response, "INVALID_ITEM")


def test_every_response_carries_a_request_id():
    assert client.get("/healthz").headers["X-Request-ID"].startswith("req_")


def test_a_sensible_request_id_is_kept_and_anything_else_replaced():
    kept = client.get("/healthz", headers={"X-Request-ID": "my-trace_1"})
    replaced = client.get("/healthz", headers={"X-Request-ID": "x" * 65})
    assert kept.headers["X-Request-ID"] == "my-trace_1"
    assert replaced.headers["X-Request-ID"].startswith("req_")


def test_the_charge_carries_the_id_of_the_request_that_placed_the_order(capsys):
    # This one reaches the database: the order goes to whoever registers here.
    token = client.post("/auth/register", json={"username": new_username(),
                                                "password": "long-enough"}).json()
    response = client.post("/orders", json={"lines": [{"itemId": "fries", "qty": 1}]},
                           headers={"Authorization": f"Bearer {token['accessToken']}",
                                    "Idempotency-Key": secrets.token_hex(8),
                                    "X-Request-ID": "trace-me-1"})
    order_id = response.json()["orderId"]
    with engine.connect() as conn:
        saved = conn.execute(text("SELECT correlation_id FROM outbox WHERE order_id = :o"),
                             {"o": order_id}).scalar()
    assert saved == "trace-me-1"
    lines = [json.loads(l) for l in capsys.readouterr().out.splitlines() if l.startswith("{")]
    events = {l["event"] for l in lines if l["correlation_id"] == "trace-me-1"}
    assert {"order.placed", "request"} <= events
