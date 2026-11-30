# Domain layer: the menu, release batches, bonus gifts, orders, and every
# business rule about them. This module imports no web framework and no
# database code; it works on plain Python objects that the service layer
# loads and saves.
from datetime import timedelta
from decimal import Decimal

# Order statuses. The life of an order:
#   PENDING_PAYMENT -> PAID      the charge went through
#   PENDING_PAYMENT -> FAILED    declined, or the provider could not be reached
#   PENDING_PAYMENT -> EXPIRED   still unpaid when the payment window closed
#   PENDING_PAYMENT -> CANCELLED the customer cancelled
#   PAID            -> CANCELLED the customer cancelled; the money is refunded
#   CANCELLED / EXPIRED / FAILED that still hold a charge -> REFUNDED
# Then staff take a paid order through the kitchen, one step at a time:
#   PAID -> PREPARING -> READY -> PICKED_UP
PENDING_PAYMENT = "PENDING_PAYMENT"
PAID = "PAID"
FAILED = "FAILED"
EXPIRED = "EXPIRED"
CANCELLED = "CANCELLED"
REFUNDED = "REFUNDED"
PREPARING = "PREPARING"
READY = "READY"
PICKED_UP = "PICKED_UP"
ENDED_UNPAID = (CANCELLED, EXPIRED, FAILED)   # the order will not go ahead
NEXT_PICKUP_STEP = {PAID: PREPARING, PREPARING: READY, READY: PICKED_UP}
IN_PROGRESS = tuple(NEXT_PICKUP_STEP)         # paid and not picked up yet: on the staff queue

# Outbox entries: calls to the payment provider that we owe.
CHARGE = "CHARGE"
REFUND = "REFUND"
OUTBOX_PENDING = "PENDING"      # still to be sent (maybe after a failed try)
OUTBOX_DONE = "DONE"
OUTBOX_FAILED = "FAILED"        # given up; the order was dealt with
OUTBOX_SKIPPED = "SKIPPED"      # a charge not sent: the order ended first
CURRENCY = "CAD"
PAYMENT_WINDOW = timedelta(minutes=15)    # how long the customer has to pay
PREP_TIME = timedelta(minutes=15)         # from placing an order to ready for pickup

# Bonus gifts are things of their own (a Gift: stock, waitlist, restock
# setting); a combo links one or more gifts, each with a quantity. Every gift
# a combo unit should get is one Bonus row of the order:
#   included                      it has the gift
#   not included, waiting         it waits in that gift's line (by row id)
#   not included, not waiting     no gift, and not waiting (any more)
# Combos that link the same gift share its stock and its line.


# ---------- errors: each rule violation has a stable, machine-readable code ----------

class DomainError(Exception):
    code = "DOMAIN_ERROR"
    message = "A business rule was violated."

    def __init__(self, **details):
        super().__init__(self.message)
        self.details = details


class UnknownItem(DomainError):
    code = "UNKNOWN_ITEM"
    message = "The order refers to an item that is not on the menu."


class PerOrderLimit(DomainError):
    code = "PER_ORDER_LIMIT"
    message = "The order asks for more units of an item than one order may take."


class SoldOut(DomainError):
    code = "SOLD_OUT"
    message = "Not enough units of an item are on sale right now."


class OrderNotFound(DomainError):
    code = "ORDER_NOT_FOUND"
    message = "No such order."


class ItemNotFound(DomainError):
    code = "ITEM_NOT_FOUND"
    message = "No such item."


class OrderNotCancellable(DomainError):
    code = "ORDER_NOT_CANCELLABLE"
    message = "Only an order that is awaiting payment or paid can be cancelled."


class OrderNotAdvanceable(DomainError):
    code = "ORDER_NOT_ADVANCEABLE"
    message = "This order has no next pickup step (it is not paid, or already picked up)."


class BatchNotAllowed(DomainError):
    code = "BATCH_NOT_ALLOWED"
    message = "Release batches can only be added to limited single items."


class UsernameTaken(DomainError):
    code = "USERNAME_TAKEN"
    message = "This username is already taken."


