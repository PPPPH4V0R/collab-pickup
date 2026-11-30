# Wiring: build the layers, create the FastAPI app, turn every error into
# the one error shape of the contract, add the health checks and serve
# the web pages (customer and staff sign-in, customer site, checkout, staff site).
# Run: uvicorn app.main:app --host 127.0.0.1 --port 8000
import re
import time
from pathlib import Path
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from app import api
from app.auth import AuthError
from app.config import settings
from app.domain import DomainError
from app.logs import correlation_id, log, new_correlation_id
from app.postgres_repository import PostgresRepository, make_engine
from app.service import OrderService, error_body

repo = PostgresRepository(make_engine(settings.database_url))   # the one place that picks the storage
api.service = OrderService(repo)

# The error catalog is part of the contract: each code, its status, and
# whether the same request may be retried.
DESCRIPTION = """
Pickup ordering for limited collab items, combos and bonus gifts.

Every error has the shape `{"error": {"code", "message", "details"}}`.

| Code | Status | Meaning | Retry? | What the client should do |
|---|---|---|---|---|
| `VALIDATION_ERROR` | 400 | The request does not match the schema (bad JSON, missing field or header, qty out of range) | No | Fix the request |
| `UNAUTHENTICATED` | 401 | No bearer token | After login | Log in, then send it with the token |
| `INVALID_TOKEN` | 401 | Token forged, tampered, expired, or for another audience | After login | Log in again for a new token |
| `INVALID_CREDENTIALS` | 401 | Wrong username or password | No | Ask the user again |
| `FORBIDDEN` | 403 | Your role may not do this | No | Use an account with the right role |
| `ORDER_NOT_FOUND` | 404 | No such order among yours | No | Check the order id |
| `ITEM_NOT_FOUND` | 404 | No such item | No | Check the item id |
| `HTTP_ERROR` | 404/405 | Unknown URL or wrong method | No | Check the URL and method |
| `SOLD_OUT` | 409 | Not enough units on sale now | No, not with the same key (it replays SOLD_OUT) | Order later with a NEW Idempotency-Key, e.g. when a batch opens |
| `ORDER_NOT_CANCELLABLE` | 409 | The order is being prepared or has already ended | No | Nothing to do |
| `WAITLIST_ENTRY_NOT_FOUND` | 404 | No such gift waitlist entry among yours | No | Check the entry id |
| `WAITLIST_NOT_ALLOWED` | 422 | `waitForGift` on a line that is not a combo | No | Remove it and use a NEW key |
| `ORDER_NOT_ADVANCEABLE` | 409 | Staff: the order has no next pickup step (not paid, or already picked up) | No | Refresh the order queue |
| `INVALID_TRANSITION` | 409 | The order or waitlist entry changed state at the same moment, so this change no longer applies | No | Read it again; the new state shows what happened |
| `USERNAME_TAKEN` | 409 | Someone already registered this username | No | Register with another username |
| `ITEM_ID_TAKEN` | 409 | A menu item with this id already exists | No | Choose another id |
| `PER_ORDER_LIMIT` | 422 | More units of an item than one order may take | No | Lower the quantity and use a NEW key |
| `UNKNOWN_ITEM` | 422 | An order line names an item not on the menu | No | Fix the line and use a NEW key |
| `IDEMPOTENCY_KEY_REUSED` | 422 | This key was already used with a different request | No | Use a NEW key for a new request |
| `BATCH_NOT_ALLOWED` | 422 | Batches only exist for limited single items | No | Pick a limited single item |
| `INVALID_ITEM` | 422 | The new item breaks a menu rule; `details.reason` says which | No | Fix the item as the reason says |
| `ORDER_RULE_VIOLATION` | 422 | The order breaks a shop rule, e.g. "Each order needs at least 1 drink." | No, not with the same key | Add what the message asks for and use a NEW key |
| `ORDER_RULE_NOT_FOUND` | 404 | Staff: no such active order rule | No | Refresh the list of rules |
| `INVALID_CHOICE` | 422 | An order line chooses an item that its combo does not offer in that slot | No | Pick one of the slot's options from the menu and use a NEW key |
| `ITEM_HIDDEN` | 422 | The item is hidden from the menu: it cannot be ordered on its own (inside a combo it still can), and a hidden combo cannot be ordered or edited | No: new key | Refresh the menu |
| `NOT_A_COMBO` | 422 | Bonus gifts can only be added to a combo | No | Pick a combo |
| `GIFT_NOT_FOUND` | 404 | Staff: no such bonus gift | No | Check the gift id |
| `GIFT_ID_TAKEN` | 409 | Staff: a gift with this id already exists | No | Choose another id |
| `COMBO_GIFT_AMBIGUOUS` | 422 | Staff: adding gifts through a combo needs a combo with exactly one gift | No | Add stock to the gift itself: `POST /gifts/{id}/stock` |
| `INTERNAL_ERROR` | 500 | Unexpected failure on our side | Yes, with the SAME Idempotency-Key | Retry later: an order is saved together with its key, so the retry either replays it or places it once |

`POST /orders` needs an `Idempotency-Key`. Resending the same key with the same body
returns the original answer with the header `Idempotency-Replayed: true`.
GET requests and `POST /orders/{id}/cancel` can always be retried safely.

A new order is `PENDING_PAYMENT`; payment happens in the background, and the order then
becomes `PAID`, `FAILED` (declined) or `EXPIRED` (unpaid after `paymentDueBy`). A cancelled
order is `CANCELLED`; if it had been paid it becomes `REFUNDED` once the money is back.
Staff then move a paid order through `PREPARING`, `READY` and `PICKED_UP`, one step at a
time; from `PREPARING` on it can no longer be cancelled.

Every response carries an `X-Request-ID` header. Send your own (letters, digits, `-`, `_`,
at most 64) to find your request in our logs; otherwise one is made for you.
"""

