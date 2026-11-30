// Staff site: inventory, release batches, gifts, new items and combos.

let menu = [];                     // items from GET /menu
let gifts = [];                    // gifts from GET /gifts
const resultBox = document.getElementById("result");

function itemName(itemId) {
  const item = menu.find(i => i.id === itemId);
  return item ? item.name : itemId;
}

// ---------- inventory ----------

async function loadInventory() {
  const r = await api("GET", "/menu");
  menu = r.data.items;
  document.getElementById("inventory").innerHTML = menu.map(i => `
    <tr>
      <td><strong>${esc(i.name)}</strong><br><span class="mono muted">${esc(i.id)}</span>
        ${i.components ? `<br><span class="muted small">${i.components
          .map(c => `${c.qty} × ${esc(itemName(c.itemId))}`).join(" + ")}</span>` : ""}</td>
      <td>${i.kind === "combo" ? `<span class="pill brand">Combo</span>`
            : i.available === null ? `<span class="pill">Unlimited</span>`
            : `<span class="pill">Limited</span>`}</td>
      <td class="num">$${esc(i.price)}</td>
      <td class="num">${i.perOrderLimit ?? "—"}</td>
      <td class="num">${i.available === null ? "—"
            : i.available === 0 ? `<span class="pill err">Sold out</span>` : i.available}</td>
      <td class="num"><span class="next-gifts">${i.kind === "combo" && i.gifts.length
          ? giftNames(i.gifts) : "—"}</span></td>
    </tr>`).join("");
  fillSelect("batch-item", menu.filter(i => i.kind === "single" && i.available !== null));
  document.querySelectorAll("#components select").forEach(s => fillSelect(s, singles()));
}

function singles() {
  return menu.filter(i => i.kind === "single");
}

// Refill a <select> with items, keeping the current choice if it still exists.
function fillSelect(selectOrId, items) {
  const select = typeof selectOrId === "string" ? document.getElementById(selectOrId) : selectOrId;
  const chosen = select.value;
  select.innerHTML = items.map(i => `<option value="${esc(i.id)}">${esc(i.name)}</option>`).join("");
  if (items.some(i => i.id === chosen)) select.value = chosen;
}

document.getElementById("refresh").addEventListener("click", () => {
  loadInventory();
  loadGifts();
  loadAttention();
  loadQueue();
});

// ---------- order rules ----------

const CATEGORY_NOUN = { drink: "drink", food: "food item", other: "other item" };

function ruleText(r) {
  return `At least ${r.minQty} ${CATEGORY_NOUN[r.category]}${r.minQty > 1 ? "s" : ""} per order`;
}

async function loadRules() {
  const r = await api("GET", "/order-rules");
  document.getElementById("rules").innerHTML = r.data.rules.length === 0
    ? `<li class="muted">No rules.</li>`
    : r.data.rules.map(rule => `
      <li><span>${esc(ruleText(rule))}</span>
        <button class="secondary small" data-remove-rule="${esc(rule.ruleId)}">Remove</button></li>`).join("");
}

document.getElementById("rules").addEventListener("click", async event => {
  const button = event.target.closest("button[data-remove-rule]");
  if (!button) return;
  button.disabled = true;
  const r = await api("DELETE", `/order-rules/${button.dataset.removeRule}`);
  if (!r.ok) showAlert(resultBox, "err", errorText(r.data));
  await loadRules();
});

document.getElementById("rule-form").addEventListener("submit", async event => {
  event.preventDefault();
  await submit(event.submitter, "POST", "/order-rules", {
    category: document.getElementById("rule-category").value,
    minQty: Number(document.getElementById("rule-qty").value),
  }, rule => `${ruleText(rule)} added.`);
  await loadRules();
});

// ---------- the pickup queue: paid orders, one step at a time ----------