class InvalidItem(DomainError):
    code = "INVALID_ITEM"
    message = "The new menu item breaks a menu rule (see details.reason)."


class ItemIdTaken(DomainError):
    code = "ITEM_ID_TAKEN"
    message = "An item with this id already exists."


class GiftNotFound(DomainError):
    code = "GIFT_NOT_FOUND"
    message = "No such gift."


class GiftIdTaken(DomainError):
    code = "GIFT_ID_TAKEN"
    message = "A gift with this id already exists."


class ComboGiftAmbiguous(DomainError):
    code = "COMBO_GIFT_AMBIGUOUS"
    message = ("This combo does not have exactly one gift; add stock to the gift itself "
               "(POST /gifts/{id}/stock).")


class NotACombo(DomainError):
    code = "NOT_A_COMBO"
    message = "Bonus gifts belong to combos; this item is not a combo."


class WaitlistNotAllowed(DomainError):
    code = "WAITLIST_NOT_ALLOWED"
    message = "Only a combo line can wait for a bonus gift."


class WaitlistEntryNotFound(DomainError):
    code = "WAITLIST_ENTRY_NOT_FOUND"
    message = "No such waitlist entry among yours."


class OrderRuleViolation(DomainError):
    code = "ORDER_RULE_VIOLATION"
    message = "The order breaks one of the shop's order rules."

    def __init__(self, category, min_qty, counted):
        super().__init__(category=category, minQty=min_qty, counted=counted)
        noun = {"drink": "drink", "food": "food item", "other": "other item"}[category]
        self.message = f"Each order needs at least {min_qty} {noun}{'s' if min_qty > 1 else ''}."


class OrderRuleNotFound(DomainError):
    code = "ORDER_RULE_NOT_FOUND"
    message = "No such order rule."


class ItemHidden(DomainError):
    code = "ITEM_HIDDEN"
    message = "This item is hidden from the menu and cannot be ordered or edited."


class InvalidChoice(DomainError):
    code = "INVALID_CHOICE"
    message = "A choice on an order line is not offered for that item (see details)."


class InvalidTransition(DomainError):
    code = "INVALID_TRANSITION"
    message = "The order cannot make this status change."


# ---------- accounts ----------

def new_customer(user_id, username, password_hash):
    """Anyone may sign up, but only as a customer: staff accounts are
    created by the shop, never through registration."""
    return {"id": user_id, "username": username,
            "password_hash": password_hash, "role": "customer"}


# ---------- the objects ----------

class Item:
    def __init__(self, id, name, kind, price, limited, per_order_limit, components=None,
                 choices=None, category="other", gifts=None, hidden=False):
        self.id, self.name, self.kind = id, name, kind
        self.price = Decimal(price)
        self.limited = limited                     # sold only from release batches?
        self.per_order_limit = per_order_limit     # None = no limit
        self.components = components or {}         # combo only: item_id -> qty
        # Combo only: slot -> the items allowed there, the default first.
        # The default is the component in self.components.
        self.choices = choices or {}
        self.category = category                   # food, drink or other
        self.gifts = gifts or {}                   # combo only: gift_id -> qty per unit
        # Hidden: off the menu and not sold on its own, but still usable
        # inside the combos that contain it. Items are hidden, never deleted:
        # orders, batches and combos refer to them.
        self.hidden = hidden

    @property
    def is_combo(self):
        return self.kind == "combo"

    def parts(self, chosen=None):
        """The single items one unit of this menu entry is made of:
        {item_id: qty}. For a combo, each chosen item replaces the default of
        its slot; a slot that is not chosen keeps its default, so a line
        without choices means exactly what it did before choices existed."""
        chosen = chosen or {}
        if not self.is_combo:
            if chosen:
                raise InvalidChoice(itemId=self.id, choices=chosen)
            return {self.id: 1}
        parts = dict(self.components)
        for slot, pick in chosen.items():
            allowed = self.choices.get(slot)
            if allowed is None or pick not in allowed:
                raise InvalidChoice(itemId=self.id, slot=slot, choice=pick)
            default = allowed[0]
            qty = parts.pop(default)
            parts[pick] = parts.get(pick, 0) + qty
        return parts

    def uses(self, item_id):
        """How this combo uses an item: "slot" (the default or an option of a
        slot, so editing the combo's choices can swap it out), "fixed" (a
        component without a slot), or None."""
        if any(item_id in allowed for allowed in self.choices.values()):
            return "slot"
        return "fixed" if item_id in self.components else None

    def options_for(self, part_id):
        """The items that may stand in for this component: its slot's
        allowed items, or just itself when it has no slot."""
        for allowed in self.choices.values():
            if allowed[0] == part_id:
                return allowed
        return [part_id]


