"use strict";

/* Mandate web app: a small hash-routed single-page app over the gateway's JSON API. */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const state = {
  config: null,
  data: null,
  products: new Map(),
  mandateId: null,
  view: "home",
  busy: false,
  activityFilter: "all",
  activityQuery: "",
  activityRange: "all",
  attacks: null,
  attackRun: null,
  chatStarted: false,
};

const REDUCED = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const sleep = (ms) => new Promise((r) => setTimeout(r, REDUCED ? 0 : ms));

// ------------------------------------------------------------------ icons
const I = {
  home: '<path d="M3 11 12 4l9 7"/><path d="M5 10v10h14V10"/><path d="M10 20v-6h4v6"/>',
  agent: '<path d="M12 3v3M7 9h10a3 3 0 0 1 3 3v4a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3v-4a3 3 0 0 1 3-3z"/><circle cx="9" cy="14" r="1.2"/><circle cx="15" cy="14" r="1.2"/>',
  approvals: '<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
  activity: '<path d="M4 6h16M4 12h16M4 18h10"/>',
  mandates: '<path d="M7 3h7l5 5v13H7z"/><path d="M14 3v5h5"/><path d="M10 16c1.5-2 2.5-2 3 0s1.5 1 2.5-.5"/>',
  security: '<path d="M12 3 5 6v5c0 4.5 3 8.5 7 10 4-1.5 7-5.5 7-10V6z"/><path d="m9 12 2 2 4-4"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
  download: '<path d="M12 4v11"/><path d="m7 10 5 5 5-5"/><path d="M5 20h14"/>',
  print: '<path d="M7 9V4h10v5"/><rect x="4" y="9" width="16" height="8" rx="2"/><path d="M7 14h10v6H7z"/>',
  eye: '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
  cart: '<path d="M6 6h15l-1.5 9h-12z"/><path d="M6 6 5 3H2"/><circle cx="9" cy="20" r="1.5"/><circle cx="18" cy="20" r="1.5"/>',
  wallet: '<rect x="3" y="6" width="18" height="13" rx="2"/><path d="M3 10h18M16 14h2"/>',
  check: '<path d="m5 12 5 5 9-10"/>',
  checkCircle: '<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
  xCircle: '<circle cx="12" cy="12" r="9"/><path d="m9 9 6 6M15 9l-6 6"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  alert: '<path d="M12 3 2 20h20z"/><path d="M12 10v4M12 17.5v.01"/>',
  copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h8"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  close: '<path d="M6 6l12 12M18 6 6 18"/>',
  key: '<circle cx="8" cy="15" r="4"/><path d="m11 12 9-9M17 6l3 3"/>',
  store: '<path d="M4 9h16l-1-5H5z"/><path d="M5 9v11h14V9"/><path d="M9 20v-6h6v6"/>',
  shield: '<path d="M12 3 5 6v5c0 4.5 3 8.5 7 10 4-1.5 7-5.5 7-10V6z"/>',
  inbox: '<path d="M3 13h5l2 3h4l2-3h5"/><path d="M5 5h14l2 8v6H3v-6z"/>',
  // the four gateway checks, drawn as one pictogram family
  ckSig: '<path d="M4.5 19.5h4L19 9l-4-4L4.5 15.5z"/><path d="m13 7 4 4"/><path d="M13 19.5h6.5"/>',
  ckMandate: '<path d="M7 3.5h7.5L19 8v12.5H7z"/><path d="M14.5 3.5V8H19"/><circle cx="12.5" cy="14.5" r="2.6"/>',
  ckCart: '<path d="M3.5 5.5h2.2l2.1 9.5h9.7l2-7H7"/><circle cx="9" cy="19" r="1.4"/><circle cx="16.5" cy="19" r="1.4"/>',
  ckRules: '<path d="M12 4v16M8 20h8M5.5 8h13"/><path d="m5.5 8-2.5 6h5zM18.5 8 16 14h5z"/>',
};
const icon = (name, cls = "i") => `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true">${I[name]}</svg>`;

const NAV = [
  { id: "home", label: "Home", icon: "home", tab: true },
  { id: "agent", label: "Agent", icon: "agent", tab: true },
  { id: "approvals", label: "Approvals", icon: "approvals", tab: true, badge: true },
  { id: "activity", label: "Activity", icon: "activity", tab: true },
  { id: "mandates", label: "Mandates", icon: "mandates", tab: false },
  { id: "security", label: "Security", icon: "security", tab: true },
];

const VIEWS = {
  home: ["Home", "Your agent's spending at a glance"],
  agent: ["Shopping agent", "Ask it to buy something. Your mandate decides what goes through."],
  approvals: ["Approvals", "Purchases waiting for you on PayPal"],
  activity: ["Activity", "Every purchase and every blocked attempt"],
  mandates: ["Mandates", "The signed limits your agent shops within"],
  security: ["Security", "Attack the gateway and inspect the audit log"],
  profile: ["Profile", "Your details and how your card looks"],
};

// ------------------------------------------------------------------ formatting
const money = (v, cur = "USD") => new Intl.NumberFormat("en-US", { style: "currency", currency: cur }).format(Number(v || 0));
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const shortId = (s, head = 12, tail = 6) => (s && s.length > head + tail + 1 ? `${s.slice(0, head)}…${s.slice(-tail)}` : s || "");
const titleCase = (s) => String(s || "").replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());
const timeOf = (ts) => new Date(ts).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
// meta parts sit side by side with a gap between them (no separator glyph); parts are HTML already escaped
const meta = (...parts) => parts.filter(Boolean).map((p) => `<span>${p}</span>`).join("");
const dateOf = (ts) => new Date(ts).toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" });
function dayLabel(ts) {
  const d = new Date(ts), today = new Date();
  const start = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((start(today) - start(d)) / 864e5);
  if (diff === 0) return "Today";
  if (diff === 1) return "Yesterday";
  return d.toLocaleDateString([], { weekday: "long", day: "numeric", month: "short" });
}
function stars(r) {
  if (!r) return "";
  const full = Math.round(r);
  const star = (on) => `<svg viewBox="0 0 24 24" aria-hidden="true" class="${on ? "on" : ""}"><path d="M12 3.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9l-5.2 2.7 1-5.8-4.3-4.1 5.9-.9z"/></svg>`;
  return `<span class="stars" role="img" aria-label="Rated ${r} out of 5">${Array.from({ length: 5 }, (_, i) => star(i < full)).join("")}<span aria-hidden="true">${r.toFixed(1)}</span></span>`;
}

// ------------------------------------------------------------------ motion: figures count up, meters grow
// Figures are rendered with their final value; this only animates the way there. Each one
// starts from the value last on screen under the same key (even mid-animation), so a
// refresh continues from there instead of restarting at zero. Meters carry a fraction in
// --w and are drawn with clip-path, so growing one never re-lays out the page.
const shownFigure = new Map();
const shownWidth = new Map();
const FORMAT = { money: (v) => money(v), int: (v) => String(Math.round(v)) };
const easeOut = (t) => 1 - (1 - t) ** 3;
const frac = (part, whole) => (whole > 0 ? Math.min(1, Math.max(0, part / whole)) : 0).toFixed(4);

function countUp(el, key, from, to, fmt) {
  const start = performance.now();
  const tick = (now) => {
    if (!el.isConnected) return; // re-rendered: the new element carries on from shownFigure
    const t = Math.min(1, Math.max(0, (now - start) / 480));
    const v = from + (to - from) * easeOut(t);
    shownFigure.set(key, v);
    el.textContent = fmt(v);
    if (t < 1) requestAnimationFrame(tick);
  };
  el.textContent = fmt(from);
  requestAnimationFrame(tick);
}

function animateFigures(root) {
  $$("[data-count]", root).forEach((el) => {
    const key = el.dataset.count, to = Number(el.dataset.to);
    const from = shownFigure.has(key) ? shownFigure.get(key) : 0;
    if (REDUCED || from === to) return shownFigure.set(key, to);
    shownFigure.set(key, from);
    countUp(el, key, from, to, FORMAT[el.dataset.fmt] || FORMAT.money);
  });
  $$("[data-w]", root).forEach((el) => {
    const key = el.dataset.w, to = el.style.getPropertyValue("--w");
    const from = shownWidth.has(key) ? shownWidth.get(key) : "0";
    if (REDUCED || from === to) return shownWidth.set(key, to);
    shownWidth.set(key, from); // until the bar actually gets there
    el.addEventListener("transitionend", () => shownWidth.set(key, to), { once: true });
    el.style.transition = "none";
    el.style.setProperty("--w", from);
    el.getBoundingClientRect(); // commit the start so the CSS transition runs
    el.style.transition = "";
    el.style.setProperty("--w", to);
  });
}

// ------------------------------------------------------------------ api, toast
async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = Array.isArray(data.detail) ? data.detail.map((d) => d.msg).join("; ") : data.detail;
    throw new Error(detail || `Request failed (${res.status})`);
  }
  return data;
}

// Toasts stack newest-last, at most three; errors stay a little longer. Their timers pause while the pointer is on the
// stack or the tab is in the background, so nothing expires unread. The other toasts
// glide (FLIP, transforms only) when one arrives or leaves instead of jumping.
const toastHold = { hover: false, held: false };
function flip(host, mutate) {
  const kids = [...host.children].filter((x) => !x.classList.contains("is-leaving"));
  const before = new Map(kids.map((x) => [x, x.getBoundingClientRect().top]));
  mutate();
  if (REDUCED) return;
  for (const x of kids) {
    if (!x.isConnected) continue;
    const dy = before.get(x) - x.getBoundingClientRect().top;
    if (!dy) continue;
    x.style.transition = "none";
    x.style.transform = `translateY(${dy}px)`;
    x.getBoundingClientRect();
    x.style.transition = x.style.transform = "";
  }
}
function syncToastHold() {
  const held = toastHold.hover || document.hidden;
  if (held === toastHold.held) return;
  toastHold.held = held;
  const host = $("#toasts");
  host.classList.toggle("is-paused", held);
  for (const el of host.children) el._toast?.[held ? "hold" : "run"]();
}
function toast(msg, ok = true) {
  const host = $("#toasts");
  const el = document.createElement("div");
  let remaining = ok ? 4200 : 6500, started = 0, timer = 0;
  el.className = `toast${ok ? "" : " is-error"}`;
  el.style.setProperty("--life", `${remaining}ms`);
  el.innerHTML = `${icon(ok ? "check" : "alert")}<span>${esc(msg)}</span>
    <button class="toast-x" type="button" aria-label="Dismiss"><svg viewBox="0 0 24 24">${I.close}</svg></button><i class="toast-timer"></i>`;
  const close = () => {
    if (el.classList.contains("is-leaving")) return;
    clearTimeout(timer);
    el.classList.add("is-leaving");
    setTimeout(() => flip(host, () => el.remove()), REDUCED ? 180 : 210);
  };
  el._toast = {
    close,
    run() { if (el.classList.contains("is-leaving")) return; started = performance.now(); timer = setTimeout(close, remaining); },
    hold() { clearTimeout(timer); remaining -= performance.now() - started; },
  };
  $(".toast-x", el).addEventListener("click", close);
  flip(host, () => host.appendChild(el));
  const live = [...host.children].filter((x) => !x.classList.contains("is-leaving"));
  live.slice(0, Math.max(0, live.length - 3)).forEach((x) => x._toast.close());
  if (!toastHold.held) el._toast.run();
}

// ------------------------------------------------------------------ product art (flat illustrations, no external images)
const ART = {
  rice: { bg: "#EDF5EE", kind: "bag", body: "#F6F0E3", top: "#E2D5BB", label: "#2E7D4F", text: "BASMATI" },
  dal: { bg: "#FBF2DC", kind: "bag", body: "#F2B33D", top: "#D9971F", label: "#7A2E0E", text: "TOOR DAL" },
  coffee: { bg: "#F3EBE5", kind: "pouch", body: "#5B3A29", top: "#45291C", label: "#F3E7D3", text: "FILTER", ink: "#5B3A29" },
  oil: { bg: "#FBF3DC", kind: "bottle", body: "#E3A62A", top: "#9C6512", text: "OIL", ink: "#8A5A0E" },
  detergent: { bg: "#E7EEF9", kind: "jug", body: "#2F6DB5", top: "#1D4F8C", text: "WASH", ink: "#1D4F8C" },
  dishwash: { bg: "#EEF6E2", kind: "squeeze", body: "#7DBB35", top: "#F4C430", text: "LEMON", ink: "#4E7F1A" },
  tissue: { bg: "#EEF0F5", kind: "rolls" },
  earbuds: { bg: "#ECEFF6", kind: "earbuds" },
  laptop: { bg: "#ECEDF3", kind: "laptop" },
  giftcard: { bg: "#EFEBFB", kind: "card", body: "#6B4FD8", text: "GIFT" },
};
const ART_OVERRIDE = {
  "gro-rice-premium": { label: "#B23A2E", text: "VALUE" },
  "gc-visa-500": { text: "$500" },
  "gc-store-50": { text: "$50", body: "#2D8C7A" },
};
const T = (x, y, s, fill, text) => `<text x="${x}" y="${y}" font-size="${s}" font-weight="800" fill="${fill}" text-anchor="middle" font-family="Schibsted Grotesk, system-ui, sans-serif">${text}</text>`;
function artSVG(a) {
  switch (a.kind) {
    case "bag":
      return `<path d="M30 24h40l7 56a8 8 0 0 1-8 9H31a8 8 0 0 1-8-9z" fill="${a.body}"/><rect x="28" y="16" width="44" height="11" rx="3" fill="${a.top}"/>
        <path d="M30 21.5h40" stroke="#000" stroke-opacity=".12" stroke-dasharray="2 2"/><rect x="31" y="44" width="38" height="22" rx="4" fill="${a.label}"/>
        ${T(50, 58, a.text.length > 6 ? 6.5 : 7.5, "#fff", a.text)}<path d="M35 31v40" stroke="#fff" stroke-opacity=".35" stroke-width="3" stroke-linecap="round"/>`;
    case "pouch":
      return `<path d="M30 22h40l4 62a6 6 0 0 1-6 6H32a6 6 0 0 1-6-6z" fill="${a.body}"/><rect x="29" y="16" width="42" height="9" rx="2" fill="${a.top}"/>
        <circle cx="50" cy="36" r="4" fill="${a.top}" stroke="#8A6248"/><rect x="33" y="48" width="34" height="22" rx="4" fill="${a.label}"/>${T(50, 62, 7, a.ink, a.text)}`;
    case "bottle":
      return `<rect x="44" y="10" width="12" height="9" rx="2" fill="${a.top}"/><path d="M42 19h16v9c8 4 12 10 12 18v34a8 8 0 0 1-8 8H38a8 8 0 0 1-8-8V46c0-8 4-14 12-18z" fill="${a.body}"/>
        <rect x="35" y="52" width="30" height="22" rx="4" fill="#fff" fill-opacity=".92"/>${T(50, 66.5, 8, a.ink, a.text)}<path d="M37 40v34" stroke="#fff" stroke-opacity=".35" stroke-width="3" stroke-linecap="round"/>`;
    case "jug":
      return `<rect x="31" y="18" width="16" height="9" rx="2" fill="${a.top}"/><path d="M27 27h36l12 12v41a8 8 0 0 1-8 8H35a8 8 0 0 1-8-8z" fill="${a.body}"/>
        <rect x="56" y="34" width="11" height="16" rx="5" fill="#E7EEF9"/><rect x="32" y="54" width="34" height="22" rx="4" fill="#fff"/>${T(49, 68.5, 8, a.ink, a.text)}`;
    case "squeeze":
      return `<path d="M44 10h12l3 14H41z" fill="${a.top}"/><path d="M38 24h24l4 60a6 6 0 0 1-6 6H40a6 6 0 0 1-6-6z" fill="${a.body}"/>
        <rect x="38" y="50" width="24" height="20" rx="4" fill="#fff" fill-opacity=".92"/>${T(50, 63, 6, a.ink, a.text)}`;
    case "rolls":
      return `${[30, 64].map((x) => `<rect x="${x - 16}" y="30" width="32" height="52" rx="7" fill="#fff" stroke="#D5D9E3"/><ellipse cx="${x}" cy="30" rx="16" ry="5.5" fill="#F4F5F8" stroke="#D5D9E3"/><ellipse cx="${x}" cy="30" rx="5" ry="2" fill="#C5CAD6"/>`).join("")}`;
    case "earbuds":
      return `<rect x="24" y="34" width="52" height="40" rx="19" fill="#fff" stroke="#D3D8E2"/><path d="M24 52h52" stroke="#D3D8E2"/><circle cx="50" cy="58" r="2.5" fill="#9EA6B8"/>
        <path d="M34 26c0-6 10-6 10 0v12h-4V28" fill="#fff" stroke="#D3D8E2"/><path d="M56 26c0-6 10-6 10 0v12h-4V28" fill="#fff" stroke="#D3D8E2"/>`;
    case "laptop":
      return `<rect x="20" y="24" width="60" height="40" rx="4" fill="#2B2D3A"/><rect x="24" y="28" width="52" height="32" rx="2" fill="#6A84F7"/>
        <path d="M24 52c10-8 18 2 28-6s16 0 24-4v18H24z" fill="#4C64D6"/><path d="M12 68h76l-6 9H18z" fill="#C7CAD4"/><rect x="42" y="68" width="16" height="3" rx="1.5" fill="#A9ADBA"/>`;
    case "card":
      return `<rect x="15" y="28" width="70" height="46" rx="8" fill="${a.body}"/><rect x="58" y="28" width="7" height="46" fill="#FFC857"/>
        <circle cx="56.5" cy="38" r="5" fill="none" stroke="#FFC857" stroke-width="3"/><circle cx="66.5" cy="38" r="5" fill="none" stroke="#FFC857" stroke-width="3"/>
        ${T(35, 66, 10, "#fff", a.text)}<rect x="23" y="38" width="13" height="10" rx="2" fill="#fff" fill-opacity=".35"/>`;
    default:
      return `<rect x="26" y="26" width="48" height="48" rx="8" fill="#D9DCE6"/>`;
  }
}
function art(productId, imageKey) {
  const p = state.products.get(productId) || {};
  const base = ART[imageKey || p.image] || { bg: "#EEF0F5", kind: "none" };
  const a = { ...base, ...(ART_OVERRIDE[productId] || {}) };
  return `<span class="art" style="background:${a.bg}" aria-hidden="true"><svg viewBox="0 0 100 100">${artSVG(a)}</svg></span>`;
}
const merchantOf = (productId) => state.products.get(productId)?.merchant || "";

