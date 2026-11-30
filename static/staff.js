// Staff site: inventory, release batches, gifts, new items and combos.

let menu = [];                     // every item, hidden ones too (GET /menu?includeHidden=true)
let gifts = [];                    // gifts from GET /gifts
const resultBox = document.getElementById("result");

function itemName(itemId) {
  const item = menu.find(i => i.id === itemId);
  return item ? item.name : itemId;
}

// ---------- inventory ----------

async function loadInventory() {
  const r = await api("GET", "/menu?includeHidden=true");
  menu = r.data.items;
  rememberNames(menu);
  document.getElementById("inventory").innerHTML = menu.map(i => `
    <tr class="${i.hidden ? "is-hidden" : ""}">
      <td><strong>${esc(i.name)}</strong>${i.hidden ? ` <span class="pill">Hidden</span>` : ""}
        <br><span class="mono muted">${esc(i.id)}</span>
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
      <td><div class="row-actions">${i.kind === "combo" && !i.hidden
          ? `<button class="secondary small" data-edit="${esc(i.id)}">Edit</button>` : ""}
        <button class="secondary small" data-hide="${esc(i.id)}" data-hidden="${i.hidden}">${
          i.hidden ? "Show" : "Hide"}</button></div></td>
    </tr>`).join("");
  fillSelect("batch-item", menu.filter(i => i.kind === "single" && i.available !== null));
  document.querySelectorAll("#components select").forEach(s => fillSelect(s, singles(s.value)));
  refreshSlots();
}

// The single items a new combo may use: those on the menu. An item that is
// already chosen (an edited combo's hidden part) stays listed, marked, so
// the form shows the combo as it is and the server says what to change.
function singles(keep) {
  return menu.filter(i => i.kind === "single" && (!i.hidden || i.id === keep))
    .map(i => i.hidden ? { id: i.id, name: `${i.name} (hidden)` } : i);
}

// Refill a <select> with items, keeping the current choice if it still exists.
function fillSelect(selectOrId, items) {
  const select = typeof selectOrId === "string" ? document.getElementById(selectOrId) : selectOrId;
  const chosen = select.value;
  select.innerHTML = items.map(i => `<option value="${esc(i.id)}">${esc(i.name)}</option>`).join("");
  if (items.some(i => i.id === chosen)) select.value = chosen;
}

// ---------- hiding items ----------

document.getElementById("inventory").addEventListener("click", async event => {
  const edit = event.target.closest("button[data-edit]");
  if (edit) {
    editCombo(edit.dataset.edit);
    return;
  }
  const button = event.target.closest("button[data-hide]");
  if (!button) return;
  const hide = button.dataset.hidden !== "true";
  button.disabled = true;
  const r = await api("PATCH", `/items/${encodeURIComponent(button.dataset.hide)}`,
                      { body: { hidden: hide } });
  if (!r.ok) showAlert(resultBox, "err", errorText(r.data));
  else if (hide && r.data.usedByCombos.length) askAboutCombos(r.data);
  else showAlert(resultBox, "ok", `${r.data.name} ${hide ? "is hidden from the menu" : "is back on the menu"}.`);
  await loadInventory();
});

// A hidden item is still part of combos on the menu: hide them too, edit
// them, or keep them selling as they are. Only a combo where the item is
// a choice can be edited to swap it out; a fixed part leaves two options.
function askAboutCombos(item) {
  const combos = item.usedByCombos;
  const names = combos.map(c => c.name);
  const list = andList(names);
  document.getElementById("hide-dialog-title").textContent = `${item.name} is hidden`;
  document.getElementById("hide-dialog-text").textContent =
    `It is still part of ${list}. Customers can no longer buy it on its own.`;
  const one = combos.length === 1;
  const actions = [
    `<button data-choice="hide">${one ? `Hide ${esc(names[0])} too` : "Hide these combos too"}</button>`,
    ...combos.filter(c => c.usedAs === "slot").map(c =>
      `<button class="secondary" data-choice="edit" data-combo="${esc(c.comboId)}">Edit ${esc(c.name)}</button>`),
    `<button class="secondary" data-choice="keep">${one ? "Keep it as it is" : "Keep them as they are"}</button>`,
  ];
  const box = document.getElementById("hide-dialog-actions");
  box.innerHTML = actions.join("");
  box.onclick = async event => {
    const choice = event.target.closest("button[data-choice]");
    if (!choice) return;
    closeHideDialog();
    if (choice.dataset.choice === "hide") {
      for (const c of combos) {
        await api("PATCH", `/items/${encodeURIComponent(c.comboId)}`, { body: { hidden: true } });
      }
      showAlert(resultBox, "ok", `${andList([item.name, ...names])} are hidden from the menu.`);
      await loadInventory();
    } else if (choice.dataset.choice === "edit") {
      showAlert(resultBox, "ok", `${item.name} is hidden from the menu.`);
      editCombo(choice.dataset.combo);
    } else {
      showAlert(resultBox, "ok", `${item.name} is hidden; ${list} ${one ? "keeps" : "keep"} selling as before.`);
    }
  };
  document.getElementById("hide-dialog").classList.remove("hidden");
}