class Batch:
    """Units of one limited item released at one time (contended resource 1)."""
    def __init__(self, id, item_id, release_at, quantity, remaining):
        self.id, self.item_id, self.release_at = id, item_id, release_at
        self.quantity, self.remaining = quantity, remaining


class Gift:
    """A bonus gift (contended resource 2): how many are left, and what a
    restock does to its waitlist (staff choose it per gift)."""
    def __init__(self, id, name, remaining, clear_waitlist_on_restock=False):
        self.id, self.name, self.remaining = id, name, remaining
        self.clear_waitlist_on_restock = clear_waitlist_on_restock


class BonusRelease:
    """Stock for a gift that staff scheduled for later: at release_at the
    worker adds quantity to the gift (released_at = when it did)."""
    def __init__(self, id, gift_id, release_at, quantity, released_at=None):
        self.id, self.gift_id = id, gift_id
        self.release_at, self.quantity, self.released_at = release_at, quantity, released_at


class OrderLine:
    def __init__(self, item_id, qty, unit_price, choices=None):
        self.item_id, self.qty, self.unit_price = item_id, qty, unit_price
        self.choices = choices or None             # e.g. {"drink": "drink-lemonade"}


class Claim:
    """qty units of item_id taken from batch_id; a cancel puts them back there."""
    def __init__(self, batch_id, item_id, qty):
        self.batch_id, self.item_id, self.qty = batch_id, item_id, qty


class Bonus:
    """One gift for one combo unit in an order: has it got it, and if not,
    is it waiting in that gift's line? id orders the line (oldest first)."""
    def __init__(self, combo_id, gift_id, included, waiting=False, id=None, order_id=None):
        self.combo_id, self.gift_id = combo_id, gift_id
        self.included, self.waiting = included, waiting
        self.id, self.order_id = id, order_id

    def take_gift(self):
        """A gift came for this waiting unit: it now has one, like any other."""
        if not self.waiting:
            raise InvalidTransition(bonusId=self.id)
        self.included, self.waiting = True, False

    def leave(self):
        """Stop waiting (left by the customer, or the order ended or was
        picked up). Leaving twice, or after a gift came, changes nothing."""
        self.waiting = False