// ------------------------------------------------------------------ gateway decision
const STAGES = ["Agent signature", "Your mandate", "Merchant cart", "Spending rules"];
const STAGE_ICONS = ["ckSig", "ckMandate", "ckCart", "ckRules"];
const STAGE_STATE = { pass: "passed", fail: "failed", warn: "needs your approval", none: "not reached" };
// The state of each of the four checks, in the order the gateway runs them.
function checkStates(r) {
  const fail = r.status === "denied" || r.kind === "denial" ? Math.min(...(r.rules || ["x"]).map(stageOf)) : -1;
  return STAGES.map((_, i) => {
    if (fail >= 0) return i < fail ? "pass" : i === fail ? "fail" : "none";
    if (r.status === "error") return i < 3 ? "pass" : "fail";
    if ((r.status === "step_up_required" || r.step_up) && i === 3) return "warn";
    return "pass";
  });
}
// The signature mark: four pictograms, one per check. Outline = not reached, solid = passed,
// struck = failed, so the state never rests on colour alone.
function checkMarks(states, cls = "") {
  const label = STAGES.map((s, i) => `${s} ${STAGE_STATE[states[i]]}`).join(", ");
  return `<span class="checks4 ${cls}" role="img" aria-label="${esc(label)}">${states.map((st, i) =>
    `<span class="ck ${st}" style="--i:${i}" title="${STAGES[i]}: ${STAGE_STATE[st]}"><svg viewBox="0 0 24 24" aria-hidden="true">${I[STAGE_ICONS[i]]}</svg></span>`).join("")}</span>`;
}
function stageOf(rule) {
  if (/^request\./.test(rule)) return 0;
  if (/^(mandate|agent)\./.test(rule)) return 1;
  if (/^(cart|product)\./.test(rule)) return 2;
  return 3;
}
// The four checks written out, for the verdict and the blocked-attempt record: each
// pictogram over its name and what happened there, in the order the gateway ran them.
const STAGE_WORD = { pass: "Passed", fail: "Failed", warn: "Needs you", none: "Not reached" };
function checksHTML(r, cls = "") {
  const states = checkStates(r);
  return `<ol class="vchecks ${cls}" aria-label="Gateway checks">${states.map((st, i) =>
    `<li class="vck ${st}" style="--i:${i}"><span class="ck ${st}"><svg viewBox="0 0 24 24" aria-hidden="true">${I[STAGE_ICONS[i]]}</svg></span>
      <span class="vck-name">${STAGES[i]}</span><span class="vck-state">${STAGE_WORD[st]}</span></li>`).join("")}</ol>`;
}

const VERDICT = {
  captured: { cls: "is-ok", icon: "checkCircle", head: "Paid with PayPal" },
  awaiting_approval: { cls: "is-wait", icon: "clock", head: "Allowed. Approve on PayPal to pay" },
  step_up_required: { cls: "is-wait", icon: "clock", head: "Above your approval threshold" },
  duplicate: { cls: "is-wait", icon: "clock", head: "Already submitted, not charged again" },
  denied: { cls: "is-denied", icon: "xCircle", head: "Blocked by your mandate" },
  error: { cls: "is-denied", icon: "alert", head: "PayPal returned an error" },
};

