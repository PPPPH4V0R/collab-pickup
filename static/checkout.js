// Checkout: review the cart, place the order, then wait for the payment,
// which the payment worker makes in the background. With ?claim=<entry id>
// it checks out the one unit held for me on the waitlist instead.

let menu = [];                                   // items from GET /menu
const cart = JSON.parse(sessionStorage.getItem("cart") || "{}");   // itemId -> qty
const cartChoices = JSON.parse(sessionStorage.getItem("cartChoices") || "{}");
const resultBox = document.getElementById("result");
const claimId = new URLSearchParams(location.search).get("claim");

function itemName(itemId) {
  const item = menu.find(i => i.id === itemId);
  return item ? item.name : itemId;
}

// ---------- the summary ----------

async function showSummary() {
  const r = await api("GET", "/menu");
  menu = r.data.items;
  if (claimId) return showHeldUnit(r.data.readyIfOrderedNow);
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
    return `<li><span>${cart[id]} × ${esc(item.name)}${choiceText(cartChoices[id], itemName)}${gift}</span>` +
           `<span>$${lineTotal.toFixed(2)}</span></li>`;
  }).join("");
  document.getElementById("total").textContent = `CAD ${total.toFixed(2)}`;
  document.getElementById("ready-at").textContent = formatClock(r.data.readyIfOrderedNow);
  document.getElementById("pickup-name").textContent = sessionStorage.getItem("username");
}

// The unit held for me: one line, and until when it is held.
async function showHeldUnit(readyIfOrderedNow) {
  const r = await api("GET", "/waitlist");
  const entry = r.data.entries.find(e => e.entryId === claimId && e.status === "OFFERED");
  if (!entry) {
    showAlert(resultBox, "err", "This item is no longer held for you.");
    document.getElementById("place").disabled = true;
    return;
  }
  const item = menu.find(i => i.id === entry.itemId) || { name: entry.itemId, price: "0" };
  document.getElementById("lines").innerHTML =
    `<li><span>1 × ${esc(item.name)}</span><span>$${Number(item.price).toFixed(2)}</span></li>`;
  document.getElementById("total").textContent = `CAD ${Number(item.price).toFixed(2)}`;
  document.getElementById("ready-at").textContent = formatClock(readyIfOrderedNow);
  document.getElementById("pickup-name").textContent = sessionStorage.getItem("username");
  document.getElementById("held-until").textContent = formatClock(entry.heldUntil);
  document.querySelectorAll(".held").forEach(e => e.classList.remove("hidden"));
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
  // A line only carries choices when one differs from the default.
  const lines = Object.keys(cart).map(itemId => cartChoices[itemId]
    ? { itemId, qty: cart[itemId], choices: cartChoices[itemId] }
    : { itemId, qty: cart[itemId] });
  const r = claimId
    ? await api("POST", `/waitlist/${encodeURIComponent(claimId)}/claim`)
    : await api("POST", "/orders", {
        body: { lines },
        headers: { "Idempotency-Key": idempotencyKey },
      });
  if (!r.ok) {
    showAlert(resultBox, "err", orderErrorText(r.data));
    button.disabled = false;
    return;
  }
  if (!claimId) {
    sessionStorage.removeItem("cart");
    sessionStorage.removeItem("cartChoices");
  }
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