app = FastAPI(title="Collab Pickup API", version="0.1.0", description=DESCRIPTION)
app.include_router(api.router)


# ---------- one error shape for every failure ----------

@app.exception_handler(DomainError)
@app.exception_handler(AuthError)
def rule_error(request, exc):
    return api.error_response(exc.code, exc.message, exc.details)


@app.exception_handler(RequestValidationError)
def invalid_input(request, exc):
    fields = [{"field": ".".join(str(p) for p in e["loc"]), "message": e["msg"]}
              for e in exc.errors()]
    return api.error_response("VALIDATION_ERROR", "The request is not valid.", {"errors": fields})


@app.exception_handler(HTTPException)
def http_error(request, exc):
    # e.g. an unknown URL (404) or a wrong method (405)
    return JSONResponse({"error": error_body("HTTP_ERROR", str(exc.detail))},
                        status_code=exc.status_code)


@app.exception_handler(Exception)
def unexpected_error(request, exc):
    # Never send a stack trace to the caller; the log keeps what happened.
    log("error", level="error", method=request.method, path=request.url.path,
        error=repr(exc))
    return JSONResponse({"error": error_body("INTERNAL_ERROR", "Something went wrong.")},
                        status_code=500)


# ---------- correlation id: one per request, in every log line ----------

REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


@app.middleware("http")
async def correlate(request, call_next):
    """Take the caller's X-Request-ID (if it is a sensible id) or make one,
    keep it for every log line of this request, and send it back."""
    given = request.headers.get("X-Request-ID", "")
    correlation_id.set(given if REQUEST_ID.match(given) else new_correlation_id())
    start = time.perf_counter()
    response = await call_next(request)
    log("request", method=request.method, path=request.url.path,
        status=response.status_code, ms=round((time.perf_counter() - start) * 1000, 1))
    response.headers["X-Request-ID"] = correlation_id.get()
    return response


# ---------- health checks ----------

@app.get("/healthz", tags=["health"])
def liveness():
    """Is the process alive? Checks nothing external on purpose."""
    return {"status": "alive"}


@app.get("/readyz", tags=["health"], responses={503: {"description": "Database unreachable"}})
def readiness():
    """Can we serve requests right now? Needs the database."""
    try:
        with repo.unit_of_work() as uow:
            uow.ping()
    except Exception:
        return JSONResponse({"status": "db_unreachable"}, status_code=503)
    return {"status": "ready"}


# ---------- web pages: customer site and staff site ----------
# Plain HTML clients of the API; not part of the contract.

STATIC = Path(__file__).resolve().parent.parent / "static"
PAGES = {"/login", "/staff/login", "/customer", "/checkout", "/staff"}


@app.middleware("http")
async def no_store_for_pages(request, call_next):
    """Browsers must not keep old copies of the pages and their CSS/JS, or a
    restarted service can show yesterday's page. The API is not affected."""
    response = await call_next(request)
    path = request.url.path
    if path in PAGES or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    return response
app.mount("/static", StaticFiles(directory=STATIC), name="static")   # style.css and the pages' JS


@app.get("/", include_in_schema=False)
def home():
    return RedirectResponse("/login")


@app.get("/login", include_in_schema=False)
def login_page():
    return FileResponse(STATIC / "login.html")


@app.get("/customer", include_in_schema=False)
def customer_page():
    return FileResponse(STATIC / "customer.html")


@app.get("/checkout", include_in_schema=False)
def checkout_page():
    return FileResponse(STATIC / "checkout.html")


@app.get("/staff", include_in_schema=False)
def staff_page():
    return FileResponse(STATIC / "staff.html")


@app.get("/staff/login", include_in_schema=False)
def staff_login_page():
    return FileResponse(STATIC / "staff-login.html")