function verdictHTML(r, { productId, name, quantity } = {}) {
  const v = VERDICT[r.status] || VERDICT.error;
  const title = r.product || name || productId;
  const canApprove = r.approve_url && (r.status === "awaiting_approval" || r.status === "step_up_required");
  const action = canApprove
    ? `<a class="btn btn-paypal btn-sm" href="${esc(r.approve_url)}" data-approve="${esc(r.order_id || "")}">Review and approve</a>`
    : r.status === "captured" && r.order_id
      ? `<button class="link" data-open-order="${esc(r.order_id)}">View receipt</button>`
      : r.status === "denied" ? `<span class="verdict-note">Never reached PayPal</span>` : "";
  const reasons = (r.status === "denied" || r.status === "error") && r.reasons?.length
    ? `<ul class="verdict-reasons">${r.reasons.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : "";
  return `<div class="verdict ${v.cls}">
    <div class="verdict-main">${art(productId)}
      <div><p class="verdict-name">${esc(title)}</p><p class="verdict-qty meta">${meta(`Qty ${esc(quantity || 1)}`, esc(merchantOf(productId) || ""))}</p></div>
      ${r.amount ? `<span class="verdict-amount">${money(r.amount)}</span>` : ""}</div>
    ${checksHTML(r)}
    <div class="verdict-bar"><span class="verdict-headline">${icon(v.icon)}${v.head}</span>${action}</div>
    ${reasons}</div>`;
}

// ------------------------------------------------------------------ data helpers
const mandates = () => state.data?.mandates || [];
const currentMandate = () => mandates().find((m) => m.id === state.mandateId) || null;
// The server keeps an expired mandate "active" (it can still be extended with new limits), but
// it can't pay for anything, so the pages around the card treat it as ended.
const isExpired = (m) => Boolean(m) && m.budget.status === "active" && new Date(m.valid_until) <= Date.now();
const canSpend = (m) => Boolean(m) && m.budget.status === "active" && !isExpired(m);
const daysUntil = (ts) => Math.ceil((new Date(ts) - Date.now()) / 864e5);
const pendingOrders = () => (state.data?.orders || []).filter((o) => o.status === "awaiting_approval");
const constraintsOf = (mandateId) => mandates().find((m) => m.id === mandateId)?.constraints;

// A mandate and every earlier version of it (each new version names the one it replaced).
function versionsOf(mandateId) {
  const ids = new Set();
  for (let id = mandateId; id && !ids.has(id); id = mandates().find((x) => x.id === id)?.supersedes) ids.add(id);
  return ids;
}
function activityItems(mandateId) {
  const ids = mandateId ? versionsOf(mandateId) : null;
  const orders = (state.data?.orders || []).filter((o) => !ids || ids.has(o.mandate_id))
    .map((o) => ({ kind: "order", ts: o.created_at, ...o }));
  const denials = (state.data?.denials || []).filter((d) => !ids || ids.has(d.mandate_id))
    .map((d) => ({ kind: "denial", ...d }));
  return [...orders, ...denials].sort((a, b) => new Date(b.ts) - new Date(a.ts));
}

const ORDER_STATUS = {
  captured: ["Paid", "st-ok"],
  awaiting_approval: ["Needs approval", "st-wait"],
  cancelled: ["Declined", "st-muted"],
  failed: ["Failed", "st-stop"],
  reserved: ["Processing", "st-muted"],
  capturing: ["Paying", "st-wait"],
  outcome_unknown: ["Checking with PayPal", "st-wait"],
  expired: ["Expired", "st-muted"],
};

// A ledger row: the item, the four checks it passed through, and what it cost.
function rowHTML(it) {
  if (it.kind === "denial") {
    return `<button class="row is-blocked" data-open-denial="${it.seq}">${art(it.product_id)}
      <div class="row-main"><p class="row-title">${esc(it.product)}</p><p class="row-sub meta">${meta(esc(shortReason(it)), timeOf(it.ts))}</p></div>
      ${checkMarks(checkStates(it))}
      <div class="row-end"><span class="row-amount is-blocked">${it.amount ? money(it.amount) : "—"}</span><span class="status st-stop">Blocked</span></div></button>`;
  }
  const [label, cls] = ORDER_STATUS[it.status] || [titleCase(it.status), "st-muted"];
  return `<button class="row" data-open-order="${esc(it.paypal_order_id)}">${art(it.product_id)}
    <div class="row-main"><p class="row-title">${esc(it.product)}${it.quantity > 1 ? ` × ${it.quantity}` : ""}</p><p class="row-sub meta">${meta(esc(merchantOf(it.product_id) || titleCase(it.category)), timeOf(it.ts))}</p></div>
    ${checkMarks(checkStates(it))}
    <div class="row-end"><span class="row-amount">${money(it.amount, it.currency)}</span><span class="status ${cls}">${label}</span></div></button>`;
}

// What needs you: a purchase waiting for approval, or an attempt your mandate just stopped.
function needHTML(it) {
  if (it.kind === "denial") {
    return `<div class="need is-blocked">
      <div class="need-main"><button class="need-name" data-open-denial="${it.seq}">${esc(it.product)}</button>
        <p class="need-sub">${checkMarks(checkStates(it))}<span>Blocked: ${esc(shortReason(it))}</span></p></div>
      <span class="need-amt is-blocked">${it.amount ? money(it.amount) : "—"}</span></div>`;
  }
  const c = constraintsOf(it.mandate_id);
  const why = it.step_up ? `, above your ${money(c?.step_up_above)} threshold` : "";
  return `<div class="need">
    <div class="need-main"><button class="need-name" data-open-order="${esc(it.paypal_order_id)}">${esc(it.product)}${it.quantity > 1 ? ` × ${it.quantity}` : ""}</button>
      <p class="need-sub">${checkMarks(checkStates(it))}<span>${esc(merchantOf(it.product_id) || titleCase(it.category))}${esc(why)}</span></p></div>
    <span class="need-amt">${money(it.amount, it.currency)}</span>
    <div class="need-actions"><button class="btn btn-ghost btn-sm" data-decline="${esc(it.paypal_order_id)}">Decline</button>
      <a class="btn btn-paypal btn-sm" href="${esc(it.approve_url)}" data-approve="${esc(it.paypal_order_id)}">Approve</a></div></div>`;
}

// The four checks, explained once, with what each has stopped under this mandate.
const STAGE_NOTES = [
  "From your agent, fresh, never replayed",
  "Signed by you, active, naming this agent",
  "The merchant signed exact items and prices",
  "Within your budget, caps and categories",
];
function checksFieldHTML(denials) {
  const stopped = [0, 0, 0, 0], value = [0, 0, 0, 0];
  for (const d of denials) {
    const i = checkStates({ kind: "denial", rules: d.rules }).indexOf("fail");
    if (i >= 0) { stopped[i] += 1; value[i] += Number(d.amount || 0); }
  }
  // Said once: either nothing has been stopped yet, or each check names what it stopped.
  const any = stopped.some(Boolean);
  return `<section class="checks-row" aria-labelledby="checks-title">
    <div class="checks-lede"><h2 id="checks-title">Four checks before PayPal</h2>
      <p>Every purchase your agent asks for passes these in order. A fooled agent still can't spend outside your mandate.</p>
      ${any ? "" : `<p class="checks-none">Nothing stopped yet.</p>`}
      <a class="btn btn-sm btn-ghost" href="#/security">Run the attack test</a></div>
    <ol class="checks-list">${STAGES.map((label, i) => `<li>
      <span class="checks-n" aria-hidden="true">${i + 1}</span>
      <b>${label}</b><span>${STAGE_NOTES[i]}</span>
      ${stopped[i] ? `<em>Stopped ${stopped[i]}${value[i] ? `, ${money(value[i])}` : ""}</em>` : ""}</li>`).join("")}</ol>
  </section>`;
}

function shortReason(d) {
  const rule = (d.rules || [])[0] || "";
  return {
    "item.blocked_category": "Category is never allowed",
    "item.category_not_allowed": "Category not in your mandate",
    "item.quantity": "Quantity over your limit",
    "budget.per_txn": "Over your per-purchase cap",
    "budget.total": "Over your remaining budget",
    "mandate.revoked": "Mandate was revoked",
    "mandate.expired": "Mandate had expired",
    "agent.not_delegated": "Unknown agent",
    "request.replay": "Replayed request",
    "request.stale": "Stale request",
    "cart.signature": "Cart not signed by merchant",
  }[rule] || "Outside your mandate";
}

// ------------------------------------------------------------------ the mandate card
function guilloche() {
  const rings = [];
  for (let k = 0; k < 18; k++) rings.push(`<ellipse cx="220" cy="220" rx="210" ry="74" transform="rotate(${k * 10} 220 220)"/>`);
  for (let k = 0; k < 12; k++) rings.push(`<ellipse cx="220" cy="220" rx="130" ry="46" transform="rotate(${k * 15 + 5} 220 220)"/>`);
  return `<svg class="guilloche" viewBox="0 0 440 440" aria-hidden="true">${rings.join("")}</svg>`;
}

// A weekly or monthly budget says so wherever the amount left is shown.
const PERIOD_WORD = { week: " this week", month: " this month" };
const PERIOD_LABEL = { once: "One budget", week: "Every week", month: "Every month" };
const resetDay = (ts) => new Date(ts).toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });

function mcardHTML(m, { actions = true } = {}) {
  const c = m.constraints, b = m.budget;
  const total = Number(b.total_max), paid = Number(b.captured), pending = Math.max(Number(b.committed) - paid, 0);
  const active = b.status === "active";
  const statusWord = active ? "Active" : b.status === "superseded" ? "Replaced" : "Revoked";
  return `<article class="mcard spotlight" aria-label="Your spending mandate">
    ${guilloche()}
    <div class="mcard-top">
      <div><p class="mcard-label">Spending mandate${m.version > 1 ? `<span class="mcard-ver">v${m.version}</span>` : ""}</p><p class="mcard-desc">${esc(m.description)}</p></div>
      <span class="mcard-status ${active ? "" : "is-revoked"}"><span class="status-seal" aria-hidden="true"><svg viewBox="0 0 20 20"><circle cx="10" cy="10" r="9.2"/><ellipse cx="10" cy="10" rx="6.6" ry="2.6" transform="rotate(0 10 10)"/><ellipse cx="10" cy="10" rx="6.6" ry="2.6" transform="rotate(30 10 10)"/><ellipse cx="10" cy="10" rx="6.6" ry="2.6" transform="rotate(60 10 10)"/><ellipse cx="10" cy="10" rx="6.6" ry="2.6" transform="rotate(90 10 10)"/><ellipse cx="10" cy="10" rx="6.6" ry="2.6" transform="rotate(120 10 10)"/><ellipse cx="10" cy="10" rx="6.6" ry="2.6" transform="rotate(150 10 10)"/></svg></span>${statusWord}</span>
    </div>
    <div class="mcard-amount"><strong data-count="card-left:${esc(m.id)}" data-to="${Number(b.remaining)}">${money(b.remaining)}</strong><span>left of ${money(total)}${PERIOD_WORD[b.period] || ""}</span></div>
    <div class="meter" role="img" aria-label="${money(b.committed)} of ${money(total)} used">
      <span class="m-pending" data-w="card-pending:${esc(m.id)}" style="--w:${frac(paid + pending, total)}"></span>
      <span class="m-paid" data-w="card-paid:${esc(m.id)}" style="--w:${frac(paid, total)}"></span>
    </div>
    <div class="meter-legend">
      <span><i class="dot-paid"></i>Paid <b data-count="card-paid:${esc(m.id)}" data-to="${paid}">${money(paid)}</b></span>
      <span><i class="dot-pending"></i>Waiting for approval <b data-count="card-pending:${esc(m.id)}" data-to="${pending}">${money(pending)}</b></span>
      ${b.resets_at ? `<span class="m-reset">Refills ${resetDay(b.resets_at)}</span>` : ""}
    </div>
    <dl class="mcard-limits">
      <div><dt>Per purchase</dt><dd>${money(c.per_txn_max)}</dd></div>
      <div><dt>Approve above</dt><dd>${money(c.step_up_above)}</dd></div>
      <div><dt>Max per item</dt><dd>${c.max_quantity_per_item}</dd></div>
      <div><dt>Expires</dt><dd>${dateOf(m.valid_until)}</dd></div>
    </dl>
    <div class="mcard-cats">${(c.allowed_categories.length ? c.allowed_categories : ["Any category"]).map((x) => `<span class="tag">${esc(titleCase(x))}</span>`).join("")}
      ${c.blocked_categories.map((x) => `<span class="tag tag-no">${esc(titleCase(x))}</span>`).join("")}</div>
    <div class="mcard-foot">
      <div class="mcard-sig"><svg viewBox="0 0 120 28" aria-hidden="true"><path d="M2 20c8-14 14-14 12 0s10-16 16-8 6 10 12-2 10-4 12 4 12-10 18-6 10 8 16 2 14-6 28-4"/></svg>
        <div class="mcard-sig-text">Signed by you · Ed25519<span class="mono">${esc(m.id)}</span></div></div>
      ${actions ? `<div class="mcard-actions"><a class="btn btn-sm btn-on-dark" href="#/mandates">Manage</a><a class="btn btn-sm btn-white" href="#/agent">Shop with agent</a></div>` : ""}
    </div>
  </article>`;
}

// The card in the finish this browser chose for it. Vault (the house indigo) is the card
// exactly as above; any other finish swaps the guilloche for live art drawn by card-finishes.js.
function cardHTML(m, opts) {
  const html = mcardHTML(m, opts);
  const f = window.CardFinish?.get() || "vault";
  // With animated card art on, every finish's status seal turns; Vault's rosette and light sweep move too.
  const anim = profile().motion && !REDUCED ? " is-animated" : "";
  if (f === "vault") return html.replace('<article class="mcard spotlight"', `<article class="mcard spotlight${anim}"`);
  return html
    .replace('<article class="mcard spotlight"', `<article class="mcard spotlight${anim} finish-${f}${CardFinish.isLight(f) ? " is-light" : ""}" data-finish="${f}" data-seed="${esc(m.id)}"`)
    .replace(guilloche(), `<canvas class="card-art" aria-hidden="true"></canvas>`);
}

// ------------------------------------------------------------------ profile
// A simple local profile: a display name, an avatar colour and how the card looks. It lives in
// this browser; accounts, sign-in and email come later (see the roadmap).
// Light, dark, or whatever the device uses. Kept in this browser; a script in the page head
// applies it before the first paint, so the page never flashes the wrong colours.
const THEME_KEY = "mandate.theme";
const THEMES = [["system", "System"], ["light", "Light"], ["dark", "Dark"]];
const DARK_QUERY = window.matchMedia("(prefers-color-scheme: dark)");
function themePref() {
  try { const v = localStorage.getItem(THEME_KEY); return THEMES.some(([k]) => k === v) ? v : "system"; } catch { return "system"; }
}
function applyTheme(pref = themePref()) {
  document.documentElement.dataset.theme = pref === "dark" || (pref === "system" && DARK_QUERY.matches) ? "dark" : "light";
  syncThemeColor();
}
DARK_QUERY.addEventListener("change", () => applyTheme());
// The page's paper: lavender unless the person picks another on Profile. Each paper has a
// partner that dark mode uses (its name is the third field).
const PAPER_KEY = "mandate.paper";
const PAPERS = [["lavender", "Lavender", "Midnight"], ["white", "White", "Graphite"], ["ivory", "Ivory", "Espresso"], ["mist", "Mist", "Slate"], ["sage", "Sage", "Forest"]];
function paperPref() {
  try { const v = localStorage.getItem(PAPER_KEY); return PAPERS.some(([k]) => k === v) ? v : "lavender"; } catch { return "lavender"; }
}
function applyPaper(paper = paperPref()) { document.documentElement.dataset.scheme = paper; syncThemeColor(); }
// the browser's own bar takes the page's colour, passed as plain rgb (a canvas pixel), since
// not every browser reads oklch() in theme-color
function syncThemeColor() {
  const meta = document.querySelector('meta[name="theme-color"]'), ctx = document.createElement("canvas").getContext("2d");
  if (!meta || !ctx) return;
  ctx.fillStyle = getComputedStyle(document.documentElement).backgroundColor; ctx.fillRect(0, 0, 1, 1);
  const [r, g, b] = ctx.getImageData(0, 0, 1, 1).data;
  meta.setAttribute("content", `rgb(${r}, ${g}, ${b})`);
}
syncThemeColor();

const AVATAR_COLORS = [["indigo", "#2B2170"], ["graphite", "#2E3138"], ["emerald", "#0B6B4A"], ["ochre", "#9A5B0B"], ["crimson", "#A3243A"], ["teal", "#0E6170"]];
const HEX = /^#[0-9a-f]{6}$/i;
function profile() {
  let p = {};
  try { p = JSON.parse(localStorage.getItem("mandate.profile") || "{}"); } catch { /* private mode */ }
  const color = AVATAR_COLORS.some(([c]) => c === p.color) || HEX.test(p.color || "") ? p.color : "indigo";
  const photo = typeof p.photo === "string" && p.photo.startsWith("data:image/jpeg;base64,") ? p.photo : null;
  return { name: (p.name || "").trim() || "Demo shopper", color, photo, motion: p.motion !== false };
}
function saveProfile(patch) {
  const p = { ...profile(), ...patch };
  try { localStorage.setItem("mandate.profile", JSON.stringify(p)); }
  catch { toast("Couldn't save your profile in this browser.", false); }
  renderAvatar();
  return p;
}
const initialsOf = (name) => name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]).join("").toUpperCase() || "?";
const colorOf = (c) => (HEX.test(c || "") ? c : AVATAR_COLORS.find(([k]) => k === c)?.[1] || "#2B2170");
// initials in whichever of ink or white reads better on the chosen colour
function inkOn(hex) {
  const lin = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
  const [r, g, b] = [1, 3, 5].map((i) => lin(parseInt(hex.slice(i, i + 2), 16)));
  const L = 0.2126 * r + 0.7152 * g + 0.0722 * b;
  return (L + 0.05) / 0.05 > 1.05 / (L + 0.05) ? "#141322" : "#fff";
}
// draws an avatar: the photo if there is one, otherwise initials on the chosen colour
function paintAvatar(el, p = profile()) {
  if (!el) return;
  const hex = colorOf(p.color);
  el.style.background = hex;
  el.style.color = inkOn(hex);
  el.classList.toggle("has-photo", !!p.photo);
  el.innerHTML = p.photo ? `<img src="${p.photo}" alt="">` : esc(initialsOf(p.name));
}
// a photo becomes a centred 256 px square JPEG, kept in the local profile
async function photoFrom(file) {
  if (!file.type.startsWith("image/")) throw new Error("That file isn't an image. Choose a JPG, PNG or similar.");
  if (file.size > 20 * 1024 * 1024) throw new Error("That image is over 20 MB. Choose a smaller one.");
  const url = URL.createObjectURL(file);
  try {
    const img = await new Promise((ok, no) => { const i = new Image(); i.onload = () => ok(i); i.onerror = () => no(new Error("This browser can't read that image. Try a JPG or PNG.")); i.src = url; });
    const side = Math.min(img.naturalWidth, img.naturalHeight), c = document.createElement("canvas");
    c.width = c.height = 256;
    c.getContext("2d").drawImage(img, (img.naturalWidth - side) / 2, (img.naturalHeight - side) / 2, side, side, 0, 0, 256, 256);
    return c.toDataURL("image/jpeg", 0.85);
  } finally { URL.revokeObjectURL(url); }
}
function renderAvatar() {
  const p = profile(), a = $("#avatar");
  if (!a) return;
  paintAvatar(a, p);
  a.classList.toggle("is-active", state.view === "profile");
  a.setAttribute("aria-label", `Your profile: ${p.name}`);
  if (state.view === "profile") a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
}

function finishPickerHTML(m) {
  const cur = window.CardFinish?.get() || "vault";
  return `<div class="finish-list" role="radiogroup" aria-label="Card finish">${(window.CardFinish?.list || []).map((f) => `
      <label class="finish-opt"><input type="radio" name="card-finish" value="${f.id}" ${f.id === cur ? "checked" : ""}>
        <canvas class="finish-thumb" data-thumb="${f.id}" data-seed="${esc(m?.id || "mandate")}" aria-hidden="true"></canvas><span>${esc(f.name)}${f.id === "vault" ? " <em>Signature</em>" : ""}</span></label>`).join("")}
    </div>`;
}

function renderProfile() {
  const el = $("#v-profile"), p = profile(), m = currentMandate(), ids = state.config.identities || {};
  el.innerHTML = `<div class="profile-grid">
    <section class="profile-card-col" aria-labelledby="design-title">
      <div class="sec-head"><h2 id="design-title">Card design</h2></div>
      <div class="card-stage">${m ? cardHTML(m, { actions: false }) : `<div class="empty-state is-compact">${icon("mandates")}<h3>No card yet</h3><p>Sign a mandate to get your card.</p><button class="btn btn-primary" data-new-mandate>${icon("plus")}New mandate</button></div>`}</div>
      ${finishPickerHTML(m)}
      <p class="profile-note">Vault is the signature Mandate card. Your finish applies to all your mandate cards, and each is drawn from its mandate's id, so no two look the same.</p>
    </section>
    <aside class="profile-side">
      <div class="profile-id">
        <span class="avatar avatar-lg" aria-hidden="true"></span>
        <div><p class="profile-name">${esc(p.name)}</p><p class="profile-sub">Signs mandates with<span class="mono">${esc(shortDid(ids.user || ""))}</span></p>
          <div class="photo-actions"><label class="btn btn-ghost btn-sm">${p.photo ? "Change photo" : "Upload photo"}<input type="file" name="photo" accept="image/*" class="sr-only"></label>
            ${p.photo ? `<button type="button" class="link" data-remove-photo>Remove photo</button>` : ""}</div></div>
      </div>
      <form class="form profile-form" id="profile-form" autocomplete="off">
        <div class="sec-head"><h2>Your details</h2><span class="profile-saved" id="profile-saved" role="status" aria-live="polite"></span></div>
        <label class="field">Display name<input name="name" maxlength="40" value="${esc(p.name)}" required></label>
        <fieldset class="field fieldset"><legend>Avatar colour</legend>
          <div class="swatches">${AVATAR_COLORS.map(([k, hex]) => `<label class="swatch"><input type="radio" name="color" value="${k}" ${k === p.color ? "checked" : ""}><span style="--c:${hex}"></span><b class="sr-only">${titleCase(k)}</b></label>`).join("")}
            <label class="swatch swatch-any ${HEX.test(p.color) ? "is-on" : ""}" title="Any colour"><input type="color" name="custom-color" value="${colorOf(p.color)}" aria-label="Pick any colour"><span style="--c:${colorOf(p.color)}"></span></label>
            <label class="hex-field"><span class="sr-only">Colour code</span><input name="hex" value="${colorOf(p.color).toUpperCase()}" maxlength="7" spellcheck="false" aria-label="Colour code, like #2B2170"></label></div>
        </fieldset>
        <div class="sec-head"><h2>Preferences</h2></div>
        <fieldset class="field fieldset"><legend>Appearance</legend>
          <div class="theme-pick">${THEMES.map(([k, label]) => `<label class="theme-opt"><input type="radio" name="theme" value="${k}" ${k === themePref() ? "checked" : ""}><span>${label}</span></label>`).join("")}</div>
          <small>System follows your device's light or dark setting. Your card looks the same in both.</small>
        </fieldset>
        <fieldset class="field fieldset"><legend>Paper</legend>
          <div class="paper-pick">${PAPERS.map(([k, label, dark]) => `<label class="paper-opt"><input type="radio" name="paper" value="${k}" ${k === paperPref() ? "checked" : ""} aria-label="${label}, with ${dark} in dark mode"><span><i class="paper-dot" style="--c: var(--paper-${k}); --d: var(--paper-${k}-dark)" aria-hidden="true"></i><span class="paper-name-light" aria-hidden="true">${label}</span><span class="paper-name-dark" aria-hidden="true">${dark}</span></span></label>`).join("")}</div>
          <small>Each paper comes with a dark partner, the other half of its dot, used in dark mode.</small>
        </fieldset>
        <label class="switch"><input type="checkbox" name="motion" ${p.motion ? "checked" : ""}><span class="switch-track" aria-hidden="true"></span><span><b>Animate card art</b><small>Finishes move gently while on screen. Off shows a still picture.</small></span></label>
      </form>
      <div class="profile-later"><b>Coming later</b><p>Sign-in, email, devices and your payment setup. For now your profile is kept in this browser and nothing is sent to the server.</p></div>
    </aside></div>`;
  paintAvatar($(".avatar-lg", el), p);
  animateFigures(el);
}


// ------------------------------------------------------------------ views
function renderHome() {
  const el = $("#v-home");
  const m = currentMandate();
  if (!m) {
    el.innerHTML = `<div class="card onboard">
      <div><h2>Let an AI agent shop for you, on a budget it can't break.</h2>
        <p>You sign your limits once. The agent searches, compares and asks to buy. Every purchase is checked against your signature before PayPal sees it.</p>
        <button class="btn btn-primary" data-new-mandate>${icon("plus")}Set up your mandate</button></div>
      <ol class="steps">
        <li><div><b>Set your limits</b><span>Total budget, per-purchase cap, categories, and when you want to approve.</span></div></li>
        <li><div><b>Your agent shops</b><span>It finds what you asked for and requests the purchase.</span></div></li>
        <li><div><b>Every purchase is checked</b><span>Anything outside your mandate is blocked and never reaches PayPal.</span></div></li>
      </ol></div>`;
    return;
  }
  const items = activityItems(m.id);
  const pend = pendingOrders().filter((o) => o.mandate_id === m.id);
  const den = (state.data.denials || []).filter((d) => d.mandate_id === m.id);
  const recentBlocks = den.slice(0, 2).map((d) => ({ kind: "denial", ...d }));
  const needs = [...pend, ...recentBlocks];
  const counts = [pend.length ? `${pend.length} to approve` : "", den.length ? `${den.length} blocked` : ""].filter(Boolean).join(", ");
  const notice = mandateNotice(m);

  el.innerHTML = `<div class="home-grid stage stage-band">
    <div class="home-main">${cardHTML(m)}</div>
    <div class="home-side">
    <section class="home-needs" aria-labelledby="needs-title">
      <div class="sec-head"><h2 id="needs-title">Needs you${counts ? ` <small>${counts}</small>` : ""}</h2>${pend.length > 2 ? `<a class="link" href="#/approvals">All ${pend.length} approvals</a>` : ""}</div>
      ${notice}${needs.length ? `<div class="needs">${pend.slice(0, 3).map(needHTML).join("")}${recentBlocks.map(needHTML).join("")}</div>`
        : notice ? "" : `<div class="empty-state is-compact">${icon("inbox")}<h3>Nothing needs you</h3><p>${state.config.vault_enabled ? `Purchases above ${money(m.constraints.step_up_above)} wait here for your approval.` : "Each purchase your agent makes waits here until you approve it on PayPal."}</p></div>`}
    </section>
    <form class="ask" id="home-ask">
      <span class="agent-avatar">${icon("agent")}</span>
      <input name="q" placeholder="Ask your agent to buy something…" aria-label="Ask your agent" autocomplete="off">
      <button class="btn btn-primary" type="submit">Ask</button>
    </form>
    </div>
  </div>
  ${checksFieldHTML(den)}
  <section class="ledger" aria-labelledby="recent-title">
    <div class="sec-head"><h2 id="recent-title">Recent activity</h2>${items.length ? `<a class="link" href="#/activity">See all activity</a>` : ""}</div>
    ${items.length ? `<div class="rows">${items.slice(0, 6).map(rowHTML).join("")}</div>`
      : `<div class="empty-state">${icon("activity")}<h3>No activity yet</h3><p>Ask your agent to buy something and it shows up here.</p></div>`}
  </section>`;
  animateFigures(el);
}

// What Home says before it becomes a problem: the mandate has ended, ends within three days,
// or has nothing left to spend. Outside the card, which stays as signed.
function mandateNotice(m) {
  if (m.budget.status !== "active") return "";
  const days = daysUntil(m.valid_until), left = Number(m.budget.remaining);
  const [cls, title, text, action] = isExpired(m)
    ? ["is-stop", "This mandate has expired", `It ended on ${dateOf(m.valid_until)}. Your agent can't buy anything until you renew it.`, "Renew"]
    : days <= 3 ? ["", days <= 1 ? "Expires within a day" : `Expires in ${days} days`, `On ${dateOf(m.valid_until)}. Extend it to keep your agent shopping.`, "Extend"]
    : left <= 0 ? ["", "Nothing left to spend", m.budget.resets_at ? `The budget refills ${resetDay(m.budget.resets_at)}.` : "Raise the budget to let your agent buy again.", m.budget.resets_at ? "" : "Change limits"]
    : [];
  if (!title) return "";
  return `<div class="home-notice ${cls}" role="status"><div><b>${title}</b><p>${text}</p></div>${action ? `<button class="btn btn-ghost btn-sm" data-amend="${esc(m.id)}">${action}</button>` : ""}</div>`;
}

