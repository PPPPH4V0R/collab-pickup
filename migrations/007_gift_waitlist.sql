-- The waitlist moves from single items to bonus gifts.
--
-- 1. Expand: a combo unit ordered after the combo's gifts ran out can wait
--    for one. The order's own row in order_bonuses is the place in line:
--    included = has a gift; waiting = in line (by id, oldest first).
ALTER TABLE order_bonuses
    ADD COLUMN waiting BOOLEAN NOT NULL DEFAULT false,
    ADD CONSTRAINT order_bonus_gift_or_waiting CHECK (NOT (included AND waiting));

-- The line of a combo, in order.
CREATE INDEX order_bonuses_waiting ON order_bonuses (combo_id, id) WHERE waiting;

-- Staff choose per combo what a restock does to its line: false = the
-- waiting units get the new gifts first; true = the line is cleared and
-- the gifts all go to stock.
ALTER TABLE bonus_gifts
    ADD COLUMN clear_waitlist_on_restock BOOLEAN NOT NULL DEFAULT false;

-- 2. Contract: the waitlist for single items is withdrawn. Its table goes,
--    in the same commit as the code that used it (expand-contract: nothing
--    reads or writes it any more).
DROP TABLE waitlist_entries;
