# Request and response shapes of the contract. FastAPI turns these
# Pydantic models into the JSON Schemas of openapi.json, and rejects a
# request that does not match them before any of our code runs.
from typing import Annotated, Literal
from pydantic import AwareDatetime, BaseModel, Field, field_validator

# Item ids, order ids and usernames are short slugs. Saying so in the
# contract also rejects control characters such as NUL (which a PostgreSQL
# text value cannot hold) with a 400 before they reach the database.
ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


# ---------- errors ----------

class ErrorBody(BaseModel):
    code: str = Field(examples=["SOLD_OUT"])
    message: str
    details: dict


class ErrorResponse(BaseModel):
    error: ErrorBody


# ---------- auth ----------

class LoginRequest(BaseModel):
    username: str = Field(pattern=ID_PATTERN, examples=["alice"])
    password: str


class RegisterRequest(BaseModel):
    """There is no role field: registration always creates a customer."""
    username: str = Field(pattern=ID_PATTERN, examples=["carol"])
    password: str = Field(min_length=8, max_length=72)

    @field_validator("password")
    @classmethod
    def fits_bcrypt(cls, password):
        # bcrypt only accepts 72 BYTES; a non-ASCII character takes several.
        if len(password.encode()) > 72:
            raise ValueError("must be at most 72 bytes in UTF-8")
        return password


class TokenResponse(BaseModel):
    accessToken: str
    tokenType: str = Field(examples=["Bearer"])
    expiresIn: int = Field(description="Seconds until the token expires.")


# ---------- menu ----------

class ComboComponent(BaseModel):
    itemId: str
    name: str | None = Field(default=None, description=(
        "The item's name (it may be hidden, and then not on the menu itself)."))
    qty: int


class ComboChoice(BaseModel):
    slot: str = Field(examples=["drink"])
    default: str = Field(description="Used when an order line does not choose.",
                         examples=["drink-blue-soda"])
    options: list[str] = Field(description="The items allowed in this slot, the default first.")
    optionNames: list[str] | None = Field(default=None, description=(
        "The names of the options, in the same order."))


class ComboGiftOut(BaseModel):
    giftId: str
    name: str
    qty: int = Field(description="How many of this gift each combo unit comes with.")
    remaining: int = Field(description="Left in stock (shared by every combo with this gift).")
    waiting: int = Field(description="How many wait for this gift.")
    clearedOnRestock: bool = Field(description=(
        "true = when the gift is restocked its waitlist is cleared and all go to stock; "
        "false = restocked gifts go to the waitlist first."))


class MenuItem(BaseModel):
    id: str
    name: str
    kind: str = Field(description="'single' or 'combo'")
    category: str | None = Field(default=None, description="food, drink or other")
    price: str = Field(examples=["19.00"])
    perOrderLimit: int | None
    available: int | None = Field(description="Units on sale now; null = unlimited.")
    nextRelease: str | None = Field(default=None, description=(
        "A single item: when its next batch goes on sale. A combo: when its next "
        "bonus gifts are released. Null if nothing is scheduled."))
    components: list[ComboComponent] | None = None
    choices: list[ComboChoice] | None = Field(default=None, description=(
        "A combo: the slots where the customer may choose an item."))
    bonusRemaining: int | None = None
    bonusAvailable: bool | None = None
    nextBonusGifts: int | None = Field(default=None, description=(
        "A combo: how many bonus gifts its next release adds."))
    gifts: list[ComboGiftOut] | None = Field(default=None, description=(
        "A combo: the bonus gifts each unit comes with."))
    hidden: bool | None = Field(default=None, description=(
        "Hidden from the menu: not sold on its own (a combo containing it still is). Only "
        "staff see hidden entries, with GET /menu?includeHidden=true."))


class MenuResponse(BaseModel):
    items: list[MenuItem]
    readyIfOrderedNow: str = Field(description="When an order placed now should be ready "
                                               "for pickup.")


# ---------- orders ----------

ChoiceId = Annotated[str, Field(pattern=ID_PATTERN)]


class OrderLineIn(BaseModel):
    itemId: str = Field(pattern=ID_PATTERN, examples=["combo-hero-set"])
    qty: int = Field(ge=1, le=50)
    choices: dict[ChoiceId, ChoiceId] | None = Field(default=None, max_length=5, description=(
        "Optional, for a combo: slot -> chosen item, e.g. {\"drink\": \"drink-lemonade\"}. "
        "A slot left out gets its default item; a line without choices orders the defaults."),
        examples=[{"drink": "drink-lemonade"}])
    waitForGift: bool | None = Field(default=None, description=(
        "Optional, for a combo: if its bonus gifts have run out, wait for a returned (or "
        "restocked) gift; it is added to this order when it comes. Not for single items."))


