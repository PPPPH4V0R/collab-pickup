-- Expand-only migration for the payment worker: new columns with defaults,
-- nothing existing is renamed or removed, so code written for 001/002
-- keeps working. Order statuses are TEXT, so the new ones (PAID, FAILED,
-- EXPIRED, REFUNDED) need no schema change.

-- Each outbox entry is retried until it is DONE, SKIPPED (a charge not sent
-- because the order had ended) or has FAILED for good.
ALTER TABLE outbox
    ADD COLUMN status          TEXT NOT NULL DEFAULT 'PENDING',   -- PENDING | DONE | FAILED | SKIPPED
    ADD COLUMN attempts        INTEGER NOT NULL DEFAULT 0,        -- failed tries so far
    ADD COLUMN next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    ADD COLUMN last_error      TEXT,
    ADD COLUMN correlation_id  TEXT;                              -- the request that created it

-- The worker only ever looks for pending entries that are due.
CREATE INDEX outbox_due ON outbox (next_attempt_at) WHERE status = 'PENDING';

-- The payment provider's id for the charge, and whether a person has to
-- step in (the automatic refund failed for good).
ALTER TABLE orders
    ADD COLUMN charge_id       TEXT,
    ADD COLUMN needs_attention BOOLEAN NOT NULL DEFAULT false;
