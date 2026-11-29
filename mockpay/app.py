# MockPay: a stand-in for a payment provider we do NOT own.
# It is a separate process on its own port with its own storage (plain
# dictionaries in memory). Collab Pickup cannot lock its data or join its
# transactions; it can only call it over HTTP, and the call can fail.
#
# Like a real provider it honours an Idempotency-Key: the same key always
# means the same charge (or refund), so a caller may safely retry.
#
# Failures are switched on here, on the provider, never in Collab Pickup:
#   POST /admin/mode {"mode": "..."}
#   ok          every call succeeds
#   decline     charges are declined (402)
#   slow        every call takes 1.5 s, then succeeds
#   timeout     the charge is made, but the answer comes after 10 s
#               (longer than the caller waits): the caller cannot tell
#               whether it was charged
#   timeout_all like timeout, and every other charge call (a repeat, a
#               lookup) is just as slow: the caller cannot even find out
#   down        every call fails with 503
#   refund_fail refunds fail with 503; charges still succeed
#
# Run: uvicorn mockpay.app:app --host 127.0.0.1 --port 4000
import json
import time
import uuid
from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

app = FastAPI(title="MockPay")
MODES = {"ok", "decline", "slow", "timeout", "timeout_all", "down", "refund_fail"}
state = {"mode": "ok"}
CHARGES = {}      # idempotency key -> charge
REFUNDS = {}      # idempotency key -> refund


def log(event, **fields):
    """One JSON line per event, carrying the caller's X-Request-ID."""
    print(json.dumps({"ts": round(time.time(), 3), "service": "mockpay",
                      "event": event, **fields}), flush=True)


def answer(status, body):
    return JSONResponse(body, status_code=status)


@app.middleware("http")
async def down_mode(request: Request, call_next):
    """In 'down' mode everything but the admin switch answers 503."""
    if state["mode"] == "down" and not request.url.path.startswith("/admin"):
        log("unavailable", path=request.url.path,
            correlation_id=request.headers.get("X-Request-ID"))
        return answer(503, {"error": "service_unavailable"})
    return await call_next(request)


# ---------- charges ----------

@app.post("/charges")
def create_charge(body: dict, idempotency_key: str = Header(),
                  x_request_id: str | None = Header(default=None)):
    if idempotency_key in CHARGES:                  # a retry: same key, same charge
        log("charge.replayed", key=idempotency_key, correlation_id=x_request_id)
        if state["mode"] == "timeout_all":
            time.sleep(10)
        return answer(200, CHARGES[idempotency_key])

    mode = state["mode"]
    if mode == "slow":
        time.sleep(1.5)
    if mode == "decline":
        log("charge.declined", key=idempotency_key, correlation_id=x_request_id)
        return answer(402, {"error": "card_declined"})

    charge = {"id": f"ch_{uuid.uuid4().hex[:10]}", "amount": body.get("amount"),
              "currency": body.get("currency"), "status": "succeeded"}
    CHARGES[idempotency_key] = charge
    log("charge.created", key=idempotency_key, charge_id=charge["id"],
        amount=charge["amount"], correlation_id=x_request_id)
    if mode in ("timeout", "timeout_all"):
        time.sleep(10)          # the charge is made, but the answer is too late
    return answer(201, charge)


@app.get("/charges/{key}")
def get_charge(key: str, x_request_id: str | None = Header(default=None)):
    """How a caller whose request timed out finds out what happened."""
    log("charge.looked_up", key=key, found=key in CHARGES, correlation_id=x_request_id)
    if state["mode"] == "timeout_all":
        time.sleep(10)
    if key not in CHARGES:
        return answer(404, {"error": "not_found"})
    return answer(200, CHARGES[key])


# ---------- refunds ----------

@app.post("/refunds")
def create_refund(body: dict, idempotency_key: str = Header(),
                  x_request_id: str | None = Header(default=None)):
    if idempotency_key in REFUNDS:
        log("refund.replayed", key=idempotency_key, correlation_id=x_request_id)
        return answer(200, REFUNDS[idempotency_key])

    mode = state["mode"]
    if mode == "slow":
        time.sleep(1.5)
    if mode == "refund_fail":
        log("refund.failed", key=idempotency_key, correlation_id=x_request_id)
        return answer(503, {"error": "refund_failed"})

    refund = {"id": f"rf_{uuid.uuid4().hex[:10]}", "chargeId": body.get("chargeId"),
              "amount": body.get("amount"), "status": "refunded"}
    REFUNDS[idempotency_key] = refund
    log("refund.created", key=idempotency_key, refund_id=refund["id"],
        charge_id=refund["chargeId"], correlation_id=x_request_id)
    return answer(201, refund)


# ---------- failure switch (for demos) ----------

@app.get("/admin/mode")
def get_mode():
    return state


@app.post("/admin/mode")
def set_mode(body: dict):
    mode = body.get("mode")
    if mode not in MODES:
        return answer(400, {"error": "unknown_mode", "modes": sorted(MODES)})
    state["mode"] = mode
    log("mode.changed", mode=mode)
    return state