class Order:
    def __init__(self, id, user_id, status, total, currency, payment_due_by,
                 created_at, lines, claims, bonuses, charge_id=None, needs_attention=False,
                 ready_estimate=None):
        self.id, self.user_id, self.status = id, user_id, status
        self.total, self.currency = total, currency
        self.payment_due_by, self.created_at = payment_due_by, created_at
        self.lines, self.claims, self.bonuses = lines, claims, bonuses
        self.charge_id = charge_id                  # the provider's id, once charged
        self.needs_attention = needs_attention      # a person has to refund by hand
        self.ready_estimate = ready_estimate        # when it should be ready for pickup

    @property
    def may_be_charged(self):
        """Only an order still awaiting payment may be charged. Once it has
        expired or been cancelled, no new charge is sent for it."""
        return self.status == PENDING_PAYMENT

    @property
    def owes_refund(self):
        """Money was taken but the order will not go ahead: pay it back."""
        return self.charge_id is not None and self.status in ENDED_UNPAID

    def cancel(self):
        """Move the order to CANCELLED. Returns True when its units and bonus
        gifts must be given back, False when it was already cancelled
        (cancelling twice is not an error, and gives nothing back twice).
        A paid order can be cancelled too; owes_refund is then True. Once
        the kitchen has started (PREPARING or later) it cannot."""
        if self.status == CANCELLED:
            return False
        if self.status not in (PENDING_PAYMENT, PAID):
            raise OrderNotCancellable(orderId=self.id, status=self.status)
        self.status = CANCELLED
        return True

    def advance(self):
        """Staff move a paid order one pickup step on:
        PAID -> PREPARING -> READY -> PICKED_UP. No skipping, no going back."""
        next_status = NEXT_PICKUP_STEP.get(self.status)
        if next_status is None:
            raise OrderNotAdvanceable(orderId=self.id, status=self.status)
        self.status = next_status

    def mark_paid(self, charge_id):
        """The provider took the money. A waiting order becomes PAID. If the
        order was cancelled, expired or failed in the meantime, the charge is
        only recorded, and owes_refund tells the caller to pay it back."""
        if self.charge_id is not None:
            # One charge per order: a second one would mean charging twice.
            raise InvalidTransition(orderId=self.id, status=self.status)
        if self.status == PENDING_PAYMENT:
            self.status = PAID
        self.charge_id = charge_id

    def mark_failed(self):
        """The charge was declined or could not be made. Returns True when the
        units and gifts must be given back, False when the order had already
        ended (cancelled or expired) and gave them back then."""
        if self.status in (CANCELLED, EXPIRED):
            return False
        if self.status != PENDING_PAYMENT:
            raise InvalidTransition(orderId=self.id, status=self.status)
        self.status = FAILED
        return True

    def is_overdue(self, now):
        return self.status == PENDING_PAYMENT and now >= self.payment_due_by

    def expire(self, now):
        """The payment window closed before any charge went through. The
        caller gives the units and gifts back."""
        if not self.is_overdue(now):
            raise InvalidTransition(orderId=self.id, status=self.status)
        self.status = EXPIRED

    def mark_refunded(self):
        if not self.owes_refund:
            raise InvalidTransition(orderId=self.id, status=self.status)
        self.status = REFUNDED

    def flag_for_attention(self):
        """Automatic handling has run out for an order that will not go
        ahead: its refund keeps failing, or we never found out whether it
        was charged. A person checks with the provider and pays the
        customer back if needed (the order stays as it is, flagged)."""
        if self.status not in ENDED_UNPAID:
            raise InvalidTransition(orderId=self.id, status=self.status)
        self.needs_attention = True


class OutboxEntry:
    """A call to the payment provider that we owe. It is saved in the same
    transaction as the change it follows from, and a worker sends it later,
    retrying until it is done."""
    def __init__(self, id, order_id, kind, payload, correlation_id,
                 status=OUTBOX_PENDING, attempts=0, next_attempt_at=None, last_error=None):
        self.id, self.order_id, self.kind = id, order_id, kind
        self.payload = payload                       # amount, currency, chargeId
        self.correlation_id = correlation_id         # the request that caused it
        self.status = status
        self.attempts = attempts                     # failed tries so far
        self.next_attempt_at = next_attempt_at       # None = as soon as possible
        self.last_error = last_error

    def give_up_charging(self, declined):
        """The worker stops trying to charge. Returns True when the entry
        must stay open to look the charge up later.
        Declined: the provider said no, so no money moved; the entry is done
        (FAILED). Otherwise (timeouts, provider unreachable) we do not know
        whether an earlier try charged the customer: the entry stays PENDING
        with its tries counted from zero. The order has ended by then, so
        from now on it is only looked up, never charged again."""
        if declined:
            self.status = OUTBOX_FAILED
            return False
        self.attempts = 0
        return True

    @property
    def idempotency_key(self):
        """Derived from the order, so every retry sends the SAME key and the
        provider charges (or refunds) at most once."""
        return f"{self.kind.lower()}-{self.order_id}"


