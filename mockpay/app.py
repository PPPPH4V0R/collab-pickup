# MockPay: a stand-in for a payment provider we do NOT own.
# It is a separate process on its own port with its own storage (plain
# dictionaries in memory). Collab Pickup cannot lock its data or join its
# transactions; it can only call it over HTTP, and the call can fail.
#
# Like a real provider it honours an Idempotency-Key: the same key always
# means the same charge (or refund), so a caller may safely retry.
#
# Failures are forced per request by the caller, with demo headers, so
# each branch can be shown on purpose. The service itself keeps no switch:
#   X-Demo-Fail: decline      a new charge is declined (402)
#   X-Demo-Fail: timeout      the charge IS made, but the answer comes after
#                             10 s, longer than any caller waits: the caller
#                             cannot tell whether it was charged
#   X-Demo-Fail: refund       the refund fails (503)
#   X-Demo-Fail: unavailable  any call fails with 503, as if MockPay were
#                             down (the one value we added)
#   X-Demo-Slow: <seconds>    wait this long before handling any call,
#                             lookups included
# Collab Pickup's own code never sends these headers; only the demo does.
#
# Run: uvicorn mockpay.app:app --host 127.0.0.1 --port 4000
import json
import time
import uuid
from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse

app = FastAPI(title="MockPay")
CHARGES = {}      # idempotency key -> charge
REFUNDS = {}      # idempotency key -> refund


def log(event, **fields):
    """One JSON line per event, carrying the caller's X-Request-ID."""
    print(json.dumps({"ts": round(time.time(), 3), "service": "mockpay",
                      "event": event, **fields}), flush=True)


def answer(status, body):
    return JSONResponse(body, status_code=status)


def unavailable(fail, slow):
    """Apply X-Demo-Slow, then say whether to answer 503 (X-Demo-Fail: unavailable)."""
    if slow:
        time.sleep(slow)
    return fail == "unavailable"


# ---------- charges ----------

@app.post("/charges")
def create_charge(body: dict, idempotency_key: str | None = Header(default=None),
                  x_request_id: str | None = Header(default=None),
                  x_demo_fail: str | None = Header(default=None),
                  x_demo_slow: float = Header(default=0)):
    if not idempotency_key:
        return answer(422, {"error": "idempotency_key_required"})
    if unavailable(x_demo_fail, x_demo_slow):
        log("unavailable", path="/charges", key=idempotency_key, correlation_id=x_request_id)
        return answer(503, {"error": "service_unavailable"})

    if idempotency_key in CHARGES:                  # a retry: same key, same charge
        log("charge.replayed", key=idempotency_key, correlation_id=x_request_id)
        return answer(200, CHARGES[idempotency_key])

    if x_demo_fail == "decline":
        log("charge.declined", key=idempotency_key, correlation_id=x_request_id)
        return answer(402, {"error": "card_declined"})

    charge = {"id": f"ch_{uuid.uuid4().hex[:10]}", "amount": body.get("amount"),
              "currency": body.get("currency"), "status": "succeeded"}
    CHARGES[idempotency_key] = charge
    log("charge.created", key=idempotency_key, charge_id=charge["id"],
        amount=charge["amount"], correlation_id=x_request_id)
    if x_demo_fail == "timeout":
        time.sleep(10)          # the charge is made, but the answer is too late
    return answer(201, charge)


@app.get("/charges/{key}")
def get_charge(key: str, x_request_id: str | None = Header(default=None),
               x_demo_fail: str | None = Header(default=None),
               x_demo_slow: float = Header(default=0)):
    """How a caller whose request timed out finds out what happened."""
    if unavailable(x_demo_fail, x_demo_slow):
        log("unavailable", path="/charges/{key}", key=key, correlation_id=x_request_id)
        return answer(503, {"error": "service_unavailable"})
    log("charge.looked_up", key=key, found=key in CHARGES, correlation_id=x_request_id)
    if key not in CHARGES:
        return answer(404, {"error": "not_found"})
    return answer(200, CHARGES[key])


# ---------- refunds ----------

@app.post("/refunds")
def create_refund(body: dict, idempotency_key: str | None = Header(default=None),
                  x_request_id: str | None = Header(default=None),
                  x_demo_fail: str | None = Header(default=None),
                  x_demo_slow: float = Header(default=0)):
    if not idempotency_key:
        return answer(422, {"error": "idempotency_key_required"})
    if unavailable(x_demo_fail, x_demo_slow):
        log("unavailable", path="/refunds", key=idempotency_key, correlation_id=x_request_id)
        return answer(503, {"error": "service_unavailable"})

    if idempotency_key in REFUNDS:
        log("refund.replayed", key=idempotency_key, correlation_id=x_request_id)
        return answer(200, REFUNDS[idempotency_key])

    if x_demo_fail == "refund":
        log("refund.failed", key=idempotency_key, correlation_id=x_request_id)
        return answer(503, {"error": "refund_failed"})

    refund = {"id": f"rf_{uuid.uuid4().hex[:10]}", "chargeId": body.get("chargeId"),
              "amount": body.get("amount"), "status": "refunded"}
    REFUNDS[idempotency_key] = refund
    log("refund.created", key=idempotency_key, refund_id=refund["id"],
        charge_id=refund["chargeId"], correlation_id=x_request_id)
    return answer(201, refund)
