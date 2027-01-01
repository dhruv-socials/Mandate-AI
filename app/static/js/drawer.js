// The drawer and what opens in it: receipts, approvals, blocks and the mandate form.

import { $, $$, REDUCED, state } from "./core.js";
import { I, icon } from "./icons.js";
import { dateOf, defaultRail, esc, money, railLabel, timeOf, titleCase } from "./format.js";
import { api, toast } from "./api.js";
import { art, merchantOf } from "./art.js";
import { checkMarks, checkStates, checksHTML } from "./checks.js";
import { ORDER_STATUS, constraintsOf, daysUntil, expiresAt, headOf, isExpired, mandates, nextStep, pendingOrders, plainReasons, whenOf } from "./data.js";
import { PERIOD_LABEL, PERIOD_WORD } from "./card.js";
import { EVENT_NAMES } from "./views.js";
import { focusKey, refresh } from "./main.js";

// ------------------------------------------------------------------ drawer
// Focus goes back to what opened the drawer. Only the first open counts (a drawer that redraws
// itself, like a receipt after loading, is not a new opener), and if a refresh replaced that
// control while the drawer was open, its copy is found again.
export let lastFocus = null, lastFocusKey = null;
// The drawer stays mounted until its exit has played. Opening it again mid-close just
// flips the state back, and the transition turns around from wherever it is.
export let drawerTimer = 0;
// Counts every open and close, so a slow load can tell whether its drawer is still the one shown.
export let drawerSeq = 0;
export const drawerOpen = () => { const d = $("#drawer"); return !d.hidden && d.dataset.state !== "closing"; };
export function openDrawer(title, body, foot = "") {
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
export function closeDrawer() {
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

export async function openOrder(orderId) {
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
  const order = (state.data.orders || []).find((o) => o.order_id === orderId);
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
      <div><dt>Paid with</dt><dd>${esc(railLabel(ev.rail || "paypal"))}</dd></div>
      <div><dt>${esc(railLabel(ev.rail || "paypal"))} order</dt><dd class="mono">${esc(ev.provider_order_id)}</dd></div>
      ${ev.capture_id ? `<div><dt>Capture</dt><dd class="mono">${esc(ev.capture_id)}</dd></div>` : ""}
      <div><dt>Requested</dt><dd>${dateOf(req.issued_at)}, ${timeOf(req.issued_at)}</dd></div>
      <div><dt>Mandate</dt><dd class="mono">${esc(intent.id)}</dd></div>
    </dl>
    <div><p class="block-title">Signed records</p><ol class="sig-list">
      ${sig("You signed the mandate", `${money(intent.constraints.total_max)} total, up to ${money(intent.constraints.per_txn_max)} per purchase`, ev.intent_mandate.signed_by)}
      ${sig("Merchant signed the cart", `${item.quantity} × ${esc(item.name)} at ${money(item.unit_price)}`, ev.cart_mandate.signed_by)}
      ${sig("Agent signed the request", `Single-use request sent at ${timeOf(req.issued_at)}`, ev.agent_request.signed_by)}
      ${sig("Payment id links all three", ev.hash_links.payment_mandate_id_matches ? "The payment's request id is the hash of your mandate and the merchant's cart" : "The payment id does not match the signed records", "", ev.hash_links.payment_mandate_id_matches)}
    </ol></div>
    <div><p class="block-title">Timeline</p><ol class="tl">${events.map((e) => `<li>${esc(EVENT_NAMES[e.type] || e.type)}<span>${timeOf(e.ts)}</span></li>`).join("")}</ol></div>
    <p class="callout">${ev.audit_chain.valid ? "<b>Audit log verified.</b> This bundle can be checked offline with the public keys above." : "<b>Audit log check failed.</b>"}
      <br><a class="link" href="api/evidence/${encodeURIComponent(orderId)}" download="evidence-${esc(orderId)}.json">Download evidence file</a></p>`;
  const foot = (order?.status === "awaiting_approval" && order.approve_url
      ? `<button class="btn btn-ghost" data-decline="${esc(orderId)}">Decline</button><a class="btn btn-paypal" href="${esc(order.approve_url)}" data-approve="${esc(orderId)}">Review and approve</a>`
      : `<button class="btn btn-ghost" data-print>${icon("print")}Print or save as PDF</button><button class="btn btn-ghost" data-close>Close</button>`);
  openDrawer("Payment details", printHead("Payment receipt") + body, foot);
}

// Only on paper: who issued the record and when it was printed.
export const printHead = (kind) => `<div class="print-head"><b>Mandate</b><span>${kind}</span><span>Printed ${dateOf(new Date())}, ${timeOf(new Date())}</span></div>`;

// The last look before money moves: what it is, why you're asked, what the gateway checked and
// what's left afterwards. The payment app (PayPal, UPI) only opens from here.
export function openApproval(orderId) {
  const o = (state.data?.orders || []).find((x) => x.order_id === orderId);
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
      <div><dt>Lapses if not approved</dt><dd>${whenOf(expiresAt(o))}</dd></div>
    </dl>
    <p class="callout">This amount is already held from your budget. ${o.rail === "card" ? "The card checkout" : esc(railLabel(o.rail))} opens next to take the payment; if you decline, the hold is released.</p>`,
    `<button class="btn btn-ghost" data-decline="${esc(orderId)}">Decline</button><a class="btn btn-paypal" href="${esc(o.approve_url)}">${o.rail === "card" ? "Pay by card" : `Continue to ${esc(railLabel(o.rail))}`}</a>`);
  return true;
}

export function openDenial(seq) {
  const d = (state.data.denials || []).find((x) => String(x.seq) === String(seq));
  if (!d) return;
  openDrawer("Blocked attempt", `${printHead("Blocked attempt")}
    <div class="receipt-top">${art(d.product_id)}
      <div class="receipt-id"><p class="receipt-name">${esc(d.product)}${d.quantity > 1 ? ` × ${d.quantity}` : ""}</p>
      <span class="receipt-checks">${checkMarks(checkStates({ kind: "denial", rules: d.rules }))}<span class="status st-stop">Blocked</span></span></div>
      <p class="receipt-amount is-blocked">${d.amount ? money(d.amount) : "—"}</p></div>
    <p class="callout"><b>No money moved.</b> This attempt was stopped by your mandate before any payment was made.</p>
    <div><p class="block-title">Why it was blocked</p><ul class="reasons">${plainReasons(d, constraintsOf(d.mandate_id)).map((r) => `<li>${esc(r)}</li>`).join("")}</ul>
      ${nextStep(d, mandates().find((x) => x.id === headOf(d.mandate_id)))}</div>
    <div><p class="block-title">Gateway checks</p>${checksHTML({ status: "denied", rules: d.rules }, "is-boxed")}</div>
    <dl class="kv leaders"><div><dt>When</dt><dd>${dateOf(d.ts)}, ${timeOf(d.ts)}</dd></div>
      <div><dt>Rules</dt><dd class="mono-lines">${d.rules.map(esc).join("<br>")}</dd></div>
      <div><dt>Mandate</dt><dd class="mono">${esc(d.mandate_id)}</dd></div></dl>`,
    `<button class="btn btn-ghost" data-print>${icon("print")}Print or save as PDF</button><button class="btn btn-ghost" data-close>Close</button>`);
}

// The mandate form. Given a mandate, it changes that mandate's limits: the same form, prefilled,
// signing a new version that replaces it. What was spent carries over.
export function openNewMandate(m = null) {
  const blocked = ["gift_cards", "crypto", "money_transfer", "prepaid_cards"];
  const cats = state.config.categories.filter((c) => !blocked.includes(c));
  const c = m?.constraints, b = m?.budget;
  const v = (x, d) => esc(x ?? d);
  const s = state.config.suggested_limits || { total_max: "120", per_txn_max: "60", step_up_above: "40" };
  // the optional rules: a new mandate pauses the agent after 5 blocked attempts; the rest start off
  const caps = c?.category_caps || {}, shops = c?.allowed_merchants || [];
  const pauseAfter = m ? c.pause_after_blocks ?? "" : 5;
  const hasRules = Boolean(c && (c.max_purchases_per_day || c.max_spend_per_day || Object.keys(caps).length || shops.length));
  const zone = (() => {
    try { return new Intl.DateTimeFormat("en", { timeZone: state.config.timezone, timeZoneName: "long" }).formatToParts(new Date()).find((x) => x.type === "timeZoneName")?.value; } catch { return ""; }
  })();
  const left = m ? daysUntil(m.valid_until) : 30, daysLeft = left >= 1 ? Math.min(365, left) : 30;
  const allowed = c ? c.allowed_categories : ["groceries", "household"];
  const period = c?.budget_period || "once";
  // how purchases are paid: offered only when this store has a choice (UPI or card in India)
  const rails = (state.config.rails || []).filter((r) => r.currencies.includes(state.config.currency));
  const rail = c?.payment_rail || defaultRail();
  const railPicker = rails.length > 1 ? `<fieldset class="field fieldset"><legend>Pays with</legend>
        <div class="toggles">${rails.map((r) => `<label class="toggle-chip"><input type="radio" name="payment_rail" value="${esc(r.name)}" ${r.name === rail ? "checked" : ""}><span>${esc(r.label)}</span></label>`).join("")}</div>
        <small>Signed into the mandate: the agent can't switch it, and a payment made another way is never taken.</small></fieldset>` : "";
  const waitingOrders = m ? pendingOrders().filter((o) => o.mandate_id === m.id) : [];
  const waiting = waitingOrders.length;
  // what still counts after signing: the waiting purchases are cancelled, everything else stays
  const carried = m ? Math.max(0, Number(b.committed) - waitingOrders.reduce((t, o) => t + Number(o.amount || 0), 0)) : 0;
  const amendNote = m ? `<p class="callout"><b>This signs version ${(m.version || 1) + 1}.</b> ${money(carried)} already spent${PERIOD_WORD[b.period] || ""} still counts against the new budget.${waiting ? ` ${waiting === 1 ? "1 purchase" : `${waiting} purchases`} waiting for approval will be cancelled, since ${waiting === 1 ? "it was" : "they were"} checked against the old limits.` : ""}</p>`
    : `<p class="callout">Your key signs these limits. The agent can only spend within them, and you can revoke the mandate at any time.</p>`;
  openDrawer(m ? (isExpired(m) ? "Renew mandate" : "Change limits") : "New mandate", `<form class="form" id="mandate-form" ${m ? `data-amend="${esc(m.id)}"` : ""}>
      <label class="field">What may the agent buy?<input name="description" required minlength="3" maxlength="300" value="${v(m?.description, "Keep my kitchen stocked with groceries and household basics")}"></label>
      <div class="grid-2">
        <label class="field">Budget<span class="money-field"><input name="total_max" type="number" min="1" step="0.01" value="${v(c?.total_max, s.total_max)}" required></span></label>
        <label class="field">Budget refills<select name="budget_period">${Object.entries(PERIOD_LABEL).map(([k, l]) => `<option value="${k}" ${k === period ? "selected" : ""}>${l === "One budget" ? "Never: one budget" : l}</option>`).join("")}</select></label>
        <label class="field">Per purchase<span class="money-field"><input name="per_txn_max" type="number" min="1" step="0.01" value="${v(c?.per_txn_max, s.per_txn_max)}" required></span></label>
        <label class="field">Ask me above<span class="money-field"><input name="step_up_above" type="number" min="0" step="0.01" value="${v(c?.step_up_above, s.step_up_above)}" required></span><small>${rails.length > 1 ? "You approve these at checkout" : `You approve these in ${esc(railLabel(rail))}`}</small></label>
        <label class="field">Max per item<input name="max_quantity_per_item" type="number" min="1" max="100" value="${v(c?.max_quantity_per_item, "5")}" required></label>
        <label class="field">Valid for (days)<input name="valid_days" type="number" min="1" max="365" value="${daysLeft}" required>${m ? "<small>From today</small>" : ""}</label>
      </div>
      ${railPicker}
      <fieldset class="field fieldset"><legend>Allowed categories</legend>
        <div class="toggles">${cats.map((x) => `<label class="toggle-chip"><input type="checkbox" name="cat" value="${x}" ${allowed.includes(x) ? "checked" : ""}><span>${esc(titleCase(x))}</span></label>`).join("")}</div></fieldset>
      <div class="never">Never allowed: ${blocked.map((x) => `<span class="chip chip-stop">${esc(titleCase(x))}</span>`).join("")}</div>
      <details class="more-rules" ${hasRules ? "open" : ""}>
        <summary>More rules<small>Daily limits, shops, category limits</small></summary>
        <div class="more-rules-body">
          <div class="grid-2">
            <label class="field">Purchases a day<input name="max_purchases_per_day" type="number" min="1" max="100" placeholder="No limit" value="${v(c?.max_purchases_per_day, "")}"></label>
            <label class="field">Spending a day<span class="money-field"><input name="max_spend_per_day" type="number" min="1" step="0.01" placeholder="No limit" value="${v(c?.max_spend_per_day, "")}"></span></label>
          </div>
          ${zone ? `<small>A day runs from midnight to midnight, ${esc(zone)}.</small>` : ""}
          <fieldset class="field fieldset"><legend>Only these shops</legend>
            <div class="toggles">${(state.config.merchants || []).map((x) => `<label class="toggle-chip"><input type="checkbox" name="shop" value="${esc(x.id)}" ${shops.includes(x.id) ? "checked" : ""}><span>${esc(x.name)}</span></label>`).join("")}</div>
            <small>Pick none to allow any shop.</small></fieldset>
          <fieldset class="field fieldset"><legend>Limit per category</legend>
            <div class="grid-2">${cats.map((x) => `<label class="field">${esc(titleCase(x))}<span class="money-field"><input name="cap_${esc(x)}" type="number" min="1" step="0.01" placeholder="No limit" value="${v(caps[x], "")}"></span></label>`).join("")}</div>
            <small>Counts only for the categories you allow above, and refills with the budget.</small></fieldset>
          <label class="field">Pause the agent after<input name="pause_after_blocks" type="number" min="1" max="100" placeholder="Never" value="${esc(pauseAfter)}"><small>blocked attempts within a day. You resume it from Home.</small></label>
        </div>
      </details>
      ${amendNote}
    </form>`,
    `<button class="btn btn-ghost" data-close>Cancel</button><button class="btn btn-primary" type="submit" form="mandate-form">${m ? `Sign version ${(m.version || 1) + 1}` : "Sign mandate"}</button>`);
}

// A problem with the form shows under the field it's about (or at the end of the form), is read
// out once, and takes focus there. Called with nothing, it clears the last one.
export function formError(form, name, msg) {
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
    input.closest("details")?.setAttribute("open", ""); // a field in a closed section can't take focus
    input.focus();
  } else form.append(p);
}

