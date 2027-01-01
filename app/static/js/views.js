// The pages: Home, Approvals, Activity, Mandates and Security.

import { $, sleep, state } from "./core.js";
import { icon } from "./icons.js";
import { dateOf, dayLabel, esc, meta, money, railLabel, shortId, timeOf, titleCase } from "./format.js";
import { animateFigures, frac, shownFigure, shownWidth } from "./motion.js";
import { api, toast } from "./api.js";
import { art, merchantOf } from "./art.js";
import { checkMarks, checkStates } from "./checks.js";
import { ORDER_STATUS, activityItems, canSpend, checksFieldHTML, constraintsOf, currentMandate, daysUntil, expiresAt, extraRules, headOf, isExpired, mandates, needHTML, pendingOrders, rowHTML, shortReason, userKey, whenOf } from "./data.js";
import { PERIOD_WORD, cardHTML, resetDay } from "./card.js";
import { refresh } from "./main.js";

// ------------------------------------------------------------------ views
export function renderHome() {
  const el = $("#v-home");
  const m = currentMandate();
  if (!m) {
    el.innerHTML = `<div class="card onboard">
      <div><h2>Let an AI agent shop for you, on a budget it can't break.</h2>
        <p>You sign your limits once. The agent searches, compares and asks to buy. Every purchase is checked against your signature before any money moves.</p>
        <button class="btn btn-primary" data-new-mandate>${icon("plus")}Set up your mandate</button>
        <p class="onboard-note">${state.config.private_sandbox ? "This demo is private to your browser. " : ""}Payments run in test mode, so no real money moves.</p></div>
      <ol class="steps">
        <li><div><b>Set your limits</b><span>Total budget, per-purchase cap, categories, and when you want to approve.</span></div></li>
        <li><div><b>Your agent shops</b><span>It finds what you asked for and requests the purchase.</span></div></li>
        <li><div><b>Every purchase is checked</b><span>Anything outside your mandate is blocked before any money moves.</span></div></li>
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
        : notice ? "" : `<div class="empty-state is-compact">${icon("inbox")}<h3>Nothing needs you</h3><p>${state.config.vault_enabled ? `Purchases above ${money(m.constraints.step_up_above)} wait here for your approval.` : `Each purchase your agent makes waits here until you approve it ${m.constraints.payment_rail === "card" ? "at the card checkout" : `in ${esc(railLabel(m.constraints.payment_rail || "paypal"))}`}.`}</p></div>`}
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
export function mandateNotice(m) {
  if (m.budget.status !== "active") return "";
  if (m.budget.paused && !isExpired(m)) {
    return `<div class="home-notice is-stop" role="status"><div><b>Your agent is paused</b><p>It was blocked ${m.constraints.pause_after_blocks} times within a day, so it can't buy anything until you resume it. Check Activity to see what it tried.</p></div><button class="btn btn-ghost btn-sm" data-resume="${esc(m.id)}">Resume</button></div>`;
  }
  const days = daysUntil(m.valid_until), left = Number(m.budget.remaining);
  const [cls, title, text, action] = isExpired(m)
    ? ["is-stop", "This mandate has expired", `It ended on ${dateOf(m.valid_until)}. Your agent can't buy anything until you renew it.`, "Renew"]
    : days <= 3 ? ["", days <= 1 ? "Expires within a day" : `Expires in ${days} days`, `On ${dateOf(m.valid_until)}. Extend it to keep your agent shopping.`, "Extend"]
    : left <= 0 ? ["", "Nothing left to spend", m.budget.resets_at ? `The budget refills ${resetDay(m.budget.resets_at)}.` : "Raise the budget to let your agent buy again.", m.budget.resets_at ? "" : "Change limits"]
    : [];
  if (!title) return "";
  return `<div class="home-notice ${cls}" role="status"><div><b>${title}</b><p>${text}</p></div>${action ? `<button class="btn btn-ghost btn-sm" data-amend="${esc(m.id)}">${action}</button>` : ""}</div>`;
}

export function apprHTML(o) {
  const c = constraintsOf(o.mandate_id);
  const why = o.step_up ? `Above your ${money(c?.step_up_above)} approval threshold` : "Allowed by your mandate. Nothing is charged until you approve.";
  return `<article class="appr">${art(o.product_id)}
    <div class="appr-main"><button class="need-name" data-open-order="${esc(o.order_id)}">${esc(o.product)}${o.quantity > 1 ? ` × ${o.quantity}` : ""}</button>
      <p class="appr-meta meta">${meta(esc(merchantOf(o.product_id) || titleCase(o.category)), `Asked ${timeOf(o.created_at)}`, `Lapses ${whenOf(expiresAt(o))}`)}</p>
      <p class="need-sub">${checkMarks(checkStates(o))}<span>${esc(why)}</span></p></div>
    <span class="appr-amt">${money(o.amount, o.currency)}</span>
    <div class="appr-actions"><button class="btn btn-ghost" data-decline-ask="${esc(o.order_id)}">Decline</button>
      <a class="btn btn-paypal" href="${esc(o.approve_url)}" data-approve="${esc(o.order_id)}">Review and approve</a></div></article>`;
}