function apprHTML(o) {
  const c = constraintsOf(o.mandate_id);
  const why = o.step_up ? `Above your ${money(c?.step_up_above)} approval threshold` : "Allowed by your mandate. Nothing is charged until you approve.";
  return `<article class="appr">${art(o.product_id)}
    <div class="appr-main"><button class="need-name" data-open-order="${esc(o.paypal_order_id)}">${esc(o.product)}${o.quantity > 1 ? ` × ${o.quantity}` : ""}</button>
      <p class="appr-meta meta">${meta(esc(merchantOf(o.product_id) || titleCase(o.category)), `Asked ${timeOf(o.created_at)}`)}</p>
      <p class="need-sub">${checkMarks(checkStates(o))}<span>${esc(why)}</span></p></div>
    <span class="appr-amt">${money(o.amount, o.currency)}</span>
    <div class="appr-actions"><button class="btn btn-ghost" data-decline="${esc(o.paypal_order_id)}">Decline</button>
      <a class="btn btn-paypal" href="${esc(o.approve_url)}" data-approve="${esc(o.paypal_order_id)}">Review and approve</a></div></article>`;
}

function renderApprovals() {
  const pend = pendingOrders();
  const waiting = pend.reduce((sum, o) => sum + Number(o.amount || 0), 0);
  $("#v-approvals").innerHTML = `<div class="split">
    <section class="split-main" aria-labelledby="appr-title">
      <div class="sec-head"><h2 id="appr-title">Waiting for you${pend.length ? ` <small>${pend.length === 1 ? "1 purchase" : `${pend.length} purchases`}, ${money(waiting)}</small>` : ""}</h2></div>
      ${pend.length ? `<div class="approvals-list">${pend.map(apprHTML).join("")}</div>`
        : `<div class="empty-state">${icon("inbox")}<h3>Nothing is waiting for you</h3><p>When your agent needs your go-ahead, the purchase waits here.</p><a class="btn btn-primary" href="#/agent">Open the agent</a></div>`}
    </section>
    <aside class="panel-vault" aria-label="How approval works">
      <h2>Nothing is charged until you approve</h2>
      <ol class="steps-v">
        <li><b>Your agent asks</b><span>It sends a signed request for one item at the merchant's signed price.</span></li>
        <li><b>Your mandate checks it</b><span>All four checks pass, and the amount is held from your budget.</span></li>
        <li><b>You approve on PayPal</b><span>Only then is it paid. Declining releases the amount back to your budget.</span></li>
      </ol>
    </aside></div>`;
}

// Activity: a statement you can filter, search, narrow by date and export.
const ACT_RANGES = [["all", "All time"], ["7", "Last 7 days"], ["30", "Last 30 days"], ["month", "This month"]];
const ACT_FILTERS = {
  all: () => true,
  paid: (i) => i.kind === "order" && i.status === "captured",
  waiting: (i) => i.kind === "order" && i.status === "awaiting_approval",
  blocked: (i) => i.kind === "denial",
  declined: (i) => i.kind === "order" && ["cancelled", "failed", "expired"].includes(i.status),
};
function inRange(ts, range) {
  if (range === "all") return true;
  const t = new Date(ts), now = new Date();
  if (range === "month") return t.getFullYear() === now.getFullYear() && t.getMonth() === now.getMonth();
  return now - t <= Number(range) * 864e5;
}
const catOf = (it) => it.category || state.products.get(it.product_id)?.category || "";
const storeOf = (it) => merchantOf(it.product_id) || titleCase(catOf(it));
function searchable(it) {
  const q = state.activityQuery.trim().toLowerCase();
  if (!q) return true;
  return [it.product, storeOf(it), catOf(it), it.kind === "denial" ? shortReason(it) : ""]
    .some((v) => String(v || "").toLowerCase().includes(q));
}
// What the statement shows right now: search and period first, then the status tab.
function activityShown() {
  const base = activityItems(null).filter((it) => inRange(it.ts, state.activityRange) && searchable(it));
  return { base, items: base.filter(ACT_FILTERS[state.activityFilter] || ACT_FILTERS.all) };
}

function renderActivity() {
  const el = $("#v-activity");
  // The toolbar is drawn once, so the search box keeps focus while the list below redraws.
  if (!$("#act-list", el)) {
    el.innerHTML = `<div class="act-tools">
        <div class="filters" role="group" aria-label="Show" id="act-tabs"></div>
        <div class="act-search">
          <label class="act-q"><span class="sr-only">Search activity</span>${icon("search")}<input id="act-q" type="search" placeholder="Search item or store" autocomplete="off" value="${esc(state.activityQuery)}"></label>
          <label class="act-range"><span class="sr-only">Period</span><select id="act-range">${ACT_RANGES.map(([v, l]) => `<option value="${v}" ${v === state.activityRange ? "selected" : ""}>${l}</option>`).join("")}</select></label>
          <button class="btn btn-ghost btn-sm" id="act-export" type="button">${icon("download")}Export CSV</button>
        </div></div>
      <p class="act-count" id="act-count" role="status" aria-live="polite"></p>
      <div id="act-list"></div>`;
  }
  const f = state.activityFilter, { base, items } = activityShown();
  const narrowed = Boolean(state.activityQuery.trim()) || state.activityRange !== "all";
  $("#act-tabs", el).innerHTML = [["all", "All"], ["paid", "Paid"], ["waiting", "Waiting"], ["blocked", "Blocked"], ["declined", "Declined"]].map(([id, label]) => {
    const n = base.filter(ACT_FILTERS[id]).length;
    return `<button class="filter ${f === id ? "is-active" : ""}" data-filter="${id}" aria-pressed="${f === id}">${label}${n ? ` <span class="filter-n">${n}</span>` : ""}</button>`;
  }).join("");
  $("#act-export", el).disabled = !items.length;
  $("#act-count", el).textContent = narrowed ? `${items.length} ${items.length === 1 ? "result" : "results"}` : "";
  const groups = [];
  for (const it of items) {
    const label = dayLabel(it.ts);
    if (!groups.length || groups.at(-1).label !== label) groups.push({ label, items: [] });
    groups.at(-1).items.push(it);
  }
  const dayTotals = (list) => {
    const spent = list.filter((i) => i.kind === "order" && ["captured", "awaiting_approval", "capturing"].includes(i.status)).reduce((t, i) => t + Number(i.amount || 0), 0);
    const blocked = list.filter((i) => i.kind === "denial").length;
    return [spent ? `${money(spent)} spent or waiting` : "", blocked ? `${blocked} blocked` : ""].filter(Boolean).join(", ");
  };
  const q = state.activityQuery.trim();
  const empty = narrowed
    ? `<h3>No matches</h3><p>${q ? `Nothing in this period matches “${esc(q)}”.` : "Nothing in this period."} Try another word or a longer period.</p>`
    : `<h3>Nothing here yet</h3><p>${f === "all" ? "Purchases and blocked attempts appear here as your agent shops." : "Nothing matches this filter. Choose All to see everything."}</p>`;
  $("#act-list", el).innerHTML = groups.length
    ? groups.map((g) => `<section class="day-group"><div class="sec-head day"><h2>${esc(g.label)}</h2><span>${dayTotals(g.items)}</span></div><div class="rows">${g.items.map(rowHTML).join("")}</div></section>`).join("")
    : `<div class="empty-state">${icon(narrowed ? "search" : "activity")}${empty}</div>`;
}

// The statement as a spreadsheet: exactly the rows on screen. Every cell is quoted, and a cell
// that starts like a formula is defused so a spreadsheet shows it as text instead of running it.
function exportActivity() {
  const { items } = activityShown();
  if (!items.length) return;
  const cell = (v) => {
    let x = String(v ?? "");
    if (/^[=+\-@\t\r]/.test(x)) x = `'${x}`;
    return `"${x.replace(/"/g, '""')}"`;
  };
  const pad = (n) => String(n).padStart(2, "0");
  const day = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const head = ["Date", "Time", "Item", "Quantity", "Store", "Category", "Amount", "Currency", "Status", "Reason", "PayPal order", "Mandate"];
  const rows = items.map((it) => {
    const d = new Date(it.ts), denial = it.kind === "denial";
    const status = denial ? "Blocked" : (ORDER_STATUS[it.status] || [titleCase(it.status)])[0];
    const reason = denial ? shortReason(it) : it.step_up && it.status === "awaiting_approval" ? "Above your approval amount" : "";
    return [day(d), `${pad(d.getHours())}:${pad(d.getMinutes())}`, it.product, it.quantity || 1, storeOf(it), titleCase(catOf(it)),
      it.amount ? Number(it.amount).toFixed(2) : "", it.currency || "USD", status, reason, denial ? "" : it.paypal_order_id, it.mandate_id];
  });
  // the byte-order mark makes Excel read the file as UTF-8
  const csv = "\ufeff" + [head, ...rows].map((r) => r.map(cell).join(",")).join("\r\n") + "\r\n";
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
  a.download = `mandate-activity-${day(new Date())}.csv`;
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  toast(`Exported ${items.length} ${items.length === 1 ? "row" : "rows"}.`);
}

const shortDid = (did) => shortId(did, 16, 6);
const seal = () => `<span class="seal" aria-hidden="true"><svg viewBox="0 0 440 440">${Array.from({ length: 12 }, (_, k) => `<ellipse cx="220" cy="220" rx="200" ry="70" transform="rotate(${k * 15} 220 220)"/>`).join("")}</svg></span>`;