class PlaceOrderRequest(BaseModel):
    lines: list[OrderLineIn] = Field(min_length=1, max_length=20)


class OrderLineOut(BaseModel):
    itemId: str
    name: str | None = Field(default=None, description=(
        "The item's name, also once it is hidden from the menu."))
    qty: int
    unitPrice: str
    choices: dict[str, str] | None = Field(default=None, description="As ordered; null = defaults.")
    choiceNames: dict[str, str] | None = Field(default=None, description=(
        "The names of the chosen items, by slot."))


class ClaimedUnit(BaseModel):
    itemId: str
    batchId: str
    qty: int


class BonusResult(BaseModel):
    """One gift for one combo unit."""
    comboId: str
    giftId: str | None = Field(default=None, examples=["gift-hero-sticker"])
    giftName: str | None = Field(default=None, examples=["Hero sticker"])
    included: bool
    waiting: bool = Field(default=False, description="Waiting in line for a gift.")
    ahead: int | None = Field(default=None, description="While waiting: units ahead in line.")
    message: str


class OrderResponse(BaseModel):
    orderId: str = Field(examples=["ord_81f2c09a3b7d4e15"])
    status: str = Field(examples=["PENDING_PAYMENT"],
                        description="PENDING_PAYMENT, PAID, PREPARING, READY, PICKED_UP, "
                                    "FAILED, EXPIRED, CANCELLED or REFUNDED")
    total: str = Field(examples=["24.50"])
    currency: str = Field(examples=["CAD"])
    paymentDueBy: str
    readyBy: str = Field(description="When the order should be ready for pickup.")
    createdAt: str
    lines: list[OrderLineOut]
    claimedUnits: list[ClaimedUnit]
    bonus: list[BonusResult]


class OrderListResponse(BaseModel):
    orders: list[OrderResponse]


class StaffOrder(OrderResponse):
    """An order as the kitchen sees it: who picks it up, and (in bonus)
    which combos come with a gift to hand over."""
    customer: str = Field(description="The customer's username.")


class StaffOrderListResponse(BaseModel):
    orders: list[StaffOrder]


# ---------- staff ----------

def sensible_year(value):
    """A release time in years 2000-2100. Far-off dates are typing mistakes,
    and one near year 1 cannot even be read back in every time zone."""
    if value is not None and not 2000 <= value.year <= 2100:
        raise ValueError("releaseAt must be between the years 2000 and 2100")
    return value


class BatchRequest(BaseModel):
    releaseAt: AwareDatetime = Field(description=(
        "With a time zone, e.g. 2026-11-13T14:00:00-05:00; years 2000-2100."))
    quantity: int = Field(ge=1, le=1000)

    _year = field_validator("releaseAt")(sensible_year)


PRICE_PATTERN = r"^\d{1,6}(\.\d{1,2})?$"       # a string, e.g. "12.50": no floats for money
NAME_PATTERN = r"^[^\x00-\x1F\x7F]+$"         # any text without control characters (NUL etc.)


class ComponentIn(BaseModel):
    itemId: str = Field(pattern=ID_PATTERN, examples=["burger-hero"])
    qty: int = Field(ge=1, le=20)


class GiftLinkIn(BaseModel):
    giftId: str = Field(pattern=ID_PATTERN, examples=["gift-hero-sticker"])
    qty: int = Field(ge=1, le=20)


class SlotIn(BaseModel):
    slot: str = Field(pattern=ID_PATTERN, examples=["drink"])
    default: str = Field(pattern=ID_PATTERN, description=(
        "One of the combo's components: used when an order line does not choose."),
        examples=["drink-blue-soda"])
    options: list[Annotated[str, Field(pattern=ID_PATTERN)]] = Field(
        min_length=1, max_length=20, description=(
            "The single items the customer may choose instead (the default may be listed "
            "too). Items on the menu only, not hidden ones."),
        examples=[["drink-lemonade"]])


class NewItemRequest(BaseModel):
    """A single item: limited and perOrderLimit may be set; components and
    bonusGifts must be left out. A combo: components (at least one existing
    single item) and bonusGifts; limited and perOrderLimit must be left out."""
    id: str = Field(pattern=ID_PATTERN, examples=["combo-blue-duo"])
    name: str = Field(min_length=1, max_length=80, pattern=NAME_PATTERN,
                      examples=["Blue Duo (2 sodas)"])
    kind: Literal["single", "combo"]
    price: str = Field(pattern=PRICE_PATTERN, examples=["9.50"])
    limited: bool | None = None
    perOrderLimit: int | None = Field(default=None, ge=1, le=50)
    components: list[ComponentIn] | None = Field(default=None, max_length=10)
    bonusGifts: int | None = Field(default=None, ge=0, le=1000)
    category: Literal["food", "drink", "other"] = Field(default="other", description=(
        "What order rules count it as (default other)."))
    clearWaitlistOnRestock: bool | None = Field(default=None, description=(
        "With bonusGifts only (default false): the combo's own gift clears its waitlist "
        "when restocked, instead of giving restocked gifts to the waitlist first."))
    gifts: list[GiftLinkIn] | None = Field(default=None, max_length=10, description=(
        "A combo: the existing gifts each unit comes with. Leave it out for a gift of the "
        "combo's own (bonusGifts in stock); give it to share gifts between combos."))
    slots: list[SlotIn] | None = Field(default=None, max_length=10, description=(
        "A combo: where the customer may choose an item instead of a component, e.g. the "
        "drink. Leave it out for a combo without choices."))