const QUEUE_STEP = {
  PAID: { label: "Paid", pill: "ok", next: "Start preparing" },
  PREPARING: { label: "Preparing", pill: "warn", next: "Ready for pickup" },
  READY: { label: "Ready", pill: "brand", next: "Picked up" },
};

async function loadQueue() {
  const r = await api("GET", "/staff/orders");
  const orders = r.data.orders;
  document.getElementById("queue").innerHTML = orders.length === 0
    ? `<tr><td colspan="7" class="empty">No orders to prepare.</td></tr>`
    : orders.map(o => {
        const step = QUEUE_STEP[o.status];
        const give = giveText(o.bonus);
        return `
      <tr>
        <td>${esc(formatTime(o.createdAt))}</td>
        <td>${esc(o.customer)}</td>
        <td>${o.lines.map(l => `${l.qty} × ${esc(itemName(l.itemId))}${choiceText(l.choices, itemName)}`).join("<br>")}</td>
        <td>${give || "—"}</td>
        <td>${esc(formatClock(o.readyBy))}</td>
        <td><span class="pill ${step.pill}">${step.label}</span></td>
        <td><button class="small" data-advance="${esc(o.orderId)}">${step.next}</button></td>
      </tr>`;
      }).join("");
}

// The gifts to hand over with an order, one pill per gift: "Give 2 × Hero sticker".
function giveText(bonus) {
  const count = new Map();
  bonus.filter(b => b.included).forEach(b => count.set(b.giftName, (count.get(b.giftName) || 0) + 1));
  return [...count].map(([name, n]) =>
    `<span class="pill brand">Give ${n > 1 ? `${n} × ` : ""}${esc(name)}</span>`).join("<br>");
}

document.getElementById("queue").addEventListener("click", async event => {
  const button = event.target.closest("button[data-advance]");
  if (!button) return;
  button.disabled = true;
  const r = await api("POST", `/staff/orders/${button.dataset.advance}/advance`);
  if (!r.ok) showAlert(resultBox, "err", errorText(r.data));
  await loadQueue();
});

// New paid orders arrive on their own: look again every few seconds.
setInterval(() => {
  if (!document.hidden) loadQueue();
}, 5000);

// ---------- orders needing attention: refunds that failed, payments not confirmed ----------

const STATUS_LABEL = { CANCELLED: "Cancelled", EXPIRED: "Expired", FAILED: "Payment failed" };

async function loadAttention() {
  const r = await api("GET", "/staff/orders-needing-attention");
  const orders = r.data.orders;
  document.getElementById("attention").innerHTML = orders.length === 0
    ? `<tr><td colspan="7" class="empty">Nothing needs attention.</td></tr>`
    : orders.map(o => `
      <tr>
        <td>${esc(formatTime(o.createdAt))}</td>
        <td>${esc(o.customer)}</td>
        <td>${o.chargeId ? "Refund failed" : "Payment not confirmed"}</td>
        <td><span class="pill err">${esc(STATUS_LABEL[o.status] || o.status)}</span></td>
        <td class="num">${esc(o.currency)} ${esc(o.total)}</td>
        <td class="mono">${esc(o.orderId)}</td>
        <td class="mono">${o.chargeId ? esc(o.chargeId) : "—"}</td>
      </tr>`).join("");
}

// After every staff action: show the result, then refresh what it may have
// changed. New gift stock can go straight to waiting orders, so the pickup
// queue is refreshed too, not only on its next poll.
async function submit(button, method, path, body, successText) {
  button.disabled = true;
  const r = await api(method, path, { body });
  button.disabled = false;
  if (r.ok) showAlert(resultBox, "ok", successText(r.data));
  else showAlert(resultBox, "err", staffErrorText(r.data));
  await Promise.all([loadInventory(), loadGifts(), loadQueue()]);
  resultBox.scrollIntoView({ behavior: "smooth", block: "nearest" });
  return r.ok;
}

// INVALID_ITEM says which menu rule was broken in details.reason.
function staffErrorText(data) {
  return data.error?.details?.reason || errorText(data);
}

