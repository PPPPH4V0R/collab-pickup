# Interface layer: each route only translates HTTP <-> service call.
# No business rule lives here. The table below is the one place where
# an error code becomes an HTTP status.
from fastapi import APIRouter, Depends, Header, Path, Query
from fastapi.responses import JSONResponse
from app import schemas
from app.auth import User, current_user, optional_user, require_role
from app.service import error_body

router = APIRouter()
service = None             # the OrderService; main.py plugs it in at startup

STATUS = {
    "VALIDATION_ERROR": 400,
    "UNAUTHENTICATED": 401,
    "INVALID_TOKEN": 401,
    "INVALID_CREDENTIALS": 401,
    "FORBIDDEN": 403,
    "ORDER_NOT_FOUND": 404,
    "ITEM_NOT_FOUND": 404,
    "SOLD_OUT": 409,
    "ORDER_NOT_CANCELLABLE": 409,
    "ORDER_NOT_ADVANCEABLE": 409,
    "INVALID_TRANSITION": 409,
    "WAITLIST_ENTRY_NOT_FOUND": 404,
    "WAITLIST_NOT_ALLOWED": 422,
    "USERNAME_TAKEN": 409,
    "ITEM_ID_TAKEN": 409,
    "PER_ORDER_LIMIT": 422,
    "UNKNOWN_ITEM": 422,
    "IDEMPOTENCY_KEY_REUSED": 422,
    "BATCH_NOT_ALLOWED": 422,
    "INVALID_ITEM": 422,
    "NOT_A_COMBO": 422,
    "GIFT_NOT_FOUND": 404,
    "GIFT_ID_TAKEN": 409,
    "COMBO_GIFT_AMBIGUOUS": 422,
    "INVALID_CHOICE": 422,
    "ITEM_HIDDEN": 422,
    "ORDER_RULE_VIOLATION": 422,
    "ORDER_RULE_NOT_FOUND": 404,
}


def error_response(code, message, details=None):
    return JSONResponse({"error": error_body(code, message, details)}, status_code=STATUS[code])


def errors(*statuses):
    """Document which error statuses a route can return (for openapi.json).
    'default' says any other status has the same error shape. It also keeps
    FastAPI from documenting its own 422 body: invalid input gets our 400."""
    documented = {s: {"model": schemas.ErrorResponse} for s in statuses}
    documented["default"] = {"model": schemas.ErrorResponse, "description": "Error"}
    return documented


# ---------- public ----------

@router.post("/auth/login", response_model=schemas.TokenResponse, responses=errors(400, 401),
             tags=["auth"])
def login(body: schemas.LoginRequest):
    return service.login(body.username, body.password)


@router.post("/auth/register", status_code=201, response_model=schemas.TokenResponse,
             responses=errors(400, 409), tags=["auth"])
def register(body: schemas.RegisterRequest):
    """Create a customer account and log in. Staff accounts cannot be
    created here; any 'role' sent in the body is ignored."""
    return service.register(body.username, body.password)


@router.get("/menu", response_model=schemas.MenuResponse, tags=["menu"])
def get_menu(includeHidden: bool = Query(default=False, description=(
                 "Staff only: also list hidden items. For anyone else it is ignored and "
                 "the menu is the public one.")),
             user: User | None = Depends(optional_user)):
    """Items and combos with live availability and whether each combo
    still comes with its bonus gift. Hidden items are left out."""
    staff = user is not None and user.role == "staff"
    return service.get_menu(include_hidden=includeHidden and staff)


# ---------- customers ----------

@router.post("/orders", status_code=201, response_model=schemas.OrderResponse,
             responses=errors(400, 401, 403, 409, 422), tags=["orders"])
def place_order(body: schemas.PlaceOrderRequest,
                idempotency_key: str = Header(min_length=1, max_length=255),
                user: User = Depends(require_role("customer"))):
    """Place a pickup order. It must satisfy the shop's active order rules
    (GET /order-rules is staff-only; a violation says what is missing).
    Sending the same Idempotency-Key and body again
    returns the original answer with the header Idempotency-Replayed: true."""
    # exclude_none: a line without choices is fingerprinted exactly as before
    # choices existed, so an old request replays as it always did.
    out = service.place_order(user.id, idempotency_key,
                              [line.model_dump(exclude_none=True) for line in body.lines])
    if out.ok:
        response = JSONResponse(out.value, status_code=201)
    else:
        response = JSONResponse({"error": out.value}, status_code=STATUS[out.code])
    if out.replayed:
        response.headers["Idempotency-Replayed"] = "true"
    return response