export async function submitMandate(form) {
  if (form.dataset.busy) return; // a second Enter or click while signing does nothing
  const f = new FormData(form);
  const n = (k) => Number(f.get(k));
  if (n("per_txn_max") > n("total_max")) return formError(form, "per_txn_max", "Per purchase can't be more than the whole budget.");
  if (n("step_up_above") > n("per_txn_max")) return formError(form, "step_up_above", "Ask me above can't be more than the per-purchase limit.");
  const optional = (k) => (f.get(k) === "" || f.get(k) === null ? null : f.get(k));
  if (optional("max_spend_per_day") && n("max_spend_per_day") > n("total_max")) return formError(form, "max_spend_per_day", "Spending a day can't be more than the whole budget.");
  const allowedCats = f.getAll("cat"), caps = {};
  for (const cat of allowedCats) {
    const cap = optional(`cap_${cat}`);
    if (cap === null) continue;
    if (Number(cap) > n("total_max")) return formError(form, `cap_${cat}`, `The limit for ${titleCase(cat)} can't be more than the whole budget.`);
    caps[cat] = cap;
  }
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
        allowed_categories: allowedCats,
        payment_rail: f.get("payment_rail") || null,
        allowed_merchants: f.getAll("shop"),
        max_purchases_per_day: optional("max_purchases_per_day") === null ? null : Number(f.get("max_purchases_per_day")),
        max_spend_per_day: optional("max_spend_per_day"),
        category_caps: caps,
        pause_after_blocks: optional("pause_after_blocks") === null ? null : Number(f.get("pause_after_blocks")),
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

export function confirmDecline(orderId) {
  const o = (state.data?.orders || []).find((x) => x.order_id === orderId);
  if (!o) return;
  openDrawer("Decline this purchase?", `<p><b>${esc(o.product)}${o.quantity > 1 ? ` × ${o.quantity}` : ""}</b>, ${money(o.amount, o.currency)}</p>
    <p class="callout">Nothing has been charged. The amount held for it goes back to your budget, and your agent can ask again later.</p>`,
    `<button class="btn btn-ghost" data-close>Keep it</button><button class="btn btn-danger" data-decline="${esc(orderId)}">Decline</button>`);
}

export function confirmReset() {
  openDrawer("Start over?", `<p>You get an empty demo: no mandates, purchases or blocked attempts, and a new signing key when you sign again.</p>
    <p class="callout">This demo can't be reopened afterwards. Test payments already made stay in the audit log.</p>`,
    `<button class="btn btn-ghost" data-close>Keep this demo</button><button class="btn btn-danger" data-reset-confirm>Start over</button>`);
}

export function confirmRevoke(id) {
  openDrawer("Revoke this mandate?", `<p>Your agent won't be able to spend under it again, and any purchase still waiting for approval can no longer be paid.</p>
    <p class="callout">Payments already made are not affected.</p>`,
    `<button class="btn btn-ghost" data-close>Keep it</button><button class="btn btn-danger" data-revoke-confirm="${esc(id)}">Revoke mandate</button>`);
}
