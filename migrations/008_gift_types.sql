-- Bonus gifts become things of their own. A gift has its own stock, its own
-- waitlist and its own restock setting; a combo links one or more gifts,
-- each with a quantity, the way it links its items. Combos that link the
-- same gift share its stock and its waitlist.

-- 1. Expand: the new tables.
CREATE TABLE gifts (
    id                        TEXT PRIMARY KEY,
    name                      TEXT NOT NULL,
    remaining                 INTEGER NOT NULL CHECK (remaining >= 0),
    clear_waitlist_on_restock BOOLEAN NOT NULL DEFAULT false
);

CREATE TABLE combo_gifts (
    combo_id TEXT NOT NULL REFERENCES items(id),
    gift_id  TEXT NOT NULL REFERENCES gifts(id),
    qty      INTEGER NOT NULL CHECK (qty > 0),
    PRIMARY KEY (combo_id, gift_id)
);

-- 2. Move the data. Each combo's gift count becomes a gift of its own,
--    'gift-<combo id>' named '<combo name> gift', with the same stock and
--    restock setting, linked to the combo once.
INSERT INTO gifts (id, name, remaining, clear_waitlist_on_restock)
SELECT 'gift-' || b.combo_id, i.name || ' gift', b.remaining, b.clear_waitlist_on_restock
FROM bonus_gifts b JOIN items i ON i.id = b.combo_id;

INSERT INTO combo_gifts (combo_id, gift_id, qty)
SELECT combo_id, 'gift-' || combo_id, 1 FROM bonus_gifts;

-- Every order_bonuses row is one gift for one combo unit (each was exactly
-- one before), and the waitlist is now per gift.
ALTER TABLE order_bonuses ADD COLUMN gift_id TEXT REFERENCES gifts(id);
UPDATE order_bonuses SET gift_id = 'gift-' || combo_id;
ALTER TABLE order_bonuses ALTER COLUMN gift_id SET NOT NULL;
CREATE INDEX order_bonuses_waiting_gift ON order_bonuses (gift_id, id) WHERE waiting;
DROP INDEX order_bonuses_waiting;

-- Scheduled releases belong to the gift.
ALTER TABLE bonus_gift_releases ADD COLUMN gift_id TEXT REFERENCES gifts(id);
UPDATE bonus_gift_releases SET gift_id = 'gift-' || combo_id;
ALTER TABLE bonus_gift_releases ALTER COLUMN gift_id SET NOT NULL;

-- 3. Contract: the per-combo count is gone. Nothing reads or writes it any
--    more (the code changed in the same commit), so its table goes, with
--    the release column that pointed at it.
ALTER TABLE bonus_gift_releases DROP COLUMN combo_id;
DROP TABLE bonus_gifts;
