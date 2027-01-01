// Routing, refreshing, events and start-up.

import { $, $$, REDUCED, state } from "./core.js";
import { VIEWS, icon } from "./icons.js";
import { esc, railLabel } from "./format.js";
import { api, syncToastHold, toast, toastHold } from "./api.js";
import { canSpend, currentMandate, mandates, pendingOrders } from "./data.js";
import { cardHTML } from "./card.js";
import { HEX, PAPER_KEY, THEME_KEY, applyPaper, applyTheme, colorOf, inkOn, paintAvatar, photoFrom, profile, renderAvatar, renderProfile, saveProfile } from "./profile.js";
import { exportActivity, renderActivity, renderApprovals, renderAttackList, renderHome, renderMandates, renderSecurity, runAttacks } from "./views.js";
import { DEMOS, loadStore, renderAgentChrome, runDemo, sendLive, storeBuy, verifyChain } from "./agent.js";
import { closeDrawer, confirmDecline, confirmReset, confirmRevoke, drawerOpen, openApproval, openDenial, openNewMandate, openOrder, submitMandate } from "./drawer.js";
import { placePills, placeSegThumb, renderEnv, renderNav } from "./chrome.js";

// ------------------------------------------------------------------ routing and refresh
export function renderView() {
  if (!state.data) return;
  keepFocus(() => ({ home: renderHome, approvals: renderApprovals, activity: renderActivity, mandates: renderMandates, security: renderSecurity, profile: renderProfile, agent: renderAgentChrome })[state.view]?.());
}

// A redraw replaces the focused control with a copy of itself. These find the copy again, so
// someone on a keyboard keeps their place; if it's gone, focus goes to the page's heading.
export function focusKey(el) {
  if (!el || el === document.body || !el.getAttribute) return null;
  if (el.id) return `#${CSS.escape(el.id)}`;
  for (const a of ["data-filter", "data-preset", "data-demo", "data-use", "data-decline", "data-decline-ask", "data-open-order", "data-open-denial", "data-amend", "data-revoke", "data-resume", "data-seg", "data-nav"]) {
    const v = el.getAttribute(a);
    if (v !== null) return `[${a}="${CSS.escape(v)}"]`;
  }
  const name = el.getAttribute("name");
  const value = el.getAttribute("value"); // radios in a group differ by value; a lone switch has none
  if (name) return ["radio", "checkbox"].includes(el.type) && value !== null ? `[name="${CSS.escape(name)}"][value="${CSS.escape(value)}"]` : `[name="${CSS.escape(name)}"]`;
  return null;
}
export function refocus(was, key) {
  if (!was || was === document.body || was.isConnected) return;
  const next = key && $(key);
  (next && next.offsetParent !== null ? next : $("#page-title")).focus({ preventScroll: true });
}
export function keepFocus(fn) {
  const was = document.activeElement, key = focusKey(was);
  const out = fn();
  refocus(was, key);
  return out;
}