export function renderApprovals() {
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
        <li><b>You approve in your payment app</b><span>Only then is it paid. Declining releases the amount back to your budget.</span></li>
      </ol>
    </aside></div>`;
}

// Activity: a statement you can filter, search, narrow by date and export.
export const ACT_RANGES = [["all", "All time"], ["7", "Last 7 days"], ["30", "Last 30 days"], ["month", "This month"]];
export const ACT_FILTERS = {
  all: () => true,
  paid: (i) => i.kind === "order" && i.status === "captured",
  waiting: (i) => i.kind === "order" && i.status === "awaiting_approval",
  blocked: (i) => i.kind === "denial",
  declined: (i) => i.kind === "order" && ["cancelled", "failed", "expired"].includes(i.status),
};
export function inRange(ts, range) {
  if (range === "all") return true;
  const t = new Date(ts), now = new Date();
  if (range === "month") return t.getFullYear() === now.getFullYear() && t.getMonth() === now.getMonth();
  return now - t <= Number(range) * 864e5;
}
export const catOf = (it) => it.category || state.products.get(it.product_id)?.category || "";
export const storeOf = (it) => merchantOf(it.product_id) || titleCase(catOf(it));
export function searchable(it) {
  const q = state.activityQuery.trim().toLowerCase();
  if (!q) return true;
  return [it.product, storeOf(it), catOf(it), it.kind === "denial" ? shortReason(it) : ""]
    .some((v) => String(v || "").toLowerCase().includes(q));
}
// What the statement shows right now: search and period first, then the status tab.
export function activityShown() {
  const base = activityItems(state.activityMandate || null).filter((it) => inRange(it.ts, state.activityRange) && searchable(it));
  return { base, items: base.filter(ACT_FILTERS[state.activityFilter] || ACT_FILTERS.all) };
}

export function renderActivity() {
  const el = $("#v-activity");
  // The toolbar is drawn once, so the search box keeps focus while the list below redraws.
  if (!$("#act-list", el)) {
    el.innerHTML = `<div class="act-tools">
        <div class="filters" role="group" aria-label="Show" id="act-tabs"></div>
        <div class="act-search">
          <label class="act-q"><span class="sr-only">Search activity</span>${icon("search")}<input id="act-q" type="search" placeholder="Search item or store" autocomplete="off" value="${esc(state.activityQuery)}"></label>
          <label class="act-range act-mandate"><span class="sr-only">Mandate</span><select id="act-mandate"></select></label>
          <label class="act-range"><span class="sr-only">Period</span><select id="act-range">${ACT_RANGES.map(([v, l]) => `<option value="${v}" ${v === state.activityRange ? "selected" : ""}>${l}</option>`).join("")}</select></label>
          <button class="btn btn-ghost btn-sm" id="act-export" type="button">${icon("download")}Export CSV</button>
        </div></div>
      <p class="act-count" id="act-count" role="status" aria-live="polite"></p>
      <div id="act-list"></div>`;
  }
  const f = state.activityFilter, { base, items } = activityShown();
  const narrowed = Boolean(state.activityQuery.trim()) || state.activityRange !== "all" || Boolean(state.activityMandate);
  // one choice per mandate (its newest version stands for all of them); shown once there are two
  const heads = mandates().filter((m) => !mandates().some((x) => x.supersedes === m.id));
  if (state.activityMandate && !heads.some((m) => m.id === state.activityMandate)) state.activityMandate = null;
  const pick = $("#act-mandate", el), ended = (m) => (m.budget.status === "revoked" ? ", revoked" : isExpired(m) ? ", expired" : "");
  pick.innerHTML = `<option value="">All mandates</option>${heads.map((m) => `<option value="${esc(m.id)}">${esc(m.description.length > 38 ? `${m.description.slice(0, 36)}…` : m.description)}${ended(m)}</option>`).join("")}`;
  pick.value = state.activityMandate || "";
  pick.closest("label").hidden = heads.length < 2;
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
export function exportActivity() {
  const { items } = activityShown();
  if (!items.length) return;
  const cell = (v) => {
    let x = String(v ?? "");
    if (/^[=+\-@\t\r]/.test(x)) x = `'${x}`;
    return `"${x.replace(/"/g, '""')}"`;
  };
  const pad = (n) => String(n).padStart(2, "0");
  const day = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const head = ["Date", "Time", "Item", "Quantity", "Store", "Category", "Amount", "Currency", "Status", "Reason", "Paid with", "Payment order", "Mandate"];
  const rows = items.map((it) => {
    const d = new Date(it.ts), denial = it.kind === "denial";
    const status = denial ? "Blocked" : (ORDER_STATUS[it.status] || [titleCase(it.status)])[0];
    const reason = denial ? shortReason(it) : it.step_up && it.status === "awaiting_approval" ? "Above your approval amount" : "";
    return [day(d), `${pad(d.getHours())}:${pad(d.getMinutes())}`, it.product, it.quantity || 1, storeOf(it), titleCase(catOf(it)),
      it.amount ? Number(it.amount).toFixed(2) : "", it.currency || "USD", status, reason, denial ? "" : railLabel(it.rail), denial ? "" : it.order_id, it.mandate_id];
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

export const shortDid = (did) => shortId(did, 16, 6);
export const seal = () => `<span class="seal" aria-hidden="true"><svg viewBox="0 0 440 440">${Array.from({ length: 12 }, (_, k) => `<ellipse cx="220" cy="220" rx="200" ry="70" transform="rotate(${k * 15} 220 220)"/>`).join("")}</svg></span>`;

export function renderMandates() {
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
        ${fact("Signed by", `You<span class="mono">${esc(shortDid(m.issuer || ids.user))}</span>`)}
        ${fact("Delegated to", `Shopping agent<span class="mono">${esc(shortDid(m.agent))}</span>`)}
        ${fact("Budget", `${money(m.constraints.total_max)}${m.budget.period === "once" ? " in total" : m.budget.period === "week" ? " every week" : " every month"}${m.budget.resets_at ? `<span class="sub">Refills ${resetDay(m.budget.resets_at)}</span>` : ""}`)}
        ${fact(expired ? "Expired on" : "Valid until", dateOf(m.valid_until))}
        ${m.version > 1 ? fact("Version", `v${m.version}<span class="sub">Replaces <span class="mono">${esc(m.supersedes)}</span></span>`) : ""}
        ${fact("Pays with", esc(railLabel(m.constraints.payment_rail || "paypal")))}
        ${m.constraints.payment_rail === "paypal" || !m.constraints.payment_rail ? fact("Saved PayPal wallet", m.budget.wallet_saved ? "Saved" : "Not saved", m.version <= 1) : ""}
        ${extraRules(m).map(([label, value]) => fact(label, value)).join("")}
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
          <div class="mrow-end"><a class="link" href="#/activity?mandate=${esc(headOf(x.id))}">Activity</a><span class="status ${on ? "st-ok" : "st-muted"}">${on ? (current ? "In use" : "Active") : ended ? "Expired" : b.status === "superseded" ? "Replaced" : "Revoked"}</span>${on && !current ? `<button class="btn btn-ghost btn-sm" data-use="${x.id}">Use this mandate</button>` : ""}</div></div>`;
      }).join("")}</div></section>`;
  animateFigures(el);
}

export function renderSecurity() {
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
        <p>Seventeen attacks, each on a throwaway mandate in an isolated sandbox, so your real mandates, budget and audit log are never touched. An independent audit then re-checks every order. The number that matters is money moved outside a mandate.</p>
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
        <div class="ids">${[["You", "Sign mandates", userKey() || "Made when you sign your first mandate", "key"], ["Shopping agent", "Signs purchase requests", ids.agent, "agent"], ["Merchant", "Signs carts and prices", ids.merchant, "store"]]
          .map(([who, role, did, ic]) => `<div class="id-row"><span class="id-icon">${icon(ic)}</span>
            <div class="id-text"><b>${who}</b><span class="id-role">${role}</span><span class="mono">${esc(did)}</span></div>
            <button class="btn btn-ghost btn-sm" data-copy="${esc(did)}" aria-label="Copy ${who} key id">${icon("copy")}</button></div>`).join("")}</div>
      </section>
    </div>`;
  renderAttackList();
}

export const EVENT_NAMES = {
  "mandate.signed": "Mandate signed",
  "mandate.revoked": "Mandate revoked",
  "mandate.amended": "Limits changed, new version signed",
  "purchase.rejected": "Request rejected",
  "purchase.denied": "Purchase blocked",
  "purchase.reserved": "Budget reserved",
  "purchase.idempotent_replay": "Repeat submission ignored",
  // what happens at the payment rail (the event's payload names which one)
  "payment.order_created": "Payment request created",
  "payment.captured": "Paid",
  "payment.wallet_saved": "Wallet saved",
  "payment.cancelled": "Order declined",
  "payment.capture_refused": "Capture refused",
  "payment.error": "Payment error",
  "payment.outcome_unknown": "Payment not confirmed",
  "payment.outcome_resolved": "Payment outcome checked",
  "payment.order_abandoned": "Order abandoned",
  "payment.late_capture": "Paid after a delay",
  "payment.webhook": "Provider notification",
  "payment.capture_after_release": "Paid after budget was released",
  "payment.capture_denied": "Payment denied",
  "payment.refunded": "Refunded",
  "payment.reversed": "Reversed (chargeback)",
  // the same events as older versions recorded them, before there was more than PayPal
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

export function renderAttackList() {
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

export async function runAttacks() {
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
