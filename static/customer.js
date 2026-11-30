// Customer site: menu, cart, my orders and cancelling them. Orders are placed
// on the checkout page.

let menu = [];             // items from GET /menu
let cart = JSON.parse(sessionStorage.getItem("cart") || "{}");   // itemId -> quantity
// A combo's choices, only where they differ from the default: itemId -> {slot: itemId}
let cartChoices = JSON.parse(sessionStorage.getItem("cartChoices") || "{}");

const resultBox = document.getElementById("result");

function itemName(itemId) {
  return nameOf(itemId);
}

// ---------- menu ----------

async function loadMenu() {
  const r = await api("GET", "/menu");
  menu = r.data.items;
  rememberNames(menu);
  dropWhatLeftTheMenu();
  renderMenu();
  renderCart();
}

// An item hidden since it was put in the cart can no longer be ordered.
function dropWhatLeftTheMenu() {
  Object.keys(cart).filter(id => !menu.some(i => i.id === id)).forEach(id => {
    delete cart[id];
    delete cartChoices[id];
  });
  saveCart();
}

// "Next batch: 2:00 p.m. · 01:23:45"; the countdown ticks every second.
function nextReleaseText(label, iso) {
  return `${label}: ${esc(formatWhen(iso))} · ` +
         `<span class="countdown" data-until="${esc(iso)}">${countdownText(iso)}</span>`;
}

function stockText(item) {
  if (item.available === null) return "";
  if (item.available === 0) return `<span class="pill">Sold out</span>`;
  return `<span class="pill ${item.available <= 3 ? "warn" : "ok"}">${item.available} left</span>`;
}

// A single item that is sold out shows when its own next batch opens.
function singleNextBatch(item) {
  if (item.kind !== "single" || item.available !== 0 || !item.nextRelease) return "";
  return `<div class="next-batch">${nextReleaseText("Next batch", item.nextRelease)}</div>`;
}