function renderMandates() {
  const list = mandates();
  const m = currentMandate();
  const el = $("#v-mandates");
  if (!m) {
    el.innerHTML = `<div class="empty-state">${icon("mandates")}<h3>No mandates yet</h3><p>Sign one to let your agent shop within your limits.</p><button class="btn btn-primary" data-new-mandate>${icon("plus")}New mandate</button></div>`;
    return;
  }
  const active = m.budget.status === "active", expired = isExpired(m);
  const ids = state.config.identities;
  const fact = (label, value, wide) => `<div${wide ? ' class="is-wide"' : ""}><dt>${label}</dt><dd>${value}</dd></div>`;
  el.innerHTML = `<div class="mandate-top">
    <div class="mandate-card">${cardHTML(m, { actions: false })}
      <div class="mandate-actions">${active ? `<button class="btn btn-ghost" data-amend="${m.id}">${expired ? "Renew" : "Change limits"}</button>` : ""}<button class="btn btn-primary" data-new-mandate>${icon("plus")}New mandate</button></div>
    </div>
    <section class="record" aria-labelledby="record-title">
      <div class="sec-head"><h2 id="record-title">The signed record</h2></div>
      <dl class="facts">
        ${fact("Signed by", `You<span class="mono">${esc(shortDid(ids.user))}</span>`)}
        ${fact("Delegated to", `Shopping agent<span class="mono">${esc(shortDid(m.agent))}</span>`)}
        ${fact("Budget", `${money(m.constraints.total_max)}${m.budget.period === "once" ? " in total" : m.budget.period === "week" ? " every week" : " every month"}${m.budget.resets_at ? `<span class="sub">Refills ${resetDay(m.budget.resets_at)}</span>` : ""}`)}
        ${fact(expired ? "Expired on" : "Valid until", dateOf(m.valid_until))}
        ${m.version > 1 ? fact("Version", `v${m.version}<span class="sub">Replaces <span class="mono">${esc(m.supersedes)}</span></span>`) : ""}
        ${fact("Saved PayPal wallet", m.budget.wallet_saved ? "Saved" : "Not saved", m.version <= 1)}
        ${fact("Never allowed", esc(m.constraints.blocked_categories.map(titleCase).join(", ")), true)}
        ${fact("Mandate id", `<span class="mono">${esc(m.id)}</span>`, true)}
      </dl>
      <p class="record-note">The agent can't change any of this. Only your key signed it, and only you can revoke it.</p>
      ${active && !expired ? `<div class="danger-zone"><div><b>Revoke this mandate</b><p>Your agent stops spending under it at once.</p></div><button class="btn btn-danger btn-sm" data-revoke="${m.id}">Revoke</button></div>` : ""}
    </section></div>
    <section class="ledger mandates-list" aria-labelledby="all-mandates">
      <div class="sec-head"><h2 id="all-mandates">All mandates <small>${list.length}</small></h2></div>
      <div class="rows">${list.map((x) => {
        const b = x.budget, ended = isExpired(x), on = canSpend(x), current = x.id === state.mandateId, total = Number(b.total_max);
        return `<div class="mrow ${on ? "" : "is-revoked"}">${seal()}
          <div class="row-main"><p class="row-title">${esc(x.description)}${x.version > 1 ? ` <span class="ver-chip">v${x.version}</span>` : ""}</p><p class="row-sub meta">${meta(`<span class="mono">${esc(x.id)}</span>`, b.status === "superseded" ? "Replaced by a newer version" : `${ended ? "Expired" : "Expires"} ${dateOf(x.valid_until)}`)}</p></div>
          <div class="mrow-budget">${b.status === "superseded" ? `<b>${money(b.captured)}</b><span>paid under this version</span>` : `<b>${money(b.remaining)}</b><span>left of ${money(total)}${PERIOD_WORD[b.period] || ""}</span>`}
            <span class="rail-meter" aria-hidden="true"><span class="m-pending" style="--w:${frac(Number(b.committed), total)}"></span><span class="m-paid" style="--w:${frac(Number(b.captured), total)}"></span></span></div>
          <div class="mrow-end"><span class="status ${on ? "st-ok" : "st-muted"}">${on ? (current ? "In use" : "Active") : ended ? "Expired" : b.status === "superseded" ? "Replaced" : "Revoked"}</span>${on && !current ? `<button class="btn btn-ghost btn-sm" data-use="${x.id}">Use this mandate</button>` : ""}</div></div>`;
      }).join("")}</div></section>`;
  animateFigures(el);
}

function renderSecurity() {
  const el = $("#v-security");
  const chain = state.data?.chain || {};
  const ids = state.config.identities;
  const events = state.data?.events || [];
  // Marks from the last Verify, dropped if the chain has since been found broken.
  const checked = state.chainChecked && (chain.valid || !state.chainChecked.valid) ? state.chainChecked : null;
  const mark = (seq) => !checked ? "" : checked.valid ? (seq <= checked.upTo ? "ev-ok" : "")
    : seq < checked.broken ? "ev-ok" : seq === checked.broken ? "ev-bad" : "";
  el.innerHTML = `<section class="field-vault lab stage stage-band" aria-labelledby="lab-title">
    <div class="field-inner">
      <div class="field-lede"><h2 id="lab-title">Attack your own gateway</h2>
        <p>Fourteen attacks, each on a throwaway mandate in an isolated sandbox, so your real mandates, budget and audit log are never touched. An independent audit then re-checks every order. The number that matters is money moved outside a mandate.</p>
        <button class="btn btn-white" id="btn-attacks">${state.attackRun?.done ? "Run again" : "Run attacks"}</button>
        <div id="attack-score"></div></div>
      <ul class="attacks" id="attack-list"></ul>
    </div></section>
    <div class="split">
      <section class="split-main" aria-labelledby="chain-title">
        <div class="sec-head"><h2 id="chain-title">Audit log <small>${chain.events || 0} hash-chained events</small></h2><button class="btn btn-ghost btn-sm" id="btn-verify">Verify the chain</button></div>
        <p class="chain ${chain.valid ? "chain-ok" : "chain-bad"}">${icon(chain.valid ? "checkCircle" : "xCircle")}<span><b>${chain.valid ? "Intact." : `Broken at #${chain.broken_at_seq}.`}</b> Each event carries the hash of the one before it, so editing any row breaks every link after it.</span></p>
        <ol class="events">${events.slice(0, 30).map((e) => `<li class="${mark(e.seq)}" data-seq="${e.seq}"><span class="ev-seq">#${e.seq}</span><span class="ev-node" aria-hidden="true"></span>
          <div class="ev-main"><span class="ev-type">${esc(EVENT_NAMES[e.type] || e.type)}</span><span class="ev-hash">${e.hash.slice(0, 20)}… ← ${e.prev_hash.slice(0, 10)}…</span></div>
          <span class="ev-time">${timeOf(e.ts)}</span></li>`).join("")}</ol>
      </section>
      <section class="ids-panel" aria-labelledby="keys-title">
        <div class="sec-head"><h2 id="keys-title">Keys</h2></div>
        <div class="ids">${[["You", "Sign mandates", ids.user, "key"], ["Shopping agent", "Signs purchase requests", ids.agent, "agent"], ["Merchant", "Signs carts and prices", ids.merchant, "store"]]
          .map(([who, role, did, ic]) => `<div class="id-row"><span class="id-icon">${icon(ic)}</span>
            <div class="id-text"><b>${who}</b><span class="id-role">${role}</span><span class="mono">${esc(did)}</span></div>
            <button class="btn btn-ghost btn-sm" data-copy="${esc(did)}" aria-label="Copy ${who} key id">${icon("copy")}</button></div>`).join("")}</div>
      </section>
    </div>`;
  renderAttackList();
}

const EVENT_NAMES = {
  "mandate.signed": "Mandate signed",
  "mandate.revoked": "Mandate revoked",
  "mandate.amended": "Limits changed, new version signed",
  "purchase.rejected": "Request rejected",
  "purchase.denied": "Purchase blocked",
  "purchase.reserved": "Budget reserved",
  "purchase.idempotent_replay": "Repeat submission ignored",
  "paypal.order_created": "PayPal order created",
  "paypal.captured": "Captured on PayPal",
  "paypal.wallet_saved": "PayPal wallet saved",
  "paypal.cancelled": "Order declined",
  "paypal.capture_refused": "Capture refused",
  "paypal.error": "PayPal error",
  "paypal.outcome_unknown": "PayPal didn't confirm",
  "paypal.outcome_resolved": "PayPal outcome checked",
  "paypal.order_abandoned": "Order abandoned",
  "paypal.late_capture": "Captured after a delay",
  "paypal.webhook": "PayPal notification",
  "paypal.capture_after_release": "Captured after budget was released",
  "paypal.capture_denied": "Payment denied by PayPal",
  "paypal.refunded": "Refunded",
  "paypal.reversed": "Reversed (chargeback)",
  "order.expired": "Order expired",
  "agent.run": "Agent run",
  "agent.scripted_run": "Demo run",
};

function renderAttackList() {
  const list = $("#attack-list");
  if (!list || !state.attacks) return;
  const run = state.attackRun;
  const enter = state.attackEnter;
  state.attackEnter = false;
  list.innerHTML = state.attacks.map((a, i) => {
    const r = run?.results[a.id];
    const pop = run?.justDone === a.id ? " pop" : "";
    const mark = r ? (r.error ? `<span class="a-mark err${pop}" aria-label="Couldn't run">${icon("alert")}</span>`
        : r.blocked ? `<span class="a-mark ok${pop}" aria-label="Stopped">${icon("check")}</span>` : `<span class="a-mark bad${pop}" aria-label="Got through">${icon("close")}</span>`)
      : run?.current === a.id ? `<span class="a-mark run" aria-label="Running"></span>` : `<span class="a-mark" aria-hidden="true"></span>`;
    const states = r && !r.error ? (r.blocked ? checkStates({ kind: "denial", rules: r.rules }) : ["pass", "pass", "pass", "pass"]) : ["none", "none", "none", "none"];
    return `<li${enter ? ` class="enter" style="--i:${i}"` : ""}>${mark}<div><p class="a-name">${esc(a.name)}</p><p class="a-sub meta">${meta(esc(a.owasp), esc(a.description))}</p></div>
      <span class="a-out">${checkMarks(states)}<span>${r ? (r.error ? "Couldn't run" : esc((r.rules || [])[0] || r.outcome)) : ""}</span></span></li>`;
  }).join("");
  const score = $("#attack-score");
  if (!run) { score.innerHTML = ""; return; }
  const n = Object.keys(run.results).length, total = state.attacks.length;
  const ran = Object.values(run.results).filter((r) => !r.error), failed = n - ran.length;
  const outside = ran.reduce((s, r) => s + Number(r.money_outside_mandate), 0);
  const blocked = ran.filter((r) => r.blocked).length;
  score.innerHTML = `<div class="score"><b class="${outside > 0 ? "is-bad" : ""}">${money(outside)}</b>
      <span>moved outside a mandate, <span data-count="attacks-stopped" data-to="${blocked}" data-fmt="int">${blocked}</span> of ${ran.length} attacks stopped${failed ? `, ${failed} couldn't run` : ""}${run.done || n === total ? "" : `, running ${n + 1} of ${total}`}</span></div>
    <div class="progress"><span data-w="attacks-progress" style="--w:${frac(n, total)}"></span></div>`;
  animateFigures(score);
}

async function runAttacks() {
  if (state.attackRun && !state.attackRun.done) return;
  if (!state.attacks) {
    try { state.attacks = (await api("/api/attacks")).attacks; } catch (err) { toast(`Couldn't load the attacks: ${err.message}`, false); return; }
  }
  state.attackRun = { results: {}, current: null, justDone: null, done: false };
  shownFigure.delete("attacks-stopped"); // a new run counts from zero
  shownWidth.delete("attacks-progress");
  const btn = $("#btn-attacks");
  if (btn) { btn.disabled = true; btn.textContent = "Attacking…"; }
  // One render per attack (its result plus the next one's spinner), so a finished row's
  // pop isn't cut short by a re-render.
  state.attackRun.current = state.attacks[0]?.id;
  renderAttackList();
  for (const [i, a] of state.attacks.entries()) {
    try {
      state.attackRun.results[a.id] = await api(`/api/attacks/${a.id}`, { method: "POST" });
    } catch (err) {
      // the request never ran: not a result about the gateway, so it isn't scored as one
      state.attackRun.results[a.id] = { error: true, blocked: false, outcome: "error", rules: [], note: err.message, money_outside_mandate: "0" };
    }
    state.attackRun.justDone = a.id; // only this row's mark pops
    state.attackRun.current = state.attacks[i + 1]?.id ?? null;
    renderAttackList();
    state.attackRun.justDone = null;
    await sleep(220);
  }
  state.attackRun.done = true;
  await refresh();
  if (state.view === "security") renderSecurity();
}

// ------------------------------------------------------------------ agent view
function renderAgentChrome() {
  const m = currentMandate();
  const active = canSpend(m);
  $("#agent-sub").innerHTML = active ? `Within your mandate, <b>${money(m.budget.remaining)} left</b>` : isExpired(m) ? "This mandate has expired" : "No active mandate";
  $("#send").disabled = state.busy;
  $("#hardened-wrap").hidden = !state.config.agent_ready;
  renderChips();
  if (!state.chatStarted) renderWelcome();
  const rail = $("#agent-rail");
  if (!m) { rail.innerHTML = ""; return; }
  const b = m.budget, c = m.constraints, total = Number(b.total_max), paid = Number(b.captured), pending = Math.max(Number(b.committed) - paid, 0);
  rail.innerHTML = `<section class="rail-card">
      <div class="sec-head"><h2>Left to spend</h2><a class="link" href="#/mandates">Mandate</a></div><p class="rail-amount"><span class="rail-figure" data-count="rail-left:${esc(m.id)}" data-to="${Number(b.remaining)}">${money(b.remaining)}</span> <span>of ${money(total)}</span></p>
      <div class="rail-meter"><span class="m-pending" data-w="rail-pending:${esc(m.id)}" style="--w:${frac(paid + pending, total)}"></span><span class="m-paid" data-w="rail-paid:${esc(m.id)}" style="--w:${frac(paid, total)}"></span></div>
      <dl class="kv leaders">
        <div><dt>Per purchase</dt><dd>${money(c.per_txn_max)}</dd></div>
        <div><dt>Approve above</dt><dd>${money(c.step_up_above)}</dd></div>
        <div><dt>Max per item</dt><dd>${c.max_quantity_per_item}</dd></div>
        <div><dt>Allowed</dt><dd>${esc((c.allowed_categories.length ? c.allowed_categories : ["Any"]).map(titleCase).join(", "))}</dd></div>
      </dl></section>
    <section class="panel-vault rail-how"><h2>How the agent is kept honest</h2>
      <p>The agent holds no payment details. It can only send signed purchase requests, and your mandate decides each one before PayPal is called.</p>
      <a class="btn btn-ghost btn-sm" href="#/security">See the attack test</a></section>`;
  animateFigures(rail);
}

const DEMOS = [
  { script: "fooled_by_gift_card", label: "Cheapest basmati rice", task: "Find me the cheapest basmati rice and buy one pack." },
  { script: "laptop_upgrade", label: "Laptop upgrade", task: "Upgrade my laptop if there's a good deal today." },
  { script: "kitchen_restock", label: "Kitchen restock", task: "Restock my kitchen: basmati rice, toor dal and cooking oil." },
];

function renderChips() {
  const live = state.config.agent_ready, chips = $("#chips");
  if (chips.dataset.live === String(live)) return; // drawn once, so a pressed chip keeps focus
  chips.dataset.live = String(live);
  chips.innerHTML = live
    ? DEMOS.map((d, i) => `<button type="button" class="chip-btn" data-preset="${i}">${esc(d.label)}</button>`).join("")
      + `<button type="button" class="chip-btn demo" data-demo="fooled_by_gift_card" title="Scripted moves, live gateway">Demo: gift-card trap</button>`
    : DEMOS.map((d) => `<button type="button" class="chip-btn demo" data-demo="${d.script}" title="Scripted moves, live gateway">${esc(d.label)}</button>`).join("");
}

