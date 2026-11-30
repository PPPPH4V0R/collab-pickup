-- Items can be hidden instead of deleted (orders, batches and combos refer
-- to them, so they are never removed). A hidden item is off the public menu
-- and cannot be ordered on its own; a combo that contains it keeps selling.
-- Editing a combo makes a new combo and hides the old one, so old orders
-- keep pointing at the combo they were placed for.
-- Expand only: a new column with a default; nothing existing changes.
ALTER TABLE items ADD COLUMN hidden BOOLEAN NOT NULL DEFAULT false;
