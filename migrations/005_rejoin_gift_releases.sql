-- 1. Customers may join a waitlist again after leaving it, claiming their
--    unit, or letting the hold lapse. Only an OPEN entry (WAITING or
--    OFFERED) has to be unique per customer and item.
--
-- This is the one migration that removes something: the "contract" step of
-- expand-contract (course §6.4). The new, narrower guarantee is created
-- first, and only then is the old constraint dropped, so at every moment
-- some constraint stops a customer from holding two open entries for one
-- item. Code written for 004 keeps working: it only ever inserts open
-- entries, which the new index still keeps unique.
CREATE UNIQUE INDEX waitlist_one_open_entry
    ON waitlist_entries (item_id, user_id)
    WHERE status IN ('WAITING', 'OFFERED');

ALTER TABLE waitlist_entries DROP CONSTRAINT waitlist_entries_item_id_user_id_key;

-- 2. Bonus gifts can be scheduled: staff add a batch of gifts that the
--    payment worker releases at release_at (released_at = when it did).
CREATE TABLE bonus_gift_releases (
    id          BIGSERIAL PRIMARY KEY,
    combo_id    TEXT NOT NULL REFERENCES bonus_gifts(combo_id),
    release_at  TIMESTAMPTZ NOT NULL,
    quantity    INTEGER NOT NULL CHECK (quantity > 0),
    released_at TIMESTAMPTZ                      -- NULL = not released yet
);

-- The worker only ever looks for releases that are still to come.
CREATE INDEX bonus_gift_releases_due ON bonus_gift_releases (release_at)
    WHERE released_at IS NULL;