def charge_for(order, correlation_id):
    return OutboxEntry(None, order.id, CHARGE,
                       {"amount": f"{order.total:.2f}", "currency": order.currency},
                       correlation_id)


def refund_for(order, correlation_id):
    return OutboxEntry(None, order.id, REFUND,
                       {"chargeId": order.charge_id, "amount": f"{order.total:.2f}",
                        "currency": order.currency},
                       correlation_id)


def line_parts(line):
    """(item_id, qty, choices, wait_for_gift) of an order line; the last two
    are optional (a line from before they existed means: defaults, no wait)."""
    item_id, qty, *rest = line
    choices = rest[0] if rest else None
    wait = bool(rest[1]) if len(rest) > 1 else False
    return item_id, qty, choices, wait


def units_needed(wanted, items):
    """Turn the order lines into single-item unit counts. A combo is
    expanded into its components (with the customer's choices), so a Hero
    Set and a Hero Burger both count against the same burger stock.
    wanted: list of (item_id, qty[, choices[, wait_for_gift]]).
    Returns {single item_id: qty}."""
    units = {}
    for item_id, qty, choices, wait in map(line_parts, wanted):
        item = items.get(item_id)
        if item is None:
            raise UnknownItem(itemId=item_id)
        if item.hidden:                  # inside a combo it is still fine (parts below)
            raise ItemHidden(itemId=item_id)
        if wait and not item.is_combo:
            raise WaitlistNotAllowed(itemId=item_id)
        for part_id, part_qty in item.parts(choices).items():
            units[part_id] = units.get(part_id, 0) + part_qty * qty
    return units


CATEGORIES = ("food", "drink", "other")


class OrderRule:
    """A shop rule: every order needs at least min_qty units of a category."""
    def __init__(self, id, category, min_qty, active=True):
        self.id, self.category, self.min_qty, self.active = id, category, min_qty, active


def check_order_rules(units, items, rules):
    """Every active rule must hold. Units are counted after combos are
    expanded, so the soda inside a Hero Set counts as a drink."""
    for rule in rules:
        if not rule.active:
            continue
        counted = sum(qty for item_id, qty in units.items()
                      if items[item_id].category == rule.category)
        if counted < rule.min_qty:
            raise OrderRuleViolation(rule.category, rule.min_qty, counted)


def check_per_order_limits(units, items):
    """An item's per-order limit counts every unit of it in the order,
    whether ordered alone or inside a combo."""
    for item_id, qty in sorted(units.items()):
        limit = items[item_id].per_order_limit
        if limit is not None and qty > limit:
            raise PerOrderLimit(itemId=item_id, limit=limit, requested=qty)


def units_left(item_id, batches):
    """Units of an item still on sale: the sum over its released batches."""
    return sum(b.remaining for b in batches if b.item_id == item_id)


def place_order(order_id, user_id, wanted, units, items, batches, gifts, now):
    """Build the order and take its units and bonus gifts.
    batches: the released batches of the ordered limited items, earliest first.
    gifts: {gift_id: Gift} for the gifts the ordered combos link.
    Changes batches and gifts in place; the caller saves them."""
    # 1. Check every limited item before taking anything, so a sold-out
    #    item leaves all stock untouched.
    for item_id, qty in sorted(units.items()):
        if items[item_id].limited and units_left(item_id, batches) < qty:
            raise SoldOut(itemId=item_id, requested=qty,
                          available=units_left(item_id, batches))

    # 2. Take units, starting with the earliest released batch.
    claims = []
    for item_id, qty in sorted(units.items()):
        if items[item_id].limited:
            claims += _take_from_batches(item_id, qty, batches)

    # 3. Each combo unit gets each of its gifts while one is left. Running
    #    out of a gift never blocks the order; it is recorded as included=False,
    #    and if the customer asked to wait, it joins that gift's waitlist.
    bonuses = []
    for item_id, qty, _, wait in map(line_parts, wanted):
        for _ in range(qty):                                   # each combo unit
            for gift_id, gift_qty in sorted(items[item_id].gifts.items()):
                for _ in range(gift_qty):                      # each gift it comes with
                    gift = gifts.get(gift_id)
                    included = gift is not None and gift.remaining > 0
                    if included:
                        gift.remaining -= 1
                    bonuses.append(Bonus(item_id, gift_id, included,
                                         waiting=wait and not included))

    # 4. Price the order.
    lines = [OrderLine(item_id, qty, items[item_id].price, choices)
             for item_id, qty, choices, _ in map(line_parts, wanted)]
    total = sum((line.unit_price * line.qty for line in lines), Decimal("0.00"))

    return Order(order_id, user_id, PENDING_PAYMENT, total, CURRENCY,
                 now + PAYMENT_WINDOW, now, lines, claims, bonuses,
                 ready_estimate=ready_estimate(now))


