// Checkout: review the cart, place the order, then wait for the payment,
// which the payment worker makes in the background. If a combo's bonus
// gifts have run out, the customer is asked first whether to wait for one.

let menu = [];                                   // items from GET /menu
const cart = JSON.parse(sessionStorage.getItem("cart") || "{}");   // itemId -> qty
const cartChoices = JSON.parse(sessionStorage.getItem("cartChoices") || "{}");
const resultBox = document.getElementById("result");

function itemName(itemId) {
  return nameOf(itemId);
}

// ---------- the summary ----------

async function showSummary() {
  const r = await api("GET", "/menu");
  menu = r.data.items;
  rememberNames(menu);
  // An item hidden since it was put in the cart can no longer be ordered.
  Object.keys(cart).filter(id => !menu.some(i => i.id === id)).forEach(id => {
    delete cart[id];
    delete cartChoices[id];
  });
  sessionStorage.setItem("cart", JSON.stringify(cart));
  sessionStorage.setItem("cartChoices", JSON.stringify(cartChoices));
  const ids = Object.keys(cart);
  if (ids.length === 0) {
    location.href = "/customer";
    return;
  }
  let total = 0;
  document.getElementById("lines").innerHTML = ids.map(id => {
    const item = menu.find(i => i.id === id) || { name: id, price: "0", kind: "single" };
    const lineTotal = Number(item.price) * cart[id];
    total += lineTotal;
    const text = item.kind === "combo" ? comboGiftText(item) : "";
    const gift = !text ? "" : `<div class="gift ${item.bonusAvailable ? "ok" : "out"}">${text}</div>`;
    return `<li><span>${cart[id]} × ${esc(item.name)}${choiceText(cartChoices[id], itemName)}${gift}</span>` +
           `<span>$${lineTotal.toFixed(2)}</span></li>`;
  }).join("");
  document.getElementById("total").textContent = `CAD ${total.toFixed(2)}`;
  document.getElementById("ready-at").textContent = formatClock(r.data.readyIfOrderedNow);
  document.getElementById("pickup-name").textContent = sessionStorage.getItem("username");
}

document.getElementById("back").addEventListener("click", () => location.href = "/customer");
document.getElementById("to-orders").addEventListener("click", () => location.href = "/customer");

// ---------- placing the order ----------

// One Idempotency-Key for this checkout: pressing the button again after a
// network error resends the same request and can never place two orders.
const idempotencyKey = newIdempotencyKey();

// Combos in the cart that have run out of one of their gifts.
function giftlessCombos() {
  return Object.keys(cart).map(id => menu.find(i => i.id === id))
    .filter(item => item && item.kind === "combo" && !item.bonusAvailable
            && giftsRunOut(item).length > 0);
}

document.getElementById("place").addEventListener("click", () => {
  const combos = giftlessCombos();
  if (combos.length === 0) placeOrder(false);
  else askAboutWaitlist(combos);
});

// Before ordering a combo that ran out of a gift: offer that gift's
// waitlist. One paragraph per gift, however many combos in the cart come
// with it: they all share its stock and its line.
function askAboutWaitlist(combos) {
  const gifts = new Map();
  combos.forEach(c => giftsRunOut(c).forEach(g => gifts.set(g.giftId, g)));
  document.getElementById("gift-dialog-text").innerHTML = [...gifts.values()].map(g => {
    const ahead = g.waiting === 0 ? "Nobody is waiting yet."
      : `${g.waiting} ${g.waiting === 1 ? "person is" : "people are"} ahead of you.`;
    const restock = g.clearedOnRestock
      ? "A restock clears this waitlist."
      : "Restocks go to the waitlist first.";
    return `<p><strong>${esc(g.name)}</strong> has run out. ${ahead} ${restock}</p>`;
  }).join("") + `<p class="muted">Gifts from cancelled orders go to the waitlist in order.</p>`;
  document.getElementById("gift-dialog").classList.remove("hidden");
}

document.getElementById("join-waitlist").addEventListener("click", () => placeOrder(true));
document.getElementById("no-waitlist").addEventListener("click", () => placeOrder(false));

async function placeOrder(waitForGift) {
  document.getElementById("gift-dialog").classList.add("hidden");
  const button = document.getElementById("place");
  button.disabled = true;
  hideAlert(resultBox);
  const waiting = new Set(waitForGift ? giftlessCombos().map(c => c.id) : []);
  // A line only carries choices when one differs from the default, and
  // waitForGift only when the customer joined the waitlist.
  const lines = Object.keys(cart).map(itemId => ({
    itemId, qty: cart[itemId],
    ...(cartChoices[itemId] ? { choices: cartChoices[itemId] } : {}),
    ...(waiting.has(itemId) ? { waitForGift: true } : {}),
  }));
  const r = await api("POST", "/orders", {
    body: { lines },
    headers: { "Idempotency-Key": idempotencyKey },
  });
  if (!r.ok) {
    showAlert(resultBox, "err", orderErrorText(r.data));
    button.disabled = false;
    return;
  }
  sessionStorage.removeItem("cart");
  sessionStorage.removeItem("cartChoices");
  waitForPayment(r.data.orderId);
}

// The page asks every second until the payment worker has an answer.
function waitForPayment(orderId) {
  document.getElementById("summary").classList.add("hidden");
  document.getElementById("payment").classList.remove("hidden");
  const timer = setInterval(async () => {
    const r = await api("GET", `/orders/${orderId}`);
    if (!r.ok || r.data.status === "PENDING_PAYMENT") return;
    clearInterval(timer);
    const paid = r.data.status === "PAID";
    document.getElementById("payment-title").textContent =
      paid ? "Payment received" : "Payment failed";
    document.getElementById("payment-text").textContent = paid
      ? `Your order will be ready around ${formatClock(r.data.readyBy)}`
      : "The payment did not go through.";
  }, 1000);
}

// One sentence for the customer. For "sold out" and "too many" the item's
// name makes the server's message clearer.
function orderErrorText(data) {
  const e = data.error || {};
  const d = e.details || {};
  if (e.code === "SOLD_OUT") {
    return d.available === 0
      ? `${itemName(d.itemId)} is sold out right now.`
      : `Only ${d.available} ${itemName(d.itemId)} left.`;
  }
  if (e.code === "PER_ORDER_LIMIT") {
    return `At most ${d.limit} ${itemName(d.itemId)} per order.`;
  }
  return errorText(data);
}

// ---------- start ----------

if (requireRole("customer", "/login")) {
  showSummary();
}
