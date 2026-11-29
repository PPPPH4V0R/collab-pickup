// Checkout: review the cart, place the order, then wait for the payment,
// which the payment worker makes in the background.

let menu = [];                                   // items from GET /menu
const cart = JSON.parse(sessionStorage.getItem("cart") || "{}");   // itemId -> qty
const resultBox = document.getElementById("result");

function itemName(itemId) {
  const item = menu.find(i => i.id === itemId);
  return item ? item.name : itemId;
}

// ---------- the summary ----------

async function showSummary() {
  const r = await api("GET", "/menu");
  menu = r.data.items;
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
    const gift = item.kind !== "combo" ? ""
      : item.bonusAvailable ? `<div class="gift ok">Comes with a bonus gift</div>`
      : `<div class="gift out">Bonus gifts have run out</div>`;
    return `<li><span>${cart[id]} × ${esc(item.name)}${gift}</span>` +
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

document.getElementById("place").addEventListener("click", async () => {
  const button = document.getElementById("place");
  button.disabled = true;
  hideAlert(resultBox);
  const lines = Object.keys(cart).map(itemId => ({ itemId, qty: cart[itemId] }));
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
  waitForPayment(r.data.orderId);
});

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