def ready_estimate(placed_at):
    """When an order placed at this time should be ready for pickup."""
    return placed_at + PREP_TIME


def _take_from_batches(item_id, qty, batches):
    claims = []
    for batch in batches:
        if qty == 0:
            break
        if batch.item_id != item_id or batch.remaining == 0:
            continue
        taken = min(qty, batch.remaining)
        batch.remaining -= taken
        qty -= taken
        claims.append(Claim(batch.id, item_id, taken))
    return claims


# ---------- giving stock back (compensation) ----------

def give_back(order, batches, gifts):
    """Return the units of an order that will not go ahead (cancelled,
    failed or expired) to the batches they came from, and its bonus gifts
    to their gifts' stock.
    batches: {batch_id: Batch}; gifts: {gift_id: Gift}."""
    for claim in order.claims:
        batches[claim.batch_id].remaining += claim.qty
    for bonus in order.bonuses:
        if bonus.included:
            gifts[bonus.gift_id].remaining += 1


# ---------- the gift waitlist ----------

def hand_out_gifts(count, waiting, gift):
    """count of this gift came in. The rows waiting for it get them first,
    oldest first; what is left goes into its stock.
    waiting: that gift's waiting rows, ordered by id.
    Returns the rows that got one."""
    given = []
    for bonus in waiting:
        if count == 0:
            break
        if bonus.waiting:
            bonus.take_gift()
            given.append(bonus)
            count -= 1
    gift.remaining += count
    return given


def hand_out_returned(order, gifts, waiting):
    """Right after give_back(): the gifts that came back from this order are
    handed out again by the same rule, so a returned gift goes to the first
    row waiting for that gift and reaches stock only if nobody waits.
    waiting: the waiting rows of these gifts (not this order's), by id."""
    given = []
    for gift_id, gift in gifts.items():
        returned = sum(1 for b in order.bonuses if b.included and b.gift_id == gift_id)
        if returned:
            gift.remaining -= returned           # give_back() counted them as stock
            line = [b for b in waiting if b.gift_id == gift_id]
            given += hand_out_gifts(returned, line, gift)
    return given


def restock_gifts(gift, count, waiting):
    """Staff add stock to a gift (now, or a scheduled release comes due).
    A gift that keeps its line: the waiting rows get them first, the rest go
    into stock. A gift that clears its line on restock: every waiting row
    leaves the line and all of them go into stock, for later orders.
    Returns (rows that got the gift, rows that were taken off the line)."""
    if gift.clear_waitlist_on_restock:
        for bonus in waiting:
            bonus.leave()
        gift.remaining += count
        return [], list(waiting)
    return hand_out_gifts(count, waiting, gift), []


def leave_gift_waitlist(order):
    """The order ended or was picked up: none of its units waits any more.
    Returns the units that left."""
    left = [b for b in order.bonuses if b.waiting]
    for bonus in left:
        bonus.leave()
    return left


# ---------- rules for the menu and for staff ----------