@router.get("/orders", response_model=schemas.OrderListResponse,
            responses=errors(401, 403), tags=["orders"])
def list_orders(user: User = Depends(require_role("customer"))):
    return service.list_orders(user.id)


@router.get("/orders/{order_id}", response_model=schemas.OrderResponse,
            responses=errors(401, 403, 404), tags=["orders"])
def get_order(order_id: str = Path(pattern=schemas.ID_PATTERN),
              user: User = Depends(require_role("customer"))):
    return service.get_order(user.id, order_id)


@router.post("/orders/{order_id}/cancel", response_model=schemas.OrderResponse,
             responses=errors(401, 403, 404, 409), tags=["orders"])
def cancel_order(order_id: str = Path(pattern=schemas.ID_PATTERN),
                 user: User = Depends(require_role("customer"))):
    """Cancel your own order while it is awaiting payment or paid (not once
    it is being prepared); its units and bonus gifts go back to stock, and a
    paid order is refunded.
    Cancelling an already cancelled order returns it unchanged."""
    return service.cancel_order(user.id, order_id)


# ---------- waitlist ----------

ENTRY_ID = r"^\d{1,18}$"


@router.get("/waitlist", response_model=schemas.WaitlistResponse,
            responses=errors(401, 403), tags=["waitlist"])
def my_gift_waitlist(user: User = Depends(require_role("customer"))):
    """Your combo units waiting for a bonus gift (ordered with waitForGift after
    the combo's gifts ran out), with how many wait ahead of each."""
    return service.my_gift_waitlist(user.id)


@router.delete("/waitlist/{entry_id}", response_model=schemas.WaitlistEntryOut,
               responses=errors(400, 401, 403, 404), tags=["waitlist"])
def leave_gift_waitlist(entry_id: str = Path(pattern=ENTRY_ID),
                        user: User = Depends(require_role("customer"))):
    """Stop waiting for a gift. If one came first, it stays with the order."""
    return service.leave_gift_waitlist(user.id, int(entry_id))


# ---------- staff ----------

@router.post("/items/{item_id}/batches", status_code=201, response_model=schemas.BatchResponse,
             responses=errors(400, 401, 403, 404, 422), tags=["staff"])
def add_batch(body: schemas.BatchRequest,
              item_id: str = Path(pattern=schemas.ID_PATTERN),
              user: User = Depends(require_role("staff"))):
    """Schedule a release batch for a limited single item."""
    return service.add_batch(item_id, body.releaseAt, body.quantity)


@router.post("/items", status_code=201, response_model=schemas.MenuItem,
             responses=errors(400, 401, 403, 409, 422), tags=["staff"])
def add_menu_item(body: schemas.NewItemRequest, user: User = Depends(require_role("staff"))):
    """Add a single item or a combo to the menu. A new limited item has no
    batches yet, so it shows as sold out until a batch is added."""
    return service.add_menu_item(body.id, body.name, body.kind, body.price, body.limited,
                                 body.perOrderLimit, *_item_parts(body))


def _item_parts(body):
    components = [c.model_dump() for c in body.components] if body.components else None
    gifts = [g.model_dump() for g in body.gifts] if body.gifts is not None else None
    slots = [s.model_dump() for s in body.slots] if body.slots else None
    return (components, body.bonusGifts, body.category, body.clearWaitlistOnRestock,
            gifts, slots)


@router.patch("/items/{item_id}", response_model=schemas.ItemPatchResponse,
              responses=errors(400, 401, 403, 404), tags=["staff"])
def set_item_hidden(body: schemas.ItemPatchRequest,
                    item_id: str = Path(pattern=schemas.ID_PATTERN),
                    user: User = Depends(require_role("staff"))):
    """Hide an item from the menu, or show it again. A hidden item cannot be
    ordered on its own; the combos that contain it keep selling (they are
    listed in usedByCombos, so they can be hidden or edited too). Orders
    already placed are not affected."""
    return service.set_item_hidden(item_id, body.hidden)


@router.post("/items/{item_id}/replace", status_code=201, response_model=schemas.MenuItem,
             responses=errors(400, 401, 403, 404, 409, 422), tags=["staff"])