// "A", "A and B", "A, B and C"
function andList(names) {
  return names.length < 2 ? names.join("")
    : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

function closeHideDialog() {
  document.getElementById("hide-dialog").classList.add("hidden");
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

function addComponentRow(itemId, qty = 1) {
  const row = document.createElement("div");
  row.className = "component-row";
  row.innerHTML = `
    <select aria-label="Item"></select>
    <input type="number" min="1" max="20" value="${qty}" aria-label="Quantity">
    <button type="button" class="secondary small" aria-label="Remove">✕</button>`;
  const select = row.querySelector("select");
  fillSelect(select, singles(itemId));
  if (itemId) select.value = itemId;
  select.addEventListener("change", refreshSlots);
  row.querySelector("button").addEventListener("click", () => { row.remove(); refreshSlots(); });
  document.getElementById("components").appendChild(row);
  refreshSlots();
}

document.getElementById("add-component").addEventListener("click", () => addComponentRow());

// A choice: its name (e.g. drink), its default (one of the combo's items)
// and the items the customer may pick instead.
function addSlotRow(slot = "", defaultId = "", options = []) {
  const row = document.createElement("div");
  row.className = "slot-row";
  row.innerHTML = `
    <div class="slot-head">
      <input placeholder="Name, e.g. drink" maxlength="64" pattern="[A-Za-z0-9_-]+" required
             aria-label="Choice name" value="${esc(slot)}">
      <select aria-label="Default"></select>
      <button type="button" class="secondary small" aria-label="Remove">✕</button>
    </div>
    <div class="slot-options"></div>`;
  row.dataset.default = defaultId;
  row.dataset.options = JSON.stringify(options);
  row.querySelector("select").addEventListener("change", event => {
    row.dataset.default = event.target.value;
    refreshSlots();
  });
  row.querySelector(".slot-options").addEventListener("change", () => {
    row.dataset.options = JSON.stringify(checkedOptions(row));
  });
  row.querySelector("button").addEventListener("click", () => row.remove());
  document.getElementById("slot-rows").appendChild(row);
  refreshSlots();
}

document.getElementById("add-slot").addEventListener("click", () => addSlotRow());

function checkedOptions(row) {
  return [...row.querySelectorAll(".slot-options input:checked")].map(box => box.value);
}

// Each choice's default is one of the combo's items; its options are the
// other items on the menu, not already in the combo (an edited combo's
// hidden option stays listed).
function refreshSlots() {
  const parts = [...document.querySelectorAll("#components select")].map(s => s.value);
  document.querySelectorAll(".slot-row").forEach(row => {
    const select = row.querySelector("select");
    const keep = row.dataset.default;
    select.innerHTML = parts.map(id =>
      `<option value="${esc(id)}">${esc(nameOf(id))}</option>`).join("");
    if (parts.includes(keep)) select.value = keep;
    row.dataset.default = select.value;
    const picked = JSON.parse(row.dataset.options || "[]");
    const choices = menu.filter(i => i.kind === "single" && i.id !== select.value
                                     && (picked.includes(i.id) || (!i.hidden && !parts.includes(i.id))));
    row.querySelector(".slot-options").innerHTML = choices.map(i => `
      <label class="check"><input type="checkbox" value="${esc(i.id)}"
        ${picked.includes(i.id) ? "checked" : ""}>${esc(i.name)}${i.hidden ? " (hidden)" : ""}</label>`).join("");
  });
}

function addComboGiftRow(giftId, qty = 1) {
  const row = document.createElement("div");
  row.className = "component-row gift-row";
  row.innerHTML = `
    <select aria-label="Gift"></select>
    <input type="number" min="1" max="20" value="${qty}" aria-label="Quantity">
    <button type="button" class="secondary small" aria-label="Remove">✕</button>`;
  fillSelect(row.querySelector("select"), gifts.map(g => ({ id: g.giftId, name: g.name })));
  if (giftId) row.querySelector("select").value = giftId;
  row.querySelector("button").addEventListener("click", () => row.remove());
  document.getElementById("combo-gift-rows").appendChild(row);
}

document.getElementById("add-combo-gift").addEventListener("click", addComboGiftRow);

// Editing a combo saves a new combo and hides the old one (POST
// /items/{id}/replace): orders placed before keep the combo they bought.
let editing = null;                // the combo being edited, or null for a new one

document.getElementById("combo-form").addEventListener("submit", async event => {
  event.preventDefault();
  const components = [...document.querySelectorAll("#components .component-row")].map(row => ({
    itemId: row.querySelector("select").value,
    qty: Number(row.querySelector("input").value),
  }));
  const slots = [...document.querySelectorAll(".slot-row")].map(row => ({
    slot: row.querySelector("input").value.trim(),
    default: row.querySelector("select").value,
    options: checkedOptions(row),
  }));
  const body = {
    id: document.getElementById("combo-id").value.trim(),
    name: document.getElementById("combo-name").value.trim(),
    kind: "combo",
    category: editing ? editing.category : "other",
    price: document.getElementById("combo-price").value.trim(),
    components,
    ...(slots.length ? { slots } : {}),
    gifts: [...document.querySelectorAll(".gift-row")].map(row => ({
      giftId: row.querySelector("select").value,
      qty: Number(row.querySelector("input").value),
    })),
  };
  const old = editing;
  const ok = await submit(event.submitter, "POST",
    old ? `/items/${encodeURIComponent(old.id)}/replace` : "/items", body,
    c => old ? `${c.name} saved. Orders placed before keep the earlier version.`
      : c.gifts.length ? `${c.name} added, with ${c.gifts.map(g => g.name).join(", ")}.`
      : `${c.name} added.`);
  if (ok) resetComboForm();
});

document.getElementById("combo-cancel").addEventListener("click", resetComboForm);

function resetComboForm() {
  editing = null;
  document.getElementById("combo-form").reset();
  delete document.getElementById("combo-id").dataset.edited;
  document.getElementById("combo-title").textContent = "New combo";
  document.getElementById("combo-save").textContent = "Add combo";
  document.getElementById("combo-cancel").classList.add("hidden");
  document.getElementById("components").innerHTML = "";
  document.getElementById("slot-rows").innerHTML = "";
  document.getElementById("combo-gift-rows").innerHTML = "";
  addComponentRow();
  if (gifts.length) addComboGiftRow();
}

// Fill the combo form with a combo as it is now; saving makes a new one.
function editCombo(comboId) {
  const combo = menu.find(i => i.id === comboId);
  if (!combo) return;
  editing = combo;
  document.getElementById("combo-title").textContent = `Edit ${combo.name}`;
  document.getElementById("combo-save").textContent = "Save changes";
  document.getElementById("combo-cancel").classList.remove("hidden");
  document.getElementById("combo-name").value = combo.name;
  const idBox = document.getElementById("combo-id");
  idBox.value = `${combo.id}-2`.slice(0, 64);
  idBox.dataset.edited = "yes";                 // the name no longer suggests the id
  document.getElementById("combo-price").value = combo.price;
  document.getElementById("components").innerHTML = "";
  document.getElementById("slot-rows").innerHTML = "";
  document.getElementById("combo-gift-rows").innerHTML = "";
  combo.components.forEach(c => addComponentRow(c.itemId, c.qty));
  combo.choices.forEach(c => addSlotRow(c.slot, c.default, c.options.slice(1)));
  combo.gifts.forEach(g => addComboGiftRow(g.giftId, g.qty));
  document.getElementById("combo-title").scrollIntoView({ behavior: "smooth", block: "start" });
}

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