def available(item, items, batches):
    """How many of this menu entry can be ordered now; None = unlimited.
    A combo is limited by its scarcest component; a component with a choice
    counts its best-stocked option (an unlimited option never limits)."""
    if not item.is_combo:
        return units_left(item.id, batches) if item.limited else None
    counts = []
    for part_id, qty in item.components.items():
        options = item.options_for(part_id)
        if all(items[o].limited for o in options):
            counts.append(max(units_left(o, batches) for o in options) // qty)
    return min(counts) if counts else None


def next_release(item, upcoming, gift_releases):
    """When more of this menu entry comes; None if nothing is scheduled.
    A single item: its earliest batch not on sale yet (upcoming).
    A combo: the next release of one of its gifts, never its items'
    batches, so a combo never suggests that its gifts come back with the
    next burgers."""
    if item.is_combo:
        release = next_bonus_release(item, gift_releases)
        return release.release_at if release else None
    times = [b.release_at for b in upcoming if b.item_id == item.id]
    return min(times) if times else None


def next_bonus_release(combo, gift_releases):
    """The earliest release not made yet of a gift this combo links, or None."""
    mine = [r for r in gift_releases if r.gift_id in combo.gifts and r.released_at is None]
    return min(mine, key=lambda r: r.release_at) if mine else None


def units_with_gifts(combo, gifts):
    """How many more units of this combo can still come with all their gifts
    (0 for a combo without gifts)."""
    if not combo.gifts:
        return 0
    return min(gifts[g].remaining // qty if g in gifts else 0 for g, qty in combo.gifts.items())


def schedule_bonus_gifts(gift, quantity, release_at, now):
    """Staff add stock to a gift: now (returns None: add it at once), or at a
    later time (returns the BonusRelease to save). A past time means now."""
    if release_at is None or release_at <= now:
        return None
    return BonusRelease(None, gift.id, release_at, quantity)


def only_gift(combo):
    """The one gift of a combo, for adding gifts through the combo (the
    older way); a combo with none or several has to use the gift itself."""
    check_takes_bonus_gifts(combo)
    if len(combo.gifts) != 1:
        raise ComboGiftAmbiguous(itemId=combo.id, gifts=sorted(combo.gifts))
    return next(iter(combo.gifts))


def new_gift(gift_id, name, quantity, clear_waitlist_on_restock):
    return Gift(gift_id, name, quantity, bool(clear_waitlist_on_restock))


def new_batch(batch_id, item, release_at, quantity):
    """Staff schedule a release batch. Only limited single items are sold
    from batches; a combo always draws on its components' batches."""
    if item.is_combo or not item.limited:
        raise BatchNotAllowed(itemId=item.id)
    return Batch(batch_id, item.id, release_at, quantity, quantity)


def new_menu_item(item_id, name, kind, price, limited, per_order_limit,
                  components, bonus_gifts, items, category="other",
                  clear_waitlist_on_restock=None, gift_links=None, gifts=None, slots=None):
    """Staff add a single item or a combo to the menu.
    components: [(item_id, qty)] for a combo; items: the current menu.
    A combo links existing gifts (gift_links: [(gift_id, qty)], gifts: the
    current gifts), or, the older way, gets a gift of its own with
    bonus_gifts in stock (also with 0, so stock can be added later).
    slots: [(slot, default, options)]: where the customer may choose.
    A new combo may not use hidden items.
    Returns (Item, the combo's own new Gift or None)."""
    if Decimal(price) <= 0:
        raise InvalidItem(itemId=item_id, reason="The price must be greater than 0.")

    if kind == "single":
        if (components or bonus_gifts is not None or clear_waitlist_on_restock is not None
                or gift_links or slots):
            raise InvalidItem(itemId=item_id, reason="A single item has no components, "
                                                     "choices or bonus gifts.")
        # A new limited item has no batches yet, so it shows as sold out
        # until staff add one.
        return Item(item_id, name, "single", price, bool(limited), per_order_limit,
                    category=category), None

    # A combo has no stock or limit of its own: both come from its components.
    if limited is not None or per_order_limit is not None:
        raise InvalidItem(itemId=item_id, reason="A combo takes its stock and per-order "
                                                 "limits from its components.")
    if not components:
        raise InvalidItem(itemId=item_id, reason="A combo needs at least one component.")
    part_ids = [part_id for part_id, _ in components]
    if len(set(part_ids)) != len(part_ids):
        raise InvalidItem(itemId=item_id, reason="Each component may appear only once; "
                                                 "use qty for more than one.")
    for part_id in part_ids:
        part = items.get(part_id)
        if part is None or part.is_combo:
            raise InvalidItem(itemId=item_id, component=part_id,
                              reason="Components must be existing single items "
                                     "(a combo cannot contain a combo).")
        if part.hidden:
            raise InvalidItem(itemId=item_id, component=part_id,
                              reason=f"{part.name} is hidden; choose an item on the menu.")
    combo = Item(item_id, name, "combo", price, False, None, dict(components),
                 category=category)
    combo.choices = _slot_choices(item_id, slots or [], combo.components, items)
    if gift_links is None:
        own = Gift(f"gift-{item_id}", f"{name} gift", bonus_gifts or 0,
                   bool(clear_waitlist_on_restock))
        combo.gifts = {own.id: 1}
        return combo, own
    if bonus_gifts is not None or clear_waitlist_on_restock is not None:
        raise InvalidItem(itemId=item_id, reason="Link existing gifts, or give bonusGifts for a "
                                                 "gift of its own, not both.")
    gift_ids = [gift_id for gift_id, _ in gift_links]
    if len(set(gift_ids)) != len(gift_ids):
        raise InvalidItem(itemId=item_id, reason="Each gift may appear only once; use qty for "
                                                 "more than one.")
    for gift_id in gift_ids:
        if gift_id not in gifts:
            raise InvalidItem(itemId=item_id, gift=gift_id, reason="Gifts must already exist.")
    combo.gifts = dict(gift_links)
    return combo, None


def _slot_choices(combo_id, slots, components, items):
    """The combo's choices from slots [(slot, default, options)]: each
    slot's default is one of its components, and its options are single
    items on the menu (not hidden). Returns {slot: [default, *others]}."""
    choices, defaults = {}, set()
    for slot, default, options in slots:
        if slot in choices:
            raise InvalidItem(itemId=combo_id, slot=slot,
                              reason="Each choice needs its own name.")
        if default not in components or default in defaults:
            raise InvalidItem(itemId=combo_id, slot=slot,
                              reason="A choice's default must be one of the combo's items, "
                                     "and the default of one choice only.")
        defaults.add(default)
        others = [o for o in options if o != default]
        if len(set(others)) != len(others):
            raise InvalidItem(itemId=combo_id, slot=slot,
                              reason="Each option may appear only once.")
        if not others:
            raise InvalidItem(itemId=combo_id, slot=slot,
                              reason="A choice needs at least one item besides its default.")
        for option in others:
            item = items.get(option)
            if item is None or item.is_combo:
                raise InvalidItem(itemId=combo_id, slot=slot, option=option,
                                  reason="Options must be existing single items.")
            if item.hidden:
                raise InvalidItem(itemId=combo_id, slot=slot, option=option,
                                  reason=f"{item.name} is hidden; choose an item on the menu.")
        choices[slot] = [default, *others]
    return choices


# ---------- hiding items and editing combos ----------

def combos_using(item_id, items):
    """The combos on the menu (not hidden) that contain this item, as a
    component or as a choice: [(combo, "slot" | "fixed")]."""
    used = [(c, c.uses(item_id)) for c in items.values() if c.is_combo and not c.hidden]
    return [(c, how) for c, how in used if how]


def check_replaceable(old, new_kind):
    """Editing a combo makes a new combo and hides the old one. The old one
    must be a combo still on the menu, and the new one a combo too."""
    if not old.is_combo:
        raise NotACombo(itemId=old.id)
    if old.hidden:
        raise ItemHidden(itemId=old.id)
    if new_kind != "combo":
        raise InvalidItem(itemId=old.id, reason="An edited combo must stay a combo.")


def check_takes_bonus_gifts(item):
    """Only combos come with bonus gifts."""
    if not item.is_combo:
        raise NotACombo(itemId=item.id)