def replace_combo(body: schemas.NewItemRequest,
                  item_id: str = Path(pattern=schemas.ID_PATTERN),
                  user: User = Depends(require_role("staff"))):
    """Edit a combo: add the combo in the body (a new id) and hide this one,
    in one transaction. This one must be a combo on the menu (else 404,
    NOT_A_COMBO or ITEM_HIDDEN); the new id must be free (else 409). Orders
    placed before keep this combo; gifts are shared by gift, so nobody
    waiting for one loses their place."""
    return service.replace_combo(item_id, body.id, body.name, body.kind, body.price,
                                 body.limited, body.perOrderLimit, *_item_parts(body))


@router.get("/order-rules", response_model=schemas.OrderRuleListResponse,
            responses=errors(401, 403), tags=["staff"])
def order_rules(user: User = Depends(require_role("staff"))):
    """The active order rules."""
    return service.order_rules()


@router.post("/order-rules", status_code=201, response_model=schemas.OrderRuleOut,
             responses=errors(400, 401, 403), tags=["staff"])
def add_order_rule(body: schemas.OrderRuleRequest, user: User = Depends(require_role("staff"))):
    """Every order must then contain at least minQty units of the category;
    an order that does not gets 422 ORDER_RULE_VIOLATION."""
    return service.add_order_rule(body.category, body.minQty)


@router.delete("/order-rules/{rule_id}", response_model=schemas.OrderRuleOut,
               responses=errors(400, 401, 403, 404), tags=["staff"])
def remove_order_rule(rule_id: str = Path(pattern=ENTRY_ID),
                      user: User = Depends(require_role("staff"))):
    """Switch a rule off."""
    return service.remove_order_rule(int(rule_id))


@router.get("/staff/orders", response_model=schemas.StaffOrderListResponse,
            responses=errors(401, 403), tags=["staff"])
def orders_in_progress(user: User = Depends(require_role("staff"))):
    """The pickup queue: paid orders not picked up yet, oldest first."""
    return service.orders_in_progress()


@router.post("/staff/orders/{order_id}/advance", response_model=schemas.StaffOrder,
             responses=errors(400, 401, 403, 404, 409), tags=["staff"])
def advance_order(order_id: str = Path(pattern=schemas.ID_PATTERN),
                  user: User = Depends(require_role("staff"))):
    """Move a paid order one pickup step on: PAID -> PREPARING -> READY -> PICKED_UP."""
    return service.advance_order(order_id)


@router.get("/staff/orders-needing-attention", response_model=schemas.AttentionListResponse,
            responses=errors(401, 403), tags=["staff"])
def orders_needing_attention(user: User = Depends(require_role("staff"))):
    """Orders that automatic handling could not settle, oldest first: a refund
    that failed after every retry, or a payment whose outcome is unknown."""
    return service.orders_needing_attention()


@router.post("/items/{item_id}/bonus-gifts", response_model=schemas.BonusGiftsResponse,
             responses=errors(400, 401, 403, 404, 422), tags=["staff"])
def add_bonus_gifts(body: schemas.BonusGiftsRequest,
                    item_id: str = Path(pattern=schemas.ID_PATTERN),
                    user: User = Depends(require_role("staff"))):
    """Add stock to a combo's gift, now or (with releaseAt) at a later time. For a
    combo with exactly one gift; otherwise use POST /gifts/{id}/stock."""
    return service.add_bonus_gifts(item_id, body.quantity, body.releaseAt)


@router.get("/gifts", response_model=schemas.GiftListResponse,
            responses=errors(401, 403), tags=["staff"])
def list_gifts(user: User = Depends(require_role("staff"))):
    """Every bonus gift: stock, how many wait, the next scheduled stock."""
    return service.list_gifts()


@router.post("/gifts", status_code=201, response_model=schemas.GiftOut,
             responses=errors(400, 401, 403, 409), tags=["staff"])
def add_gift(body: schemas.NewGiftRequest, user: User = Depends(require_role("staff"))):
    """Add a bonus gift; combos link it with POST /items (gifts)."""
    return service.add_gift(body.id, body.name, body.quantity, body.clearWaitlistOnRestock)


@router.post("/gifts/{gift_id}/stock", response_model=schemas.GiftStockResponse,
             responses=errors(400, 401, 403, 404), tags=["staff"])
def add_gift_stock(body: schemas.BonusGiftsRequest,
                   gift_id: str = Path(pattern=schemas.ID_PATTERN),
                   user: User = Depends(require_role("staff"))):
    """Add stock to a gift, now or (with releaseAt) later. It goes to the gift's
    waitlist first, unless the gift clears its waitlist on restock."""
    return service.add_gift_stock(gift_id, body.quantity, body.releaseAt)