class ItemPatchRequest(BaseModel):
    hidden: bool = Field(description="true = hide from the menu; false = show again.")


class UsedByCombo(BaseModel):
    comboId: str
    name: str
    usedAs: Literal["slot", "fixed"] = Field(description=(
        "slot: the default or an option of a choice, so editing the combo can swap it "
        "out; fixed: a component without a choice."))


class ItemPatchResponse(MenuItem):
    """The entry after the change, and the combos on the menu that contain it."""
    usedByCombos: list[UsedByCombo]


class BonusGiftsRequest(BaseModel):
    quantity: int = Field(ge=1, le=1000)
    releaseAt: AwareDatetime | None = Field(default=None, description=(
        "Optional, with a time zone (years 2000-2100). Leave it out (or give a past "
        "time) to add the gifts now; a later time schedules them."))

    _year = field_validator("releaseAt")(sensible_year)


class WaitlistEntryOut(BaseModel):
    """A combo unit in one of your orders that waits for a bonus gift."""
    entryId: str
    orderId: str
    comboId: str
    giftId: str
    giftName: str
    waiting: bool
    included: bool = Field(description="A gift came: it is now part of the order.")
    ahead: int | None = Field(description="While waiting: units ahead of it in line.")
    since: str = Field(description="When the order was placed.")


class WaitlistResponse(BaseModel):
    entries: list[WaitlistEntryOut]


class GiftOut(BaseModel):
    giftId: str
    name: str
    remaining: int
    waiting: int = Field(description="How many wait for this gift.")
    clearWaitlistOnRestock: bool
    nextRelease: str | None = Field(description="When the next scheduled stock arrives.")
    nextQuantity: int | None = Field(description="How many arrive then.")


class GiftListResponse(BaseModel):
    gifts: list[GiftOut]


class NewGiftRequest(BaseModel):
    id: str = Field(pattern=ID_PATTERN, examples=["gift-hero-sticker"])
    name: str = Field(min_length=1, max_length=80, pattern=NAME_PATTERN, examples=["Hero sticker"])
    quantity: int = Field(default=0, ge=0, le=1000)
    clearWaitlistOnRestock: bool = Field(default=False, description=(
        "true = a restock clears this gift's waitlist and all goes to stock; false = "
        "restocked gifts go to the waitlist first."))


class GiftStockResponse(GiftOut):
    """The gift after adding stock, and where the stock went now."""
    toWaitlist: int
    toStock: int = Field(description="0 when scheduled for later.")
    waitlistCleared: bool


class BonusGiftsResponse(MenuItem):
    """The combo after adding gifts, and where the gifts went now."""
    toWaitlist: int = Field(description="Gifts given to units waiting for one.")
    toStock: int = Field(description="Gifts added to stock (0 when scheduled for later).")
    waitlistCleared: bool = Field(description="The combo cleared its waitlist on this restock.")


class AttentionOrder(BaseModel):
    """An order that will not go ahead and that automatic handling could not
    settle: its refund failed for good (chargeId set), or we never found out
    whether it was charged (chargeId null). Staff check with the payment
    provider and refund by hand."""
    orderId: str
    customer: str = Field(description="The customer's username.")
    status: str
    total: str
    currency: str
    chargeId: str | None = Field(description="The payment provider's id of the charge to "
                                             "refund; null if we never learned of a charge.")
    createdAt: str


class AttentionListResponse(BaseModel):
    orders: list[AttentionOrder]


class OrderRuleRequest(BaseModel):
    category: Literal["food", "drink", "other"]
    minQty: int = Field(ge=1, le=20, description="At least this many units of the category "
                                                "in every order (combos count their items).")


class OrderRuleOut(BaseModel):
    ruleId: str
    category: str
    minQty: int
    active: bool


class OrderRuleListResponse(BaseModel):
    rules: list[OrderRuleOut]


class BatchResponse(BaseModel):
    batchId: str
    itemId: str
    releaseAt: str
    quantity: int
    remaining: int