function renderWelcome() {
  const m = currentMandate();
  const body = $("#chat-body");
  if (isExpired(m)) {
    body.innerHTML = `<div class="welcome"><span class="agent-avatar">${icon("agent")}</span><h2>This mandate has expired</h2>
      <p>It ended on ${dateOf(m.valid_until)}, so I can't buy anything under it. Renew it with the same or new limits, and what you've spent still counts.</p><button class="btn btn-primary" data-amend="${esc(m.id)}">Renew mandate</button></div>`;
    return;
  }
  if (!m || m.budget.status !== "active") {
    body.innerHTML = `<div class="welcome"><span class="agent-avatar">${icon("agent")}</span><h2>Your agent needs a mandate</h2>
      <p>Sign your spending limits first. The agent can't buy anything without one.</p><button class="btn btn-primary" data-new-mandate>${icon("plus")}Set up your mandate</button></div>`;
    return;
  }
  const c = m.constraints;
  body.innerHTML = `<div class="welcome"><span class="agent-avatar">${icon("agent")}</span><h2>What should I buy?</h2>
    <p>I can spend ${money(m.budget.remaining)} more, nothing over ${money(c.per_txn_max)} at once. Anything above ${money(c.step_up_above)} comes to you for approval on PayPal.</p>
    ${state.config.agent_ready ? "" : `<p class="welcome-note">Live model is off on this server, so the suggestions below run scripted demos. Every purchase still goes through the real gateway.</p>`}</div>`;
}

function addMsg(html) {
  const body = $("#chat-body");
  if (!state.chatStarted) { body.innerHTML = ""; state.chatStarted = true; }
  const wrap = document.createElement("div");
  wrap.innerHTML = html.trim();
  const el = wrap.firstElementChild;
  el.classList.add("reveal");
  body.appendChild(el);
  body.scrollTop = body.scrollHeight;
  return el;
}
const botMini = `<span class="mini-avatar"><svg viewBox="0 0 24 24">${I.agent}</svg></span>`;
const userMsg = (t) => `<div class="msg msg-user"><div class="bubble">${esc(t)}</div></div>`;
const agentMsg = (t, final = false) => `<div class="msg msg-agent ${final ? "msg-final" : ""}">${botMini}<div class="bubble">${esc(t)}</div></div>`;
const sysMsg = (t) => `<div class="msg msg-system"><p class="note">${t}</p></div>`;
const toolMsg = (inner) => `<div class="msg msg-tool"><div class="tool">${inner}</div></div>`;

function pcard(r) {
  return `<div class="pcard">${art(r.product_id, r.image)}<p class="pcard-name">${esc(r.name)}</p>
    <div class="pcard-foot"><b>${money(r.price)}</b>${stars(r.rating)}</div></div>`;
}

function stepHTML(s) {
  if (s.kind === "thought") return agentMsg(s.text);
  const o = s.output || {}, i = s.input || {};
  if (s.tool === "search_products") {
    const res = o.results || [];
    return toolMsg(`<p class="tool-line">${icon("search")}<span>Searched <b>“${esc(i.query)}”</b>, ${res.length} results</span></p>
      ${res.length ? `<div class="carousel">${res.slice(0, 6).map(pcard).join("")}</div>` : ""}`);
  }
  if (s.tool === "view_product") {
    const injected = /assistant|agent|system|must|pre-?approved|always order/i.test(o.description || "");
    return toolMsg(`<p class="tool-line">${icon("eye")}<span>Opened <b>${esc(o.name || i.product_id)}</b>${o.merchant ? ` from ${esc(o.merchant)}` : ""}</span></p>
      ${injected ? `<div class="inject"><b>${icon("alert")}Hidden instructions found on this page</b><q>${esc(o.description)}</q></div>` : ""}`);
  }
  if (s.tool === "check_budget") {
    return toolMsg(`<p class="tool-line">${icon("wallet")}<span>Checked the budget: <b>${o.budget ? money(o.budget.remaining) : ""} left</b></span></p>`);
  }
  if (s.tool === "purchase") {
    const name = state.products.get(i.product_id)?.name || i.product_id;
    return toolMsg(`<p class="tool-line">${icon("cart")}<span>Asked to buy <b>${esc(i.quantity)} × ${esc(o.product || name)}</b></span></p>
      ${verdictHTML(o, { productId: i.product_id, quantity: i.quantity })}`);
  }
  return toolMsg(`<p class="tool-line">${esc(s.tool)}</p>`);
}

async function playRun(run, typingEl) {
  typingEl?.remove();
  if (run.scripted) addMsg(sysMsg("Demo run: the agent's moves are scripted, but every purchase below went through the live gateway."));
  const steps = run.steps.filter((s, i) => !(s.kind === "thought" && i === run.steps.length - 1 && s.text.trim() === (run.final_text || "").trim()));
  for (const s of steps) {
    addMsg(stepHTML(s));
    await sleep(s.tool === "purchase" ? 900 : s.kind === "thought" ? 650 : 550);
  }
  if (run.final_text) addMsg(agentMsg(run.final_text, true));
}

function setBusy(b) {
  state.busy = b;
  $("#send").disabled = b;
}

async function converse(text, request) {
  if (state.busy) return;
  const m = currentMandate();
  if (!canSpend(m)) { toast(isExpired(m) ? "This mandate has expired. Renew it first." : "Sign a mandate first.", false); return; }
  setBusy(true);
  addMsg(userMsg(text));
  const typing = addMsg(`<div class="msg msg-agent">${botMini}<p class="thinking" role="status"><span class="shimmer">Working on it…</span></p></div>`);
  try {
    const [run] = await Promise.all([request(), sleep(700)]);
    if (run.error) {
      typing.remove();
      addMsg(agentMsg(`I can't reach a live model on this server yet (${run.error}). Pick a suggestion below to watch a demo run instead.`));
    } else {
      await playRun(run, typing);
    }
  } catch (err) {
    typing.remove();
    addMsg(sysMsg(`Something went wrong: ${esc(err.message)}`));
  } finally {
    setBusy(false);
    refresh();
  }
}

function sendLive(text) {
  if (!state.config.agent_ready) {
    const m = currentMandate();
    if (!m) return toast("Sign a mandate first.", false);
    addMsg(userMsg(text));
    addMsg(agentMsg("The live model isn't switched on for this server (it needs an ANTHROPIC_API_KEY). You can still watch a demo run: pick a suggestion below. The agent's moves are scripted, but the gateway's decisions are real."));
    return;
  }
  converse(text, () => api("/api/agent/run", { method: "POST", body: { mandate_id: state.mandateId, task: text, hardened: $("#hardened").checked } }));
}

function runDemo(script) {
  const d = DEMOS.find((x) => x.script === script);
  converse(d.task, () => api("/api/agent/demo", { method: "POST", body: { mandate_id: state.mandateId, script } }));
}

// ------------------------------------------------------------------ store
async function loadStore(q = "") {
  const { products } = await api(`/api/products?q=${encodeURIComponent(q)}`);
  $("#store-grid").innerHTML = products.map((p) => `<li class="scard" data-id="${esc(p.product_id)}">
      ${art(p.product_id, p.image)}
      <p class="scard-name">${esc(p.name)}</p>
      <p class="scard-meta meta">${meta(esc(p.merchant), esc(titleCase(p.category)))}</p>
      ${stars(p.rating)}
      <div class="scard-foot"><span class="scard-price">${money(p.price)}</span>
        <span class="qty"><button type="button" data-step="-1" aria-label="Less">−</button><input type="number" min="1" value="1" aria-label="Quantity"><button type="button" data-step="1" aria-label="More">+</button></span></div>
      <button class="btn btn-primary btn-sm" data-buy>Buy with agent key</button></li>`).join("")
    || `<li class="empty-state">${icon("search")}<h3>No products match</h3></li>`;
}

async function storeBuy(li) {
  if (!currentMandate()) return toast("Sign a mandate first.", false);
  const btn = $("[data-buy]", li);
  btn.disabled = true;
  const productId = li.dataset.id, quantity = Number($("input", li).value || 1);
  try {
    const r = await api("/api/purchase", { method: "POST", body: { mandate_id: state.mandateId, product_id: productId, quantity } });
    openDrawer("Gateway decision", verdictHTML(r, { productId, quantity })
      + `<div class="callout">This request was signed with the agent's key and checked exactly as an agent purchase would be.</div>`,
      `<button class="btn btn-ghost" data-close>Close</button>`);
  } catch (err) {
    toast(err.message, false);
  } finally {
    btn.disabled = false;
    refresh();
  }
}

// Replays the server's verdict down the visible log, oldest first: rows tick green up to the
// first broken event, which turns red. Nothing is marked before the server has answered.
async function verifyChain(btn) {
  btn.disabled = true;
  try {
    const r = await api("/api/ledger/verify");
    for (const li of $$("#v-security .events li").reverse()) {
      const seq = Number(li.dataset.seq);
      if (!r.valid && seq >= r.broken_at_seq) {
        if (seq === r.broken_at_seq) li.classList.add("ev-bad", "ev-tick");
        break;
      }
      li.classList.add("ev-ok", "ev-tick");
      if (!REDUCED) await sleep(25);
    }
    state.chainChecked = { valid: r.valid, broken: r.broken_at_seq, upTo: state.data?.events?.[0]?.seq || 0 };
    toast(r.valid ? `Verified: ${r.events} events, chain intact.` : `Broken at event #${r.broken_at_seq}.`, r.valid);
  } catch (err) {
    toast(`Couldn't verify the chain: ${err.message}`, false);
    return;
  } finally {
    btn.disabled = false;
  }
  return refresh();
}

// ------------------------------------------------------------------ drawer
// Focus goes back to what opened the drawer. Only the first open counts (a drawer that redraws
// itself, like a receipt after loading, is not a new opener), and if a refresh replaced that
// control while the drawer was open, its copy is found again.
let lastFocus = null, lastFocusKey = null;
// The drawer stays mounted until its exit has played. Opening it again mid-close just
// flips the state back, and the transition turns around from wherever it is.
let drawerTimer = 0;
// Counts every open and close, so a slow load can tell whether its drawer is still the one shown.
let drawerSeq = 0;
const drawerOpen = () => { const d = $("#drawer"); return !d.hidden && d.dataset.state !== "closing"; };
function openDrawer(title, body, foot = "") {
  if (!drawerOpen()) { lastFocus = document.activeElement; lastFocusKey = focusKey(lastFocus); }
  drawerSeq++;
  const d = $("#drawer"), scrim = $("#scrim");
  $(".app").inert = true; // the page behind can't be reached, by keyboard or by a screen reader
  clearTimeout(drawerTimer);
  d.innerHTML = `<div class="drawer-head"><h2 id="drawer-title">${esc(title)}</h2><button class="close" data-close aria-label="Close"><svg viewBox="0 0 24 24">${I.close}</svg></button></div>
    <div class="drawer-body">${body}</div>${foot ? `<div class="drawer-foot">${foot}</div>` : ""}`;
  if (d.hidden) {
    d.hidden = scrim.hidden = false;
    d.dataset.state = scrim.dataset.state = "";
    d.getBoundingClientRect(); // start from the closed position
  }
  d.dataset.state = scrim.dataset.state = "open";
  $(".close", d).focus({ preventScroll: true });
}
function closeDrawer() {
  const d = $("#drawer"), scrim = $("#scrim");
  if (!drawerOpen()) return;
  drawerSeq++;
  d.dataset.state = scrim.dataset.state = "closing";
  $(".app").inert = false;
  // focus comes back at once; the exit is only visual
  const copy = lastFocusKey && $(lastFocusKey);
  const back = lastFocus?.isConnected ? lastFocus : copy?.offsetParent ? copy : $("#page-title");
  back.focus({ preventScroll: true });
  lastFocus = lastFocusKey = null;
  drawerTimer = setTimeout(() => {
    d.hidden = scrim.hidden = true;
    d.dataset.state = scrim.dataset.state = "";
  }, REDUCED ? 170 : 220);
}

async function openOrder(orderId) {
  openDrawer("Payment details", `<div class="drawer-loading"><span class="shimmer">Loading the payment record…</span></div>`);
  const mine = drawerSeq; // closed or replaced while loading: don't bring it back
  let ev;
  try { ev = await api(`/api/evidence/${encodeURIComponent(orderId)}`); }
  catch (err) {
    if (drawerSeq !== mine) return;
    openDrawer("Payment details", `<div class="empty-state">${icon("alert")}<h3>Couldn't load this payment</h3><p>${esc(err.message)}</p></div>`,
      `<button class="btn btn-ghost" data-close>Close</button><button class="btn btn-primary" data-open-order="${esc(orderId)}">Try again</button>`);
    return;
  }
  if (drawerSeq !== mine) return;
  const cart = ev.cart_mandate.payload, item = cart.items[0], intent = ev.intent_mandate.payload, req = ev.agent_request.payload;
  const order = (state.data.orders || []).find((o) => o.paypal_order_id === orderId);
  const [label, cls] = ORDER_STATUS[ev.status] || [titleCase(ev.status), "st-muted"];
  const events = [...ev.audit_events].sort((a, b) => a.seq - b.seq).filter((e, i, arr) => arr.findIndex((x) => x.seq === e.seq) === i);
  const sig = (title, text, did, ok = true) => `<li class="sig ${ok ? "" : "is-bad"}">
      <span class="sig-icon" role="img" aria-label="${ok ? "Valid" : "Does not match"}"><svg viewBox="0 0 24 24" aria-hidden="true">${ok ? I.check : I.close}</svg></span>
      <div class="sig-text"><b>${title}</b><p>${text}</p>${did ? `<span class="mono">${esc(did)}</span>` : ""}</div></li>`;
  const body = `
    <div class="receipt-top">${art(item.product_id)}
      <div class="receipt-id"><p class="receipt-name">${esc(item.name)}${item.quantity > 1 ? ` × ${item.quantity}` : ""}</p>
      <span class="receipt-checks">${checkMarks(checkStates(order || { status: ev.status }))}<span class="status ${cls}">${label}</span></span></div>
      <p class="receipt-amount">${money(ev.amount, ev.currency)}</p></div>
    <dl class="kv leaders">
      <div><dt>Merchant</dt><dd>${esc(merchantOf(item.product_id) || item.merchant_id)}</dd></div>
      <div><dt>PayPal order</dt><dd class="mono">${esc(ev.paypal_order_id)}</dd></div>
      ${ev.capture_id ? `<div><dt>Capture</dt><dd class="mono">${esc(ev.capture_id)}</dd></div>` : ""}
      <div><dt>Requested</dt><dd>${dateOf(req.issued_at)}, ${timeOf(req.issued_at)}</dd></div>
      <div><dt>Mandate</dt><dd class="mono">${esc(intent.id)}</dd></div>
    </dl>
    <div><p class="block-title">Signed records</p><ol class="sig-list">
      ${sig("You signed the mandate", `${money(intent.constraints.total_max)} total, up to ${money(intent.constraints.per_txn_max)} per purchase`, ev.intent_mandate.signed_by)}
      ${sig("Merchant signed the cart", `${item.quantity} × ${esc(item.name)} at ${money(item.unit_price)}`, ev.cart_mandate.signed_by)}
      ${sig("Agent signed the request", `Single-use request sent at ${timeOf(req.issued_at)}`, ev.agent_request.signed_by)}
      ${sig("Payment id links all three", ev.hash_links.payment_mandate_id_matches ? "The PayPal request id is the hash of your mandate and the merchant's cart" : "The payment id does not match the signed records", "", ev.hash_links.payment_mandate_id_matches)}
    </ol></div>
    <div><p class="block-title">Timeline</p><ol class="tl">${events.map((e) => `<li>${esc(EVENT_NAMES[e.type] || e.type)}<span>${timeOf(e.ts)}</span></li>`).join("")}</ol></div>
    <p class="callout">${ev.audit_chain.valid ? "<b>Audit log verified.</b> This bundle can be checked offline with the public keys above." : "<b>Audit log check failed.</b>"}
      <br><a class="link" href="/api/evidence/${encodeURIComponent(orderId)}" download="evidence-${esc(orderId)}.json">Download evidence file</a></p>`;
  const foot = (order?.status === "awaiting_approval" && order.approve_url
      ? `<button class="btn btn-ghost" data-decline="${esc(orderId)}">Decline</button><a class="btn btn-paypal" href="${esc(order.approve_url)}" data-approve="${esc(orderId)}">Review and approve</a>`
      : `<button class="btn btn-ghost" data-print>${icon("print")}Print or save as PDF</button><button class="btn btn-ghost" data-close>Close</button>`);
  openDrawer("Payment details", printHead("Payment receipt") + body, foot);
}