// ---------- release batches ----------

function setReleaseToNow() {
  const now = new Date();
  now.setMinutes(now.getMinutes() - now.getTimezoneOffset());
  document.getElementById("batch-release").value = now.toISOString().slice(0, 16);
}

document.getElementById("batch-form").addEventListener("submit", event => {
  event.preventDefault();
  const itemId = document.getElementById("batch-item").value;
  const local = document.getElementById("batch-release").value;      // local time, e.g. 2026-11-13T09:30
  submit(event.submitter, "POST", `/items/${encodeURIComponent(itemId)}/batches`, {
    releaseAt: new Date(local).toISOString(),                         // sent in UTC
    quantity: Number(document.getElementById("batch-quantity").value),
  }, b => `${b.quantity} × ${itemName(b.itemId)} ` +
          (new Date(b.releaseAt) <= new Date() ? "added and on sale now." : `go on sale ${formatTime(b.releaseAt)}.`));
});

// ---------- gifts ----------

async function loadGifts() {
  const r = await api("GET", "/gifts");
  gifts = r.data.gifts;
  document.getElementById("gift-list").innerHTML = gifts.length === 0
    ? `<li class="muted">No gifts yet.</li>`
    : gifts.map(g => {
        const notes = [g.nextQuantity ? `+${g.nextQuantity} ${esc(formatWhen(g.nextRelease))}` : "",
                       g.clearWaitlistOnRestock ? "restock clears the waitlist" : ""].filter(Boolean);
        return `
      <li><span><strong>${esc(g.name)}</strong>${notes.length
            ? `<br><span class="muted small">${notes.join(" · ")}</span>` : ""}</span>
        <span><span class="pill ${g.remaining ? "ok" : "err"}">${g.remaining} left</span>${g.waiting
            ? ` <span class="pill warn">${g.waiting} waiting</span>` : ""}</span></li>`;
      }).join("");
  const options = gifts.map(g => ({ id: g.giftId, name: g.name }));
  fillSelect("gifts-gift", options);
  document.querySelectorAll(".gift-row select").forEach(s => fillSelect(s, options));
}

document.getElementById("gifts-form").addEventListener("submit", event => {
  event.preventDefault();
  const giftId = document.getElementById("gifts-gift").value;
  const quantity = Number(document.getElementById("gifts-quantity").value);
  const local = document.getElementById("gifts-release").value;      // empty = now
  const releaseAt = local ? new Date(local) : null;
  const later = releaseAt && releaseAt > new Date();
  submit(event.submitter, "POST", `/gifts/${encodeURIComponent(giftId)}/stock`, {
    quantity,
    ...(releaseAt ? { releaseAt: releaseAt.toISOString() } : {}),
  }, g => later ? `${quantity} × ${g.name} arrive ${formatWhen(releaseAt.toISOString())}.`
         : g.waitlistCleared ? `${g.name}: waitlist cleared, ${g.toStock} added to stock.`
         : g.toWaitlist ? `${g.name}: ${g.toWaitlist} went to the waitlist, ${g.toStock} to stock.`
         : `${g.name}: ${g.remaining} in stock.`);
});

// A new gift's id comes from its name ("Hero cape" -> "gift-hero-cape").
document.getElementById("gift-form").addEventListener("submit", async event => {
  event.preventDefault();
  const name = document.getElementById("gift-name").value.trim();
  const slug = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 58);
  const ok = await submit(event.submitter, "POST", "/gifts", {
    id: `gift-${slug || "x"}`,
    name,
    quantity: Number(document.getElementById("gift-quantity").value || 0),
    clearWaitlistOnRestock: document.getElementById("gift-clear").checked,
  }, g => `${g.name} added.`);
  if (ok) event.target.reset();
});

// ---------- new item and new combo ----------

