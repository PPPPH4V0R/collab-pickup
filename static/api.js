// Shared by the pages: talking to the API and remembering who is logged in.
// The pages are ordinary clients of the published contract.
//
// The token is kept in sessionStorage, so every browser tab has its own
// login: one tab can be the customer site and another the staff site.

// ---------- who is logged in ----------

function token() {
  return sessionStorage.getItem("token");
}

// The JWT payload is base64url-encoded JSON. The pages only read the role
// from it to decide where to go; the server checks the signature and the
// role on every request (401 / 403), which is the real protection.
function decodeClaims(jwt) {
  return JSON.parse(atob(jwt.split(".")[1].replace(/-/g, "+").replace(/_/g, "/")));
}

function saveLogin(tokenResponse, username) {
  sessionStorage.setItem("token", tokenResponse.accessToken);
  sessionStorage.setItem("username", username);
}

// Called when a protected page opens. No token, an expired one, or the
// wrong role -> that site's sign-in page. Otherwise fill in the top bar.
function requireRole(role, loginPage) {
  const t = token();
  const claims = t ? decodeClaims(t) : null;
  if (!claims || claims.role !== role || claims.exp * 1000 < Date.now()) {
    sessionStorage.clear();
    location.href = loginPage;
    return false;
  }
  document.getElementById("who-name").textContent = sessionStorage.getItem("username");
  document.getElementById("logout").addEventListener("click", () => {
    sessionStorage.clear();
    location.href = loginPage;
  });
  window.loginPage = loginPage;
  return true;
}

// ---------- calling the API ----------

function newIdempotencyKey() {
  return crypto.randomUUID();
}

// Send a request and return { ok, status, data }. A 401 while logged in
// means the token is no longer accepted: back to the sign-in page.
async function api(method, path, { body, headers } = {}) {
  const allHeaders = { "Content-Type": "application/json", ...(headers || {}) };
  if (token()) allHeaders["Authorization"] = "Bearer " + token();
  const res = await fetch(path, {
    method,
    headers: allHeaders,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json();
  if (res.status === 401 && token() && window.loginPage) {
    sessionStorage.clear();
    location.href = window.loginPage;
  }
  return { ok: res.ok, status: res.status, data };
}

// ---------- small helpers for the pages ----------

// What was chosen for a combo line, e.g. " · Lemonade" (nothing for the defaults).
function choiceText(choices, nameOf) {
  return Object.values(choices || {}).map(id => ` · ${esc(nameOf(id))}`).join("");
}

// Item names. A hidden item is not on the menu, but it can still be part of
// a combo or of an old order, which carry its name: remember those too.
const knownNames = {};

function rememberNames(items) {
  items.forEach(i => {
    knownNames[i.id] = i.name;
    (i.components || []).forEach(c => { if (c.name) knownNames[c.itemId] = c.name; });
    (i.choices || []).forEach(c =>
      (c.optionNames || []).forEach((name, k) => knownNames[c.options[k]] = name));
  });
}

function rememberLineNames(orders) {
  orders.forEach(o => o.lines.forEach(l => {
    if (l.name) knownNames[l.itemId] = l.name;
    Object.entries(l.choiceNames || {}).forEach(([slot, name]) => knownNames[l.choices[slot]] = name);
  }));
}

function nameOf(itemId) {
  return knownNames[itemId] || itemId;
}

// A combo's gifts, by name: "Hero sticker", "2 × Badge and Hero sticker".
function giftNames(gifts) {
  const names = gifts.map(g => (g.qty > 1 ? `${g.qty} × ` : "") + esc(g.name));
  return names.length < 2 ? names.join("")
    : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

// The gifts of a combo that have run out (fewer left than one unit needs).
function giftsRunOut(item) {
  return (item.gifts || []).filter(g => g.remaining < g.qty);
}

// What a combo line says about its gifts: what it comes with, or what ran out.
function comboGiftText(item) {
  const gifts = item.gifts || [];
  if (gifts.length === 0) return "";
  if (item.bonusAvailable) return `Comes with ${giftNames(gifts)}`;
  const out = giftsRunOut(item);
  const left = gifts.filter(g => !out.includes(g));
  return (left.length ? `Comes with ${giftNames(left)} · ` : "") +
    `${giftNames(out)} ${out.length === 1 && out[0].qty === 1 ? "has" : "have"} run out`;
}

// Text from the server goes through esc() before it is put into HTML.
function esc(value) {
  return String(value).replace(/[&<>"']/g,
    ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
}

// Show a coloured message box: kind is "ok" or "err".
function showAlert(element, kind, text) {
  element.className = "alert " + kind;
  element.textContent = text;
}

function hideAlert(element) {
  element.className = "hidden";
  element.textContent = "";
}

// The sentence to show for an error response { error: { code, message, details } }.
function errorText(data) {
  return (data.error && data.error.message) || "Something went wrong. Please try again.";
}

// A time that may be today or another day: "3:25 p.m." or "Nov 30, 2:00 p.m.".
function formatWhen(iso) {
  const when = new Date(iso);
  if (when.toDateString() === new Date().toDateString()) return formatClock(iso);
  return when.toLocaleString("en-CA", { month: "short", day: "numeric",
                                        hour: "numeric", minute: "2-digit" });
}

// Time left until iso, e.g. "01:23:45" or "1d 02:03:04".
function countdownText(iso) {
  let s = Math.max(0, Math.floor((new Date(iso) - Date.now()) / 1000));
  const days = Math.floor(s / 86400);
  s %= 86400;
  const clock = [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60]
    .map(n => String(n).padStart(2, "0")).join(":");
  return days ? `${days}d ${clock}` : clock;
}

// Just the time of day, e.g. "3:25 p.m." (for times later today).
function formatClock(iso) {
  return new Date(iso).toLocaleTimeString("en-CA", { timeStyle: "short" });
}

function formatTime(iso) {
  return new Date(iso).toLocaleString("en-CA", { dateStyle: "medium", timeStyle: "short" });
}