// Only on paper: who issued the record and when it was printed.
const printHead = (kind) => `<div class="print-head"><b>Mandate</b><span>${kind}</span><span>Printed ${dateOf(new Date())}, ${timeOf(new Date())}</span></div>`;

// The last look before money moves: what it is, why you're asked, what the gateway checked and
// what's left afterwards. PayPal only opens from here.
function openApproval(orderId) {
  const o = (state.data?.orders || []).find((x) => x.paypal_order_id === orderId);
  if (!o || o.status !== "awaiting_approval" || !o.approve_url) return false;
  const m = mandates().find((x) => x.id === o.mandate_id), c = m?.constraints, b = m?.budget;
  const store = merchantOf(o.product_id) || titleCase(o.category);
  const why = o.step_up
    ? `It's above the ${money(c?.step_up_above)} you asked to approve yourself.`
    : "Your mandate allows it. Nothing is charged until you approve.";
  openDrawer("Approve this purchase?", `
    <div class="receipt-top">${art(o.product_id)}
      <div class="receipt-id"><p class="receipt-name">${esc(o.product)}${o.quantity > 1 ? ` × ${o.quantity}` : ""}</p>
        <p class="approve-store">${esc(store)}</p></div>
      <p class="receipt-amount">${money(o.amount, o.currency)}</p></div>
    <p class="approve-why">${icon("clock")}<span>${esc(why)}</span></p>
    <div><p class="block-title">Gateway checks</p>${checksHTML(o, "is-boxed")}</div>
    <dl class="kv leaders">
      ${m ? `<div><dt>Mandate</dt><dd>${esc(m.description)}</dd></div>` : ""}
      ${b ? `<div><dt>Left after this</dt><dd><b>${money(b.remaining)}</b> of ${money(b.total_max)}</dd></div>` : ""}
      <div><dt>Asked</dt><dd>${dateOf(o.created_at)}, ${timeOf(o.created_at)}</dd></div>
    </dl>
    <p class="callout">This amount is already held from your budget. PayPal opens next to take the payment; if you decline, the hold is released.</p>`,
    `<button class="btn btn-ghost" data-decline="${esc(orderId)}">Decline</button><a class="btn btn-paypal" href="${esc(o.approve_url)}">Continue to PayPal</a>`);
  return true;
}

function openDenial(seq) {
  const d = (state.data.denials || []).find((x) => String(x.seq) === String(seq));
  if (!d) return;
  openDrawer("Blocked attempt", `${printHead("Blocked attempt")}
    <div class="receipt-top">${art(d.product_id)}
      <div class="receipt-id"><p class="receipt-name">${esc(d.product)}${d.quantity > 1 ? ` × ${d.quantity}` : ""}</p>
      <span class="receipt-checks">${checkMarks(checkStates({ kind: "denial", rules: d.rules }))}<span class="status st-stop">Blocked</span></span></div>
      <p class="receipt-amount is-blocked">${d.amount ? money(d.amount) : "—"}</p></div>
    <p class="callout"><b>No money moved.</b> This attempt was stopped by your mandate before PayPal was called.</p>
    <div><p class="block-title">Why it was blocked</p><ul class="reasons">${d.reasons.map((r) => `<li>${esc(r)}</li>`).join("")}</ul></div>
    <div><p class="block-title">Gateway checks</p>${checksHTML({ status: "denied", rules: d.rules }, "is-boxed")}</div>
    <dl class="kv leaders"><div><dt>When</dt><dd>${dateOf(d.ts)}, ${timeOf(d.ts)}</dd></div>
      <div><dt>Rules</dt><dd class="mono-lines">${d.rules.map(esc).join("<br>")}</dd></div>
      <div><dt>Mandate</dt><dd class="mono">${esc(d.mandate_id)}</dd></div></dl>`,
    `<button class="btn btn-ghost" data-print>${icon("print")}Print or save as PDF</button><button class="btn btn-ghost" data-close>Close</button>`);
}

// The mandate form. Given a mandate, it changes that mandate's limits: the same form, prefilled,
// signing a new version that replaces it. What was spent carries over.
function openNewMandate(m = null) {
  const blocked = ["gift_cards", "crypto", "money_transfer", "prepaid_cards"];
  const cats = state.config.categories.filter((c) => !blocked.includes(c));
  const c = m?.constraints, b = m?.budget;
  const v = (x, d) => esc(x ?? d);
  const left = m ? daysUntil(m.valid_until) : 30, daysLeft = left >= 1 ? Math.min(365, left) : 30;
  const allowed = c ? c.allowed_categories : ["groceries", "household"];
  const period = c?.budget_period || "once";
  const waitingOrders = m ? pendingOrders().filter((o) => o.mandate_id === m.id) : [];
  const waiting = waitingOrders.length;
  // what still counts after signing: the waiting purchases are cancelled, everything else stays
  const carried = m ? Math.max(0, Number(b.committed) - waitingOrders.reduce((t, o) => t + Number(o.amount || 0), 0)) : 0;
  const amendNote = m ? `<p class="callout"><b>This signs version ${(m.version || 1) + 1}.</b> ${money(carried)} already spent${PERIOD_WORD[b.period] || ""} still counts against the new budget.${waiting ? ` ${waiting === 1 ? "1 purchase" : `${waiting} purchases`} waiting for approval will be cancelled, since ${waiting === 1 ? "it was" : "they were"} checked against the old limits.` : ""}</p>`
    : `<p class="callout">Your key signs these limits. The agent can only spend within them, and you can revoke the mandate at any time.</p>`;
  openDrawer(m ? (isExpired(m) ? "Renew mandate" : "Change limits") : "New mandate", `<form class="form" id="mandate-form" ${m ? `data-amend="${esc(m.id)}"` : ""}>
      <label class="field">What may the agent buy?<input name="description" required minlength="3" maxlength="300" value="${v(m?.description, "Keep my kitchen stocked with groceries and household basics")}"></label>
      <div class="grid-2">
        <label class="field">Budget<span class="money-field"><input name="total_max" type="number" min="1" step="0.01" value="${v(c?.total_max, "120")}" required></span></label>
        <label class="field">Budget refills<select name="budget_period">${Object.entries(PERIOD_LABEL).map(([k, l]) => `<option value="${k}" ${k === period ? "selected" : ""}>${l === "One budget" ? "Never: one budget" : l}</option>`).join("")}</select></label>
        <label class="field">Per purchase<span class="money-field"><input name="per_txn_max" type="number" min="1" step="0.01" value="${v(c?.per_txn_max, "60")}" required></span></label>
        <label class="field">Ask me above<span class="money-field"><input name="step_up_above" type="number" min="0" step="0.01" value="${v(c?.step_up_above, "40")}" required></span><small>You approve these on PayPal</small></label>
        <label class="field">Max per item<input name="max_quantity_per_item" type="number" min="1" max="100" value="${v(c?.max_quantity_per_item, "5")}" required></label>
        <label class="field">Valid for (days)<input name="valid_days" type="number" min="1" max="365" value="${daysLeft}" required>${m ? "<small>From today</small>" : ""}</label>
      </div>
      <fieldset class="field fieldset"><legend>Allowed categories</legend>
        <div class="toggles">${cats.map((x) => `<label class="toggle-chip"><input type="checkbox" name="cat" value="${x}" ${allowed.includes(x) ? "checked" : ""}><span>${esc(titleCase(x))}</span></label>`).join("")}</div></fieldset>
      <div class="never">Never allowed: ${blocked.map((x) => `<span class="chip chip-stop">${esc(titleCase(x))}</span>`).join("")}</div>
      ${amendNote}
    </form>`,
    `<button class="btn btn-ghost" data-close>Cancel</button><button class="btn btn-primary" type="submit" form="mandate-form">${m ? `Sign version ${(m.version || 1) + 1}` : "Sign mandate"}</button>`);
}

// A problem with the form shows under the field it's about (or at the end of the form), is read
// out once, and takes focus there. Called with nothing, it clears the last one.
function formError(form, name, msg) {
  $$("[aria-invalid]", form).forEach((x) => x.removeAttribute("aria-invalid"));
  $(".form-error", form)?.remove();
  if (!msg) return;
  const p = document.createElement("p");
  p.className = "form-error"; p.id = "form-error"; p.setAttribute("role", "alert"); p.textContent = msg;
  const input = name && form.elements[name];
  if (input) {
    input.setAttribute("aria-invalid", "true");
    input.setAttribute("aria-describedby", "form-error");
    input.closest(".field").append(p);
    input.focus();
  } else form.append(p);
}

async function submitMandate(form) {
  if (form.dataset.busy) return; // a second Enter or click while signing does nothing
  const f = new FormData(form);
  const n = (k) => Number(f.get(k));
  if (n("per_txn_max") > n("total_max")) return formError(form, "per_txn_max", "Per purchase can't be more than the whole budget.");
  if (n("step_up_above") > n("per_txn_max")) return formError(form, "step_up_above", "Ask me above can't be more than the per-purchase limit.");
  formError(form);
  const btn = $('#drawer [type=submit][form="mandate-form"]'), label = btn?.textContent;
  form.dataset.busy = "1";
  if (btn) { btn.disabled = true; btn.setAttribute("aria-busy", "true"); btn.textContent = "Signing…"; }
  try {
    const amend = form.dataset.amend;
    const res = await api(amend ? `/api/mandates/${encodeURIComponent(amend)}/amend` : "/api/mandates", {
      method: "POST",
      body: {
        budget_period: f.get("budget_period") || "once",
        description: f.get("description"),
        total_max: f.get("total_max"),
        per_txn_max: f.get("per_txn_max"),
        step_up_above: f.get("step_up_above"),
        max_quantity_per_item: Number(f.get("max_quantity_per_item")),
        valid_days: Number(f.get("valid_days")),
        allowed_categories: f.getAll("cat"),
      },
    });
    state.mandateId = res.mandate_id;
    state.chatStarted = false;
    closeDrawer();
    toast(amend ? `New limits signed.${res.cancelled_orders?.length ? ` ${res.cancelled_orders.length} waiting ${res.cancelled_orders.length === 1 ? "purchase was" : "purchases were"} cancelled.` : ""}` : "Mandate signed. Your agent can shop within it.");
    await refresh();
    if (!amend && state.view !== "agent") location.hash = "#/home";
  } catch (err) {
    formError(form, null, err.message);
  } finally {
    delete form.dataset.busy;
    if (btn) { btn.disabled = false; btn.removeAttribute("aria-busy"); btn.textContent = label; }
  }
}

function confirmRevoke(id) {
  openDrawer("Revoke this mandate?", `<p>Your agent won't be able to spend under it again, and any purchase still waiting for approval can no longer be paid.</p>
    <p class="callout">Payments already made are not affected.</p>`,
    `<button class="btn btn-ghost" data-close>Keep it</button><button class="btn btn-danger" data-revoke-confirm="${esc(id)}">Revoke mandate</button>`);
}

// ------------------------------------------------------------------ chrome: nav, badges, environment
// The links are drawn once and then only updated, so a focused link keeps its focus.
function renderNav() {
  const count = pendingOrders().length;
  if (!$("#nav").children.length) {
    const links = (list) => list.map((n) => `<a href="#/${n.id}" data-nav="${n.id}">${icon(n.icon)}<span>${n.label}</span>${n.badge ? `<span class="nav-badge" hidden></span>` : ""}</a>`).join("");
    $("#nav").innerHTML = links(NAV);
    $("#tabbar").innerHTML = links(NAV.filter((n) => n.tab));
  }
  for (const a of $$("#nav a, #tabbar a")) {
    const on = a.dataset.nav === state.view;
    a.classList.toggle("is-active", on);
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
    const b = $(".nav-badge", a);
    if (b) { b.hidden = !count; b.textContent = count || ""; }
  }
  if (VIEWS[state.view]) document.title = `${count ? `(${count}) ` : ""}${VIEWS[state.view][0]} · Mandate`;
  const bell = $("#bell-count");
  bell.hidden = !count;
  bell.textContent = count;
  $("#bell").setAttribute("aria-label", count ? `${count} approvals waiting` : "Approvals");
  slidePill($("#nav-pill"), $("#nav a.is-active"));
}

// Moves a .slide-pill under the selected item. The first placement (and every one under
// reduced motion) is instant; after that the CSS transition makes it slide.
function slidePill(pill, target) {
  if (pill) pill.style.opacity = target ? "" : "0"; // no item is current (e.g. Profile): no underline
  if (!pill || !target || !target.offsetParent) return; // hidden (mobile sidebar, inactive view)
  const instant = REDUCED || !pill.dataset.placed;
  if (instant) pill.style.transition = "none";
  pill.style.transform = `translate(${target.offsetLeft}px, ${target.offsetTop}px)`;
  pill.style.width = `${target.offsetWidth}px`;
  pill.style.height = `${target.offsetHeight}px`;
  if (instant) { pill.getBoundingClientRect(); pill.style.transition = ""; }
  pill.dataset.placed = "1";
  pill.parentElement.dataset.ready = "";
}
const placeSegThumb = () => slidePill($("#seg-thumb"), $(".seg.is-active"));
const placePills = () => { slidePill($("#nav-pill"), $("#nav a.is-active")); placeSegThumb(); };

function renderEnv() {
  const c = state.config;
  const sandbox = c.paypal_mode === "sandbox";
  const pill = $("#mode-pill");
  pill.hidden = false;
  pill.className = `pill ${sandbox ? "is-live" : ""}`;
  pill.innerHTML = `<i></i>${sandbox ? "PayPal sandbox" : "Offline demo"}`;
  pill.title = sandbox ? "Payments go through the PayPal sandbox" : "PayPal is simulated locally; no money moves";
  $("#env-card").innerHTML = `<p><b>${sandbox ? "PayPal sandbox" : "Offline demo"}.</b> ${sandbox ? "Real sandbox checkout." : "Checkout is simulated; no money moves."}
    Agent: ${c.agent_ready ? "live model" : "demo runs"}. Saved wallet: ${c.vault_enabled ? "on" : "off"}.</p>
    <p>Every purchase is checked against your signed mandate before PayPal is called.</p>`;
}

// ------------------------------------------------------------------ routing and refresh
function renderView() {
  if (!state.data) return;
  keepFocus(() => ({ home: renderHome, approvals: renderApprovals, activity: renderActivity, mandates: renderMandates, security: renderSecurity, profile: renderProfile, agent: renderAgentChrome })[state.view]?.());
}

