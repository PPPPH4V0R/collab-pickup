// Customer site: menu, cart, my orders and cancelling them. Orders are placed
// on the checkout page.

let menu = [];             // items from GET /menu
let cart = JSON.parse(sessionStorage.getItem("cart") || "{}");   // itemId -> quantity

const resultBox = document.getElementById("result");

function itemName(itemId) {
  const item = menu.find(i => i.id === itemId);
  return item ? item.name : itemId;
}

// ---------- menu ----------

async function loadMenu() {
  const r = await api("GET", "/menu");
  menu = r.data.items;
  renderMenu();
  renderCart();
}

// "Next batch: 2:00 p.m. · 01:23:45"; the countdown ticks every second.
function nextBatchText(item) {
  if (!item.nextRelease) return "";
  return `<div class="next-batch">Next batch: ${esc(formatWhen(item.nextRelease))} · ` +
         `<span class="countdown" data-until="${esc(item.nextRelease)}">` +
         `${countdownText(item.nextRelease)}</span></div>`;
}

function stockText(item) {
  if (item.available === null) return "";
  if (item.available === 0) return `<span class="pill">Sold out</span>`;
  return `<span class="pill ${item.available <= 3 ? "warn" : "ok"}">${item.available} left</span>`;
}

// A single item that is sold out shows when the next batch opens.
function singleNextBatch(item) {
  return item.kind === "single" && item.available === 0 ? nextBatchText(item) : "";
}

// A combo shows its gift; where the gift has run out, or the combo itself
// is sold out, it also shows when its items' next batch opens.
function giftText(item) {
  if (item.kind !== "combo") return "";
  const soldOut = item.available === 0;
  if (item.bonusAvailable && !soldOut) return `<div class="gift ok">Comes with a bonus gift</div>`;
  const gift = item.bonusAvailable ? "" : `<div class="gift out">Bonus gifts have run out</div>`;
  return gift + nextBatchText(item);
}

let reloading = false;
setInterval(async () => {
  const counters = [...document.querySelectorAll(".countdown")];
  counters.forEach(c => c.textContent = countdownText(c.dataset.until));
  // A batch just opened: fetch the menu again to show the new stock.
  if (!reloading && counters.some(c => new Date(c.dataset.until) <= Date.now())) {
    reloading = true;
    await loadMenu();
    reloading = false;
  }
}, 1000);

function renderMenu() {
  document.getElementById("menu").innerHTML = menu.map(item => {
    const soldOut = item.available === 0;
    const parts = (item.components || [])
      .map(c => `${c.qty} × ${esc(itemName(c.itemId))}`).join(" + ");
    return `
      <div class="card item-card ${soldOut ? "sold-out" : ""}">
        <div class="top">
          <h3>${esc(item.name)}</h3>
          <span class="price">$${esc(item.price)}</span>
        </div>
        <div class="row">${stockText(item)}</div>
        ${singleNextBatch(item)}
        ${parts ? `<div class="facts">${parts}</div>` : ""}
        ${giftText(item)}
        <div class="stepper">
          <button class="secondary" data-step="-1" data-item="${esc(item.id)}" ${soldOut ? "disabled" : ""}>−</button>
          <input type="number" min="0" max="50" value="${cart[item.id] || 0}"
                 data-qty="${esc(item.id)}" ${soldOut ? "disabled" : ""} aria-label="Quantity">
          <button class="secondary" data-step="1" data-item="${esc(item.id)}" ${soldOut ? "disabled" : ""}>+</button>
        </div>
      </div>`;
  }).join("");
}

// One listener for every + / − button and quantity box on the menu.
document.getElementById("menu").addEventListener("click", event => {
  const button = event.target.closest("button[data-step]");
  if (!button) return;
  setQty(button.dataset.item, (cart[button.dataset.item] || 0) + Number(button.dataset.step));
  renderMenu();
});

document.getElementById("menu").addEventListener("change", event => {
  if (event.target.dataset.qty) setQty(event.target.dataset.qty, Number(event.target.value));
});

function setQty(itemId, qty) {
  qty = Math.max(0, Math.min(50, Math.floor(qty) || 0));
  if (qty === 0) delete cart[itemId];
  else cart[itemId] = qty;
  saveCart();
  renderCart();
}

// The cart lives in sessionStorage so the checkout page can read it.
function saveCart() {
  sessionStorage.setItem("cart", JSON.stringify(cart));
}

// ---------- cart ----------

function renderCart() {
  const ids = Object.keys(cart);
  let total = 0;
  document.getElementById("cart-lines").innerHTML = ids.length === 0
    ? `<li class="muted">Your cart is empty.</li>`
    : ids.map(id => {
        const item = menu.find(i => i.id === id);
        const lineTotal = item ? Number(item.price) * cart[id] : 0;
        total += lineTotal;
        return `<li><span>${cart[id]} × ${esc(itemName(id))}</span><span>$${lineTotal.toFixed(2)}</span></li>`;
      }).join("");
  document.getElementById("cart-total").textContent = `CAD ${total.toFixed(2)}`;
  document.getElementById("place").disabled = ids.length === 0;
}

