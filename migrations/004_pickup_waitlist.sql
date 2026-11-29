-- Expand-only migration for the pickup flow and the waitlist: new columns
-- only; nothing existing is renamed or removed. The new order statuses
-- (PREPARING, READY, PICKED_UP) and waitlist statuses (OFFERED, CLAIMED,
-- LAPSED, LEFT) are TEXT values and need no schema change.

-- When the order should be ready for pickup (placed + preparation time).
-- Orders placed before this migration get the same estimate.
ALTER TABLE orders ADD COLUMN ready_estimate TIMESTAMPTZ;
UPDATE orders SET ready_estimate = created_at + interval '15 minutes';
ALTER TABLE orders ALTER COLUMN ready_estimate SET NOT NULL;

-- A unit that came back is held for the first person waiting:
-- which batch it belongs to, and until when it is held for them.
ALTER TABLE waitlist_entries
    ADD COLUMN batch_id         TEXT REFERENCES batches(id),
    ADD COLUMN offer_expires_at TIMESTAMPTZ;