// Suggest an item ID from the name ("Pink Lemonade" -> "pink-lemonade")
// until the ID box is edited by hand.
function suggestCodeFromName(nameId, codeId) {
  const codeBox = document.getElementById(codeId);
  codeBox.addEventListener("input", () => codeBox.dataset.edited = "yes");
  document.getElementById(nameId).addEventListener("input", event => {
    if (codeBox.dataset.edited) return;
    codeBox.value = event.target.value.toLowerCase().trim()
      .replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 64);
  });
}

suggestCodeFromName("item-name", "item-id");
suggestCodeFromName("combo-name", "combo-id");

document.getElementById("item-form").addEventListener("submit", async event => {
  event.preventDefault();
  const id = document.getElementById("item-id").value.trim();
  const limit = document.getElementById("item-limit").value;
  const ok = await submit(event.submitter, "POST", "/items", {
    id,
    name: document.getElementById("item-name").value.trim(),
    kind: "single",
    category: document.getElementById("item-category").value,
    price: document.getElementById("item-price").value.trim(),
    limited: document.getElementById("item-limited").checked,
    perOrderLimit: limit ? Number(limit) : null,
  }, i => `${i.name} added.`);
  if (ok) {
    event.target.reset();
    delete document.getElementById("item-id").dataset.edited;
    document.getElementById("batch-item").value = id;     // ready for its first batch
  }
});

function addComponentRow() {
  const row = document.createElement("div");
  row.className = "component-row";
  row.innerHTML = `
    <select aria-label="Item"></select>
    <input type="number" min="1" max="20" value="1" aria-label="Quantity">
    <button type="button" class="secondary small" aria-label="Remove">✕</button>`;
  fillSelect(row.querySelector("select"), singles());
  row.querySelector("button").addEventListener("click", () => row.remove());
  document.getElementById("components").appendChild(row);
}

document.getElementById("add-component").addEventListener("click", addComponentRow);

function addComboGiftRow() {
  const row = document.createElement("div");
  row.className = "component-row gift-row";
  row.innerHTML = `
    <select aria-label="Gift"></select>
    <input type="number" min="1" max="20" value="1" aria-label="Quantity">
    <button type="button" class="secondary small" aria-label="Remove">✕</button>`;
  fillSelect(row.querySelector("select"), gifts.map(g => ({ id: g.giftId, name: g.name })));
  row.querySelector("button").addEventListener("click", () => row.remove());
  document.getElementById("combo-gift-rows").appendChild(row);
}

document.getElementById("add-combo-gift").addEventListener("click", addComboGiftRow);

document.getElementById("combo-form").addEventListener("submit", async event => {
  event.preventDefault();
  const components = [...document.querySelectorAll("#components .component-row")].map(row => ({
    itemId: row.querySelector("select").value,
    qty: Number(row.querySelector("input").value),
  }));
  const ok = await submit(event.submitter, "POST", "/items", {
    id: document.getElementById("combo-id").value.trim(),
    name: document.getElementById("combo-name").value.trim(),
    kind: "combo",
    price: document.getElementById("combo-price").value.trim(),
    components,
    gifts: [...document.querySelectorAll(".gift-row")].map(row => ({
      giftId: row.querySelector("select").value,
      qty: Number(row.querySelector("input").value),
    })),
  }, c => c.gifts.length ? `${c.name} added, with ${c.gifts.map(g => g.name).join(", ")}.`
     : `${c.name} added.`);
  if (ok) {
    event.target.reset();
    delete document.getElementById("combo-id").dataset.edited;
    document.getElementById("components").innerHTML = "";
    document.getElementById("combo-gift-rows").innerHTML = "";
    addComponentRow();
    if (gifts.length) addComboGiftRow();
  }
});

// ---------- start ----------

if (requireRole("staff", "/staff/login")) {
  setReleaseToNow();
  loadInventory().then(() => {
    addComponentRow();
    loadQueue();                 // after the menu, so item names are known
  });
  loadGifts().then(() => { if (gifts.length) addComboGiftRow(); });
  loadAttention();
  loadRules();
}
