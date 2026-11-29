-- Expand-only migration: new columns (with defaults or nullable) and new
-- tables; nothing existing is renamed or removed, so code written for 005
-- keeps working.

-- 1. Combo choices. A combo component can sit in a named slot (e.g. the
--    "drink" slot of the Hero Set); the row in combo_components is the
--    slot's default item, combo_options lists the other items allowed there.
--    A component without a slot is fixed, as before.
ALTER TABLE combo_components ADD COLUMN slot TEXT;

CREATE TABLE combo_options (
    combo_id TEXT NOT NULL REFERENCES items(id),
    slot     TEXT NOT NULL,
    item_id  TEXT NOT NULL REFERENCES items(id),
    PRIMARY KEY (combo_id, slot, item_id)
);

-- What the customer chose for a combo line, e.g. {"drink": "drink-lemonade"}.
-- NULL = the defaults, exactly as before choices existed.
ALTER TABLE order_lines ADD COLUMN choices JSONB;

-- 2. Order rules. Every item has a category; a rule asks for at least
--    min_qty units of one category in each order (counted after combos are
--    expanded into their items).
ALTER TABLE items ADD COLUMN category TEXT NOT NULL DEFAULT 'other'
    CHECK (category IN ('food', 'drink', 'other'));

CREATE TABLE order_rules (
    id       BIGSERIAL PRIMARY KEY,
    category TEXT NOT NULL CHECK (category IN ('food', 'drink', 'other')),
    min_qty  INTEGER NOT NULL CHECK (min_qty > 0),
    active   BOOLEAN NOT NULL DEFAULT true
);