document.getElementById("clear").addEventListener("click", () => {
  cart = {};
  saveCart();
  renderMenu();
  renderCart();
});

// ---------- checkout ----------

document.getElementById("place").addEventListener("click", () => {
  saveCart();
  location.href = "/checkout";
});

// ---------- my orders ----------

const STATUS = {
  PENDING_PAYMENT: { label: "Awaiting payment", pill: "warn" },
  PAID: { label: "Paid", pill: "ok" },
  PREPARING: { label: "Preparing", pill: "warn" },
  READY: { label: "Ready for pickup", pill: "ok" },
  PICKED_UP: { label: "Picked up", pill: "" },
  FAILED: { label: "Payment failed", pill: "err" },
  EXPIRED: { label: "Expired", pill: "" },
  CANCELLED: { label: "Cancelled", pill: "" },
  REFUNDED: { label: "Refunded", pill: "" },
};

let orders = [];           // from GET /orders

async function loadOrders() {
  const r = await api("GET", "/orders");
  orders = r.data.orders;
  document.getElementById("orders").innerHTML = orders.length === 0
    ? `<div class="card empty">No orders yet.</div>`
    : orders.map(orderCard).join("");
  const ready = document.getElementById("ready");
  if (orders.some(o => o.status === "READY")) showAlert(ready, "ok", "Your order is ready for pickup.");
  else hideAlert(ready);
}

// Payment, refunds and the kitchen move orders on their own. Look again
// every few seconds while an order is still on its way, and for a minute
// after placing or cancelling one.
const ON_ITS_WAY = ["PENDING_PAYMENT", "PAID", "PREPARING", "READY"];
let watchUntil = 0;

function watchOrders() {
  watchUntil = Date.now() + 60000;
}

setInterval(async () => {
  const waiting = orders.some(o => ON_ITS_WAY.includes(o.status));
  if (document.hidden || (!waiting && Date.now() > watchUntil)) return;
  const before = orders.map(o => o.status).join();
  await loadOrders();
  if (orders.map(o => o.status).join() !== before) await loadMenu();   // stock may be back
}, 3000);

function orderCard(o) {
  const pending = o.status === "PENDING_PAYMENT";
  const cancellable = pending || o.status === "PAID";
  const status = STATUS[o.status] || { label: o.status, pill: "" };
  // An order that will not go ahead gave its gifts back: show them only otherwise.
  const goesAhead = ON_ITS_WAY.includes(o.status) || o.status === "PICKED_UP";
  const gift = !goesAhead || o.bonus.length === 0 ? ""
    : o.bonus.every(b => b.included) ? "Included"
    : o.bonus.some(b => b.included) ? "Partly included" : "Ran out";
  return `
    <div class="card">
      <div class="order-head">
        <div class="row">
          <strong>${esc(formatTime(o.createdAt))}</strong>
          <span class="pill ${status.pill}">${esc(status.label)}</span>
        </div>
        <div class="row">
          <strong>${esc(o.currency)} ${esc(o.total)}</strong>
          ${cancellable ? `<button class="danger small" data-cancel="${esc(o.orderId)}">Cancel</button>` : ""}
        </div>
      </div>
      <div class="order-body">
        <div><h4>Items</h4><ul>${o.lines.map(l =>
          `<li>${l.qty} × ${esc(itemName(l.itemId))}</li>`).join("")}</ul></div>
        ${gift ? `<div><h4>Bonus gift</h4>${gift}</div>` : ""}
        ${pending ? `<div><h4>Pay by</h4>${esc(formatTime(o.paymentDueBy))}</div>` : ""}
        ${["PENDING_PAYMENT", "PAID", "PREPARING"].includes(o.status)
          ? `<div><h4>Ready around</h4>${esc(formatClock(o.readyBy))}</div>` : ""}
      </div>
    </div>`;
}

document.getElementById("orders").addEventListener("click", async event => {
  const button = event.target.closest("button[data-cancel]");
  if (!button) return;
  if (!confirm("Cancel this order?")) return;
  button.disabled = true;
  const r = await api("POST", `/orders/${button.dataset.cancel}/cancel`);
  if (r.ok) showAlert(resultBox, "ok", "Your order has been cancelled.");
  else showAlert(resultBox, "err", errorText(r.data));
  await Promise.all([loadMenu(), loadOrders()]);
  watchOrders();
});

// ---------- start ----------

if (requireRole("customer", "/login")) {
  loadMenu().then(loadOrders);
}