export function route() {
  const [path, query = ""] = (location.hash.replace(/^#\/?/, "") || "home").split("?");
  let v = path;
  const params = new URLSearchParams(query);
  if (v === "activity" && params.has("mandate")) state.activityMandate = params.get("mandate") || null;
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
export async function refresh() {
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

export function applyState(data) {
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

// Things happen without a click here: the agent buys from another client, the provider confirms, an
// approval expires. While the tab is visible the state is fetched every 20 seconds, and on
// return to the tab. Nothing is redrawn if nothing changed, or while someone is typing or the
// agent or the attack test is running.
export const POLL_MS = 20000;
export async function poll() {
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
    const before = new Set(pendingOrders().map((o) => o.order_id));
    applyState(data);
    const fresh = pendingOrders().filter((o) => !before.has(o.order_id));
    if (fresh.length) toast(fresh.length === 1 ? `${fresh[0].product} is waiting for your approval.` : `${fresh.length} purchases are waiting for your approval.`);
  } finally {
    state.polling = false;
  }
}

export function handleReturn() {
  const p = new URLSearchParams(location.search);
  // PayPal sends people back with ?paypal=<status>, every other rail with ?payment=<status>
  const status = p.get("payment") || p.get("paypal");
  if (!status) return;
  const order = (state.data?.orders || []).find((o) => o.order_id === p.get("order"));
  const card = order?.rail === "card"; // "paid by card", not "paid with Card"
  const via = card ? "card" : railLabel(order?.rail || (p.get("paypal") ? "paypal" : null));
  const msg = {
    captured: [`Payment approved and paid ${card ? "by card" : `with ${via}`}.`, true],
    processing: [`Payment approved. ${card ? "Your bank" : via} is completing it now.`, true],
    cancelled: [card ? "You declined the card payment. Nothing was charged." : `You declined in ${via}. Nothing was charged.`, true],
    failed: [`The ${via} payment didn't go through. Nothing was charged; you can try again from Approvals.`, false],
    denied: ["That order can no longer be paid.", false],
    error: [`${card ? "The card checkout" : via} returned an error. See the payment details.`, false],
    unknown: ["That payment wasn't found.", false],
  }[status] || [`${via}: ${status}`, false];
  toast(...msg);
  history.replaceState(null, "", location.pathname + (location.hash || "#/home"));
}

// ------------------------------------------------------------------ events
export function bind() {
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
document.addEventListener("change", (e) => {
  if (e.target.id === "act-range") { state.activityRange = e.target.value; renderActivity(); }
  if (e.target.id === "act-mandate") { state.activityMandate = e.target.value || null; renderActivity(); }
});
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
    if ("resetSandbox" in d) return confirmReset();
    if ("resetConfirm" in d) {
      if (t.disabled) return;
      t.disabled = true; t.setAttribute("aria-busy", "true"); t.textContent = "Starting over…";
      try {
        await api("/api/sandbox/reset", { method: "POST" });
        location.assign(location.pathname + "#/home"); // a fresh page: nothing of the old demo stays in memory
        location.reload();
      } catch (err) {
        toast(`Couldn't start over: ${err.message}`, false);
        t.disabled = false; t.removeAttribute("aria-busy"); t.textContent = "Start over";
      }
      return;
    }
    if (d.resume) {
      if (t.disabled) return;
      t.disabled = true; t.setAttribute("aria-busy", "true");
      try {
        await api(`/api/mandates/${encodeURIComponent(d.resume)}/resume`, { method: "POST" });
        toast("Your agent can buy again.");
      } catch (err) {
        toast(`Couldn't resume: ${err.message}`, false);
        t.disabled = false; t.removeAttribute("aria-busy");
      }
      return refresh();
    }
    if (d.declineAsk) return confirmDecline(d.declineAsk);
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

export async function init() {
  bind();
  const [config, catalog] = await Promise.all([api("/api/config"), api("/api/products")]);
  state.config = config;
  // the sign in front of money fields: ₹ in the Indian store, $ in the US one
  const sign = new Intl.NumberFormat("en", { style: "currency", currency: config.currency || "USD" }).formatToParts(0).find((x) => x.type === "currency")?.value || "$";
  document.documentElement.style.setProperty("--cur-sign", JSON.stringify(sign));
  catalog.products.forEach((p) => state.products.set(p.product_id, p));
  renderEnv();
  await refresh();
  route();
  handleReturn();
  document.documentElement.dataset.app = "ready"; // for tests and tools: the first state is on screen
  setInterval(poll, POLL_MS);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
  window.addEventListener("focus", poll);
}

init().catch((err) => {
  $("#v-home").innerHTML = `<section class="card"><div class="empty-state">${icon("alert")}<h3>Couldn't reach the gateway</h3><p>${esc(err.message)}. Reload the page to try again.</p></div></section>`;
  toast(`Could not load: ${err.message}`, false);
});