// A combo shows its gifts by name. When one has run out and more are
// scheduled, the same line says when: that is the gifts' own release,
// never its items' next batch.
function giftText(item) {
  const text = item.kind === "combo" ? comboGiftText(item) : "";
  if (!text) return "";
  if (item.bonusAvailable) {
    return item.available === 0 ? "" : `<div class="gift ok">${text}</div>`;
  }
  const next = item.nextRelease
    ? `<span class="next-batch"> · ${nextReleaseText("More", item.nextRelease)}</span>` : "";
  return `<div class="gift out">${text}${next}</div>`;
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
        ${choiceSelects(item)}
        <div class="stepper">
          <button class="secondary" data-step="-1" data-item="${esc(item.id)}" ${soldOut ? "disabled" : ""}>−</button>
          <input type="number" min="0" max="50" value="${cart[item.id] || 0}"
                 data-qty="${esc(item.id)}" ${soldOut ? "disabled" : ""} aria-label="Quantity">
          <button class="secondary" data-step="1" data-item="${esc(item.id)}" ${soldOut ? "disabled" : ""}>+</button>
        </div>
      </div>`;
  }).join("");
}

// One listener for every + / − button on the menu.
document.getElementById("menu").addEventListener("click", event => {
  const button = event.target.closest("button[data-step]");
  if (!button) return;
  setQty(button.dataset.item, (cart[button.dataset.item] || 0) + Number(button.dataset.step));
  renderMenu();
});

// ---------- the gift waitlist ----------

let waitlist = [];         // my combo units waiting for a gift, from GET /waitlist

async function loadWaitlist() {
  const r = await api("GET", "/waitlist");
  waitlist = r.data.entries;
}

document.getElementById("menu").addEventListener("change", event => {
  const box = event.target;
  if (box.dataset.qty) setQty(box.dataset.qty, Number(box.value));
  if (box.dataset.slot) chooseItem(box.dataset.combo, box.dataset.slot, box.value);
});

// ---------- combo choices ----------

// One select per slot of a combo (e.g. the drink), set to the default.
function choiceSelects(item) {
  return (item.choices || []).map(c => {
    const picked = (cartChoices[item.id] || {})[c.slot] || c.default;
    return `<label class="choice">${esc(c.slot[0].toUpperCase() + c.slot.slice(1))}
      <select data-combo="${esc(item.id)}" data-slot="${esc(c.slot)}">${c.options.map(o =>
        `<option value="${esc(o)}" ${o === picked ? "selected" : ""}>${esc(itemName(o))}</option>`
      ).join("")}</select></label>`;
  }).join("");
}

// Remember only choices that differ from the default, so an order without
// changes is the same request as before choices existed.
function chooseItem(comboId, slot, itemId) {
  const combo = menu.find(i => i.id === comboId);
  const choices = { ...(cartChoices[comboId] || {}) };
  if (combo.choices.find(c => c.slot === slot).default === itemId) delete choices[slot];
  else choices[slot] = itemId;
  if (Object.keys(choices).length) cartChoices[comboId] = choices;
  else delete cartChoices[comboId];
  saveCart();
  renderCart();
}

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
  sessionStorage.setItem("cartChoices", JSON.stringify(cartChoices));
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
        return `<li><span>${cart[id]} × ${esc(itemName(id))}${choiceText(cartChoices[id], itemName)}</span>` +
               `<span>$${lineTotal.toFixed(2)}</span></li>`;
      }).join("");
  document.getElementById("cart-total").textContent = `CAD ${total.toFixed(2)}`;
  document.getElementById("place").disabled = ids.length === 0;
}

document.getElementById("clear").addEventListener("click", () => {
  cart = {};
  cartChoices = {};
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
  rememberLineNames(orders);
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
  await loadWaitlist();
  await loadOrders();
  if (orders.map(o => o.status).join() !== before) await loadMenu();   // stock may be back
}, 3000);

function orderCard(o) {
  const pending = o.status === "PENDING_PAYMENT";
  const cancellable = pending || o.status === "PAID";
  const status = STATUS[o.status] || { label: o.status, pill: "" };
  // An order that will not go ahead gave its gifts back: show them only otherwise.
  const goesAhead = ON_ITS_WAY.includes(o.status) || o.status === "PICKED_UP";
  const gift = !goesAhead || o.bonus.length === 0 ? "" : giftLines(o);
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
          `<li>${l.qty} × ${esc(itemName(l.itemId))}${choiceText(l.choices, itemName)}</li>`).join("")}</ul></div>
        ${gift ? `<div><h4>Gifts</h4><ul class="gifts">${gift}</ul></div>` : ""}
        ${pending ? `<div><h4>Pay by</h4>${esc(formatTime(o.paymentDueBy))}</div>` : ""}
        ${["PENDING_PAYMENT", "PAID", "PREPARING"].includes(o.status)
          ? `<div><h4>Ready around</h4>${esc(formatClock(o.readyBy))}</div>` : ""}
      </div>
    </div>`;
}

// One line per gift: included, on its waitlist (with Leave), or ran out.
function giftLines(o) {
  const entries = waitlist.filter(e => e.orderId === o.orderId);
  return o.bonus.map(b => {
    const name = esc(b.giftName || "Gift");
    if (b.included) return `<li>${name}</li>`;
    if (!b.waiting) return `<li>${name} · ran out</li>`;
    const i = entries.findIndex(e => e.giftId === b.giftId);
    const entry = i < 0 ? null : entries.splice(i, 1)[0];
    const place = b.ahead === 0 ? "you're next" : `${b.ahead} ahead of you`;
    return `<li>${name} · on the waitlist, ${place}` +
      (entry ? ` <button class="secondary small" data-leave="${esc(entry.entryId)}">Leave</button>` : "") +
      `</li>`;
  }).join("");
}

document.getElementById("orders").addEventListener("click", async event => {
  const leave = event.target.closest("button[data-leave]");
  if (leave) {
    leave.disabled = true;
    const r = await api("DELETE", `/waitlist/${leave.dataset.leave}`);
    if (!r.ok) showAlert(resultBox, "err", errorText(r.data));
    await loadWaitlist();
    await loadOrders();
    return;
  }
  const button = event.target.closest("button[data-cancel]");
  if (!button) return;
  if (!confirm("Cancel this order?")) return;
  button.disabled = true;
  const r = await api("POST", `/orders/${button.dataset.cancel}/cancel`);
  if (r.ok) showAlert(resultBox, "ok", "Your order has been cancelled.");
  else showAlert(resultBox, "err", errorText(r.data));
  await loadWaitlist();
  await Promise.all([loadMenu(), loadOrders()]);
  watchOrders();
});

// ---------- start ----------

if (requireRole("customer", "/login")) {
  Promise.all([loadWaitlist(), loadMenu()]).then(loadOrders);
}
