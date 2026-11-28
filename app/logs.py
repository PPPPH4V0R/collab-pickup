# Structured logs: one JSON object per line, each carrying the correlation
# id of the request it belongs to, so one order can be followed from the
# API, through the outbox, to the worker and the payment provider.
#
# The id sits in a ContextVar: it is set once (by the HTTP middleware, or
# by the worker for each outbox entry) and every function called after that
# can read it, without passing it around as a parameter.
# Never log passwords, tokens or the database URL.
import contextvars
import json
import time
import uuid

correlation_id = contextvars.ContextVar("correlation_id", default=None)
enabled = True        # a script that prints its own report (race.py) turns logs off


def new_correlation_id():
    return f"req_{uuid.uuid4().hex[:12]}"


def log(event, level="info", **fields):
    if not enabled:
        return
    record = {"ts": round(time.time(), 3), "level": level, "event": event,
              "correlation_id": correlation_id.get(), **fields}
    print(json.dumps(record, default=str), flush=True)