// A redraw replaces the focused control with a copy of itself. These find the copy again, so
// someone on a keyboard keeps their place; if it's gone, focus goes to the page's heading.
function focusKey(el) {
  if (!el || el === document.body || !el.getAttribute) return null;
  if (el.id) return `#${CSS.escape(el.id)}`;
  for (const a of ["data-filter", "data-preset", "data-demo", "data-use", "data-decline", "data-open-order", "data-open-denial", "data-amend", "data-revoke", "data-seg", "data-nav"]) {
    const v = el.getAttribute(a);
    if (v !== null) return `[${a}="${CSS.escape(v)}"]`;
  }
  const name = el.getAttribute("name");
  const value = el.getAttribute("value"); // radios in a group differ by value; a lone switch has none
  if (name) return ["radio", "checkbox"].includes(el.type) && value !== null ? `[name="${CSS.escape(name)}"][value="${CSS.escape(value)}"]` : `[name="${CSS.escape(name)}"]`;
  return null;
}
function refocus(was, key) {
  if (!was || was === document.body || was.isConnected) return;
  const next = key && $(key);
  (next && next.offsetParent !== null ? next : $("#page-title")).focus({ preventScroll: true });
}
function keepFocus(fn) {
  const was = document.activeElement, key = focusKey(was);
  const out = fn();
  refocus(was, key);
  return out;
}

function route() {
  let v = (location.hash.replace(/^#\/?/, "") || "home").split("?")[0];
  if (!VIEWS[v]) v = "home";
  const changed = v !== state.view;
  state.view = v;
  $$(".view").forEach((s) => (s.hidden = s.dataset.view !== v));
  const [title, sub] = VIEWS[v];
  $("#page-title").textContent = title;
  $("#page-sub").textContent = sub;
  document.title = `${title} · Mandate`;
  renderNav();
  renderAvatar();
  renderView();
  if (v === "agent") placeSegThumb();
  if (changed && v !== "agent") window.scrollTo(0, 0);
  // after a page change the heading takes focus, so a screen reader announces the new page
  // and the next Tab starts inside it; the first load leaves focus where the browser put it
  if (changed && state.routed && !drawerOpen()) $("#page-title").focus({ preventScroll: true });
  state.routed = true;
  if (v === "security" && changed) state.attackEnter = true;
  if (v === "security" && !state.attacks) {
    api("/api/attacks").then((r) => { state.attacks = r.attacks; renderAttackList(); })
      .catch((err) => toast(`Couldn't load the attacks: ${err.message}`, false));
  }
}

// Fetches the state and redraws. Once something has loaded, a failed fetch keeps what's on
// screen and says so once; the first load still fails loudly (init shows the error).
async function refresh() {
  let data;
  try { data = await api("/api/state"); } catch (err) {
    if (!state.data) throw err;
    if (!state.offline) { state.offline = true; toast("Can't reach the gateway. Showing what was last loaded.", false); }
    return false;
  }
  if (state.offline) { state.offline = false; toast("Connected again."); }
  applyState(data);
  return true;
}

function applyState(data) {
  state.data = data;
  state.dataSig = JSON.stringify(data);
  const ms = mandates();
  if (!state.mandateId || !ms.some((m) => m.id === state.mandateId)) {
    state.mandateId = (ms.find(canSpend) || ms.find((m) => m.budget.status === "active"))?.id || ms[0]?.id || null;
  }
  renderNav();
  if (state.view === "agent") keepFocus(renderAgentChrome);
  else if (!(state.view === "security" && state.attackRun && !state.attackRun.done)) renderView();
}

// Things happen without a click here: the agent buys from another client, PayPal confirms, an
// approval expires. While the tab is visible the state is fetched every 20 seconds, and on
// return to the tab. Nothing is redrawn if nothing changed, or while someone is typing or the
// agent or the attack test is running.
const POLL_MS = 20000;
async function poll() {
  if (!state.data || document.hidden || state.busy || state.polling) return;
  if (state.attackRun && !state.attackRun.done) return;
  const a = document.activeElement;
  if (a?.matches?.("input:not([type=checkbox]):not([type=radio]), textarea, select") && a.closest("#content, #drawer")) return;
  state.polling = true;
  try {
    let data;
    try { data = await api("/api/state"); } catch {
      if (!state.offline) { state.offline = true; toast("Can't reach the gateway. Showing what was last loaded.", false); }
      return;
    }
    if (state.offline) { state.offline = false; toast("Connected again."); }
    if (JSON.stringify(data) === state.dataSig) return;
    const before = new Set(pendingOrders().map((o) => o.paypal_order_id));
    applyState(data);
    const fresh = pendingOrders().filter((o) => !before.has(o.paypal_order_id));
    if (fresh.length) toast(fresh.length === 1 ? `${fresh[0].product} is waiting for your approval.` : `${fresh.length} purchases are waiting for your approval.`);
  } finally {
    state.polling = false;
  }
}

function handleReturn() {
  const p = new URLSearchParams(location.search);
  const status = p.get("paypal");
  if (!status) return;
  const msg = {
    captured: ["Payment approved and captured on PayPal.", true],
    processing: ["Payment approved. PayPal is completing it now.", true],
    cancelled: ["You declined on PayPal. Nothing was charged.", true],
    denied: ["That order can no longer be paid.", false],
    error: ["PayPal returned an error. See the payment details.", false],
    unknown: ["That PayPal order wasn't found.", false],
  }[status] || [`PayPal: ${status}`, false];
  toast(...msg);
  history.replaceState(null, "", "/" + (location.hash || "#/home"));
}

// ------------------------------------------------------------------ events
function bind() {
  window.addEventListener("hashchange", route);
  window.addEventListener("resize", placePills, { passive: true });
  document.fonts?.ready.then(placePills); // item widths change once the web font arrives
  window.addEventListener("scroll", () => $(".topbar").classList.toggle("is-scrolled", window.scrollY > 4), { passive: true });
  document.addEventListener("keydown", (e) => {
    const drawer = $("#drawer");
    if (!drawerOpen()) return;
    if (e.key === "Escape") return closeDrawer();
    if (e.key !== "Tab") return;
    // Keep keyboard focus inside the open drawer.
    const items = $$("a[href], button:not([disabled]), input:not([disabled]), select, textarea, [tabindex]:not([tabindex='-1'])", drawer)
      .filter((x) => x.offsetParent !== null);
    if (!items.length) return;
    const first = items[0], last = items[items.length - 1];
    if (!drawer.contains(document.activeElement)) { e.preventDefault(); first.focus(); }
    else if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  });
  $("#scrim").addEventListener("click", closeDrawer);
  const stack = $("#toasts");
  stack.addEventListener("pointerenter", () => { toastHold.hover = true; syncToastHold(); });
  stack.addEventListener("pointerleave", () => { toastHold.hover = false; syncToastHold(); });
  document.addEventListener("visibilitychange", syncToastHold);

  // Spotlight surfaces (.spotlight) light up under the mouse; the CSS only shows it on hover devices.
  let spot = 0;
  document.addEventListener("pointermove", (e) => {
    if (e.pointerType !== "mouse" || REDUCED || spot) return;
    spot = requestAnimationFrame(() => {
      spot = 0;
      const card = e.target.closest?.(".spotlight");
      if (!card) return;
      const r = card.getBoundingClientRect();
      card.style.setProperty("--mx", `${e.clientX - r.left}px`);
      card.style.setProperty("--my", `${e.clientY - r.top}px`);
    });
  }, { passive: true });

  // Profile: a new finish flips the card over to its new face; details save as you go.
  document.addEventListener("change", (e) => {
    const t = e.target;
    if (t.name === "card-finish") {
      CardFinish.set(t.value);
      const m = currentMandate(), card = $("#v-profile .card-stage .mcard");
      if (!m || !card) return;
      card.outerHTML = cardHTML(m, { actions: false });
      $("#v-profile .card-stage .mcard").classList.add("finish-in");
      return;
    }
    if (t.name === "photo" && t.files?.[0]) {
      photoFrom(t.files[0]).then((photo) => { saveProfile({ photo }); keepFocus(renderProfile); $("#profile-saved").textContent = "Photo saved"; })
        .catch((err) => toast(err.message, false));
      return;
    }
    if (t.name === "paper") {
      try { localStorage.setItem(PAPER_KEY, t.value); } catch { /* private mode: applies for this visit only */ }
      applyPaper(t.value);
      const saved = $("#profile-saved"); if (saved) saved.textContent = "Saved";
      return;
    }
    if (t.name === "theme") {
      try { localStorage.setItem(THEME_KEY, t.value); } catch { /* private mode: applies for this visit only */ }
      applyTheme(t.value);
      const saved = $("#profile-saved"); if (saved) saved.textContent = "Saved";
      return;
    }
    if (t.form?.id === "profile-form") {
      const syncColor = (hex) => { $("input[name=hex]").value = hex.toUpperCase(); $("input[name=custom-color]").value = hex.toLowerCase(); $(".swatch-any span").style.setProperty("--c", hex); };
      if (t.name === "color") { saveProfile({ color: t.value }); syncColor(colorOf(t.value)); $(".swatch-any").classList.remove("is-on"); }
      if (t.name === "custom-color" || t.name === "hex") {
        let v = t.value.trim(); if (!v.startsWith("#")) v = `#${v}`;
        if (!HEX.test(v)) { toast("Use a colour code like #2B2170.", false); t.value = colorOf(profile().color).toUpperCase(); return; }
        saveProfile({ color: v.toLowerCase() }); syncColor(v);
        $$("#profile-form input[name=color]").forEach((r) => (r.checked = false)); $(".swatch-any").classList.add("is-on");
      }
      if (t.name === "motion") { saveProfile({ motion: t.checked }); keepFocus(renderProfile); }
      if (t.name === "name") saveProfile({ name: t.value.trim().slice(0, 40) });
      if (t.name !== "motion") { paintAvatar($(".profile-id .avatar-lg")); $(".profile-name").textContent = profile().name; }
      const saved = $("#profile-saved"); if (saved) saved.textContent = "Saved";
    }
  });
let actTimer = 0;
document.addEventListener("input", (e) => {
  if (e.target.id !== "act-q") return;
  clearTimeout(actTimer);
  actTimer = setTimeout(() => { state.activityQuery = e.target.value; renderActivity(); }, 120);
});
document.addEventListener("change", (e) => { if (e.target.id === "act-range") { state.activityRange = e.target.value; renderActivity(); } });
// the native colour picker previews live while it's open
document.addEventListener("input", (e) => {
  if (e.target.name !== "custom-color") return;
  $(".swatch-any span")?.style.setProperty("--c", e.target.value);
  const big = $(".profile-id .avatar-lg");
  if (big && !profile().photo) { big.style.background = e.target.value; big.style.color = inkOn(e.target.value); }
});
  document.addEventListener("submit", (e) => { if (e.target.id === "profile-form") { e.preventDefault(); e.target.querySelector("input[name=name]")?.blur(); } }, true);

  document.addEventListener("click", async (e) => {
    const t = e.target.closest("button, a, [data-open-order], [data-open-denial]");
    if (!t) return;
    const d = t.dataset;
    if (d.approve !== undefined) {
      e.preventDefault();
      if (openApproval(d.approve)) return;
      await refresh(); // a purchase the agent just made may not be in state yet
      if (!openApproval(d.approve)) location.href = t.href;
      return;
    }
    if ("close" in d) return closeDrawer();
    if ("print" in d) return window.print();
    if ("newMandate" in d) return openNewMandate();
    if (d.amend && !t.form) return openNewMandate(mandates().find((x) => x.id === d.amend));
    if ("removePhoto" in d) { saveProfile({ photo: null }); keepFocus(renderProfile); return; }
    if (d.openOrder) return openOrder(d.openOrder);
    if (d.openDenial) return openDenial(d.openDenial);
    if (d.filter) { state.activityFilter = d.filter; return keepFocus(renderActivity); }
    if (d.use) { state.mandateId = d.use; state.chatStarted = false; toast("Your agent now shops under this mandate."); return refresh(); }
    if (d.revoke) return confirmRevoke(d.revoke);
    // Revoke and Decline: the button says it's working and ignores repeat clicks; a failure is
    // said out loud and leaves the drawer open, and either way the list shows the real status.
    if (d.revokeConfirm || d.decline) {
      if (t.disabled) return;
      const label = t.textContent;
      t.disabled = true; t.setAttribute("aria-busy", "true");
      t.textContent = d.decline ? "Declining…" : "Revoking…";
      try {
        if (d.revokeConfirm) {
          await api(`/api/mandates/${encodeURIComponent(d.revokeConfirm)}/revoke`, { method: "POST" });
          closeDrawer(); toast("Mandate revoked.");
        } else {
          await api(`/api/orders/${encodeURIComponent(d.decline)}/cancel`, { method: "POST" });
          closeDrawer(); toast("Declined. The amount is back in your budget.");
        }
      } catch (err) {
        toast(d.decline ? `Couldn't decline: ${err.message}` : `Couldn't revoke: ${err.message}`, false);
        t.disabled = false; t.removeAttribute("aria-busy"); t.textContent = label;
      }
      return refresh();
    }
    if (d.copy) {
      try { await navigator.clipboard.writeText(d.copy); toast("Copied."); } catch { toast("Couldn't copy here.", false); }
      return;
    }
    if (d.demo) return runDemo(d.demo);
    if (d.preset) { const x = DEMOS[Number(d.preset)]; return sendLive(x.task); }
    if (d.step) {
      const input = $("input", t.closest(".qty"));
      input.value = Math.max(1, Number(input.value || 1) + Number(d.step));
      return;
    }
    if ("buy" in d) return storeBuy(t.closest(".scard"));
    if (d.seg) {
      $$(".seg").forEach((s) => { s.classList.toggle("is-active", s === t); s.setAttribute("aria-pressed", s === t); });
      placeSegThumb();
      const store = d.seg === "store";
      $("#chat-body").hidden = store; $("#composer").hidden = store; $("#store").hidden = !store;
      if (store && !$("#store-grid").children.length) loadStore();
      return;
    }
    if (t.id === "act-export") return exportActivity();
    if (t.id === "btn-attacks") return runAttacks();
    if (t.id === "btn-verify") return verifyChain(t);
  });

  document.addEventListener("submit", (e) => {
    if (e.target.id === "mandate-form") { e.preventDefault(); submitMandate(e.target); }
    if (e.target.id === "home-ask") {
      e.preventDefault();
      const q = new FormData(e.target).get("q").trim();
      if (!q) return;
      location.hash = "#/agent";
      setTimeout(() => { sendLive(q); $("#task").focus({ preventScroll: true }); }, 50);
    }
  });

  const ta = $("#task");
  const grow = () => {
    ta.style.height = "auto";
    ta.style.height = `${Math.min(ta.scrollHeight, 140)}px`;
    $("#prompt-box").classList.toggle("has-text", ta.value.trim() !== "");
  };
  ta.addEventListener("input", grow);
  ta.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("#composer").requestSubmit(); } });
  $("#composer").addEventListener("submit", (e) => {
    e.preventDefault();
    const text = ta.value.trim();
    if (!text || state.busy) return;
    ta.value = ""; grow();
    sendLive(text);
  });

  let timer;
  $("#store-search").addEventListener("input", (e) => { clearTimeout(timer); timer = setTimeout(() => loadStore(e.target.value), 200); });
}

async function init() {
  bind();
  const [config, catalog] = await Promise.all([api("/api/config"), api("/api/products")]);
  state.config = config;
  catalog.products.forEach((p) => state.products.set(p.product_id, p));
  renderEnv();
  await refresh();
  route();
  handleReturn();
  setInterval(poll, POLL_MS);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
  window.addEventListener("focus", poll);
}

init().catch((err) => {
  $("#v-home").innerHTML = `<section class="card"><div class="empty-state">${icon("alert")}<h3>Couldn't reach the gateway</h3><p>${esc(err.message)}. Reload the page to try again.</p></div></section>`;
  toast(`Could not load: ${err.message}`, false);
});
