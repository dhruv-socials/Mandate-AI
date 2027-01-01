// Reading the state: mandates, activity, approvals, and why things were blocked.

import { state } from "./core.js";
import { dateOf, esc, meta, money, timeOf, titleCase } from "./format.js";
import { art, merchantOf } from "./art.js";
import { STAGES, checkMarks, checkStates } from "./checks.js";
import { resetDay } from "./card.js";

// ------------------------------------------------------------------ data helpers
export const mandates = () => state.data?.mandates || [];
// The key that signs your mandates: the server names it in the config, but a visitor of the
// public demo gets theirs with their first mandate, after the config was loaded.
export const userKey = () => state.config?.identities?.user || mandates().find((m) => m.issuer)?.issuer || null;
export const currentMandate = () => mandates().find((m) => m.id === state.mandateId) || null;
// The server keeps an expired mandate "active" (it can still be extended with new limits), but
// it can't pay for anything, so the pages around the card treat it as ended.
export const isExpired = (m) => Boolean(m) && m.budget.status === "active" && new Date(m.valid_until) <= Date.now();
export const canSpend = (m) => Boolean(m) && m.budget.status === "active" && !isExpired(m);
export const daysUntil = (ts) => Math.ceil((new Date(ts) - Date.now()) / 864e5);
export const pendingOrders = () => (state.data?.orders || []).filter((o) => o.status === "awaiting_approval");
export const constraintsOf = (mandateId) => mandates().find((m) => m.id === mandateId)?.constraints;
// A purchase waiting for approval lapses when the approval window closes (the gateway cancels it).
export const expiresAt = (o) => new Date(new Date(o.created_at).getTime() + (state.config.approval_timeout_minutes || 180) * 6e4);
// A time today, or a date and time on another day.
export const whenOf = (d) => (dateOf(d) === dateOf(new Date()) ? timeOf(d) : `${dateOf(d)}, ${timeOf(d)}`);

// A mandate and every earlier version of it (each new version names the one it replaced).
export function versionsOf(mandateId) {
  const ids = new Set();
  for (let id = mandateId; id && !ids.has(id); id = mandates().find((x) => x.id === id)?.supersedes) ids.add(id);
  return ids;
}
// The newest version of the mandate this one belongs to.
export function headOf(id) {
  const seen = new Set([id]);
  for (let next; (next = mandates().find((x) => x.supersedes === id)) && !seen.has(next.id);) { seen.add(next.id); id = next.id; }
  return id;
}
export function activityItems(mandateId) {
  const ids = mandateId ? versionsOf(mandateId) : null;
  const orders = (state.data?.orders || []).filter((o) => !ids || ids.has(o.mandate_id))
    .map((o) => ({ kind: "order", ts: o.created_at, ...o }));
  const denials = (state.data?.denials || []).filter((d) => !ids || ids.has(d.mandate_id))
    .map((d) => ({ kind: "denial", ...d }));
  return [...orders, ...denials].sort((a, b) => new Date(b.ts) - new Date(a.ts));
}

export const ORDER_STATUS = {
  captured: ["Paid", "st-ok"],
  awaiting_approval: ["Needs approval", "st-wait"],
  cancelled: ["Declined", "st-muted"],
  failed: ["Failed", "st-stop"],
  reserved: ["Processing", "st-muted"],
  capturing: ["Paying", "st-wait"],
  outcome_unknown: ["Checking the payment", "st-wait"],
  expired: ["Expired", "st-muted"],
};

// A ledger row: the item, the four checks it passed through, and what it cost.
export function rowHTML(it) {
  if (it.kind === "denial") {
    return `<button class="row is-blocked" data-open-denial="${it.seq}">${art(it.product_id)}
      <div class="row-main"><p class="row-title">${esc(it.product)}</p><p class="row-sub meta">${meta(esc(shortReason(it)), timeOf(it.ts))}</p></div>
      ${checkMarks(checkStates(it))}
      <div class="row-end"><span class="row-amount is-blocked">${it.amount ? money(it.amount) : "—"}</span><span class="status st-stop">Blocked</span></div></button>`;
  }
  const [label, cls] = ORDER_STATUS[it.status] || [titleCase(it.status), "st-muted"];
  return `<button class="row" data-open-order="${esc(it.order_id)}">${art(it.product_id)}
    <div class="row-main"><p class="row-title">${esc(it.product)}${it.quantity > 1 ? ` × ${it.quantity}` : ""}</p><p class="row-sub meta">${meta(esc(merchantOf(it.product_id) || titleCase(it.category)), timeOf(it.ts))}</p></div>
    ${checkMarks(checkStates(it))}
    <div class="row-end"><span class="row-amount">${money(it.amount, it.currency)}</span><span class="status ${cls}">${label}</span></div></button>`;
}

// What needs you: a purchase waiting for approval, or an attempt your mandate just stopped.
export function needHTML(it) {
  if (it.kind === "denial") {
    return `<div class="need is-blocked">
      <div class="need-main"><button class="need-name" data-open-denial="${it.seq}">${esc(it.product)}</button>
        <p class="need-sub">${checkMarks(checkStates(it))}<span>Blocked: ${esc(shortReason(it))}</span></p></div>
      <span class="need-amt is-blocked">${it.amount ? money(it.amount) : "—"}</span></div>`;
  }
  const c = constraintsOf(it.mandate_id);
  const why = it.step_up ? `, above your ${money(c?.step_up_above)} threshold` : "";
  return `<div class="need">
    <div class="need-main"><button class="need-name" data-open-order="${esc(it.order_id)}">${esc(it.product)}${it.quantity > 1 ? ` × ${it.quantity}` : ""}</button>
      <p class="need-sub">${checkMarks(checkStates(it))}<span>${esc(merchantOf(it.product_id) || titleCase(it.category))}${esc(why)}</span></p></div>
    <span class="need-amt">${money(it.amount, it.currency)}</span>
    <div class="need-actions"><button class="btn btn-ghost btn-sm" data-decline-ask="${esc(it.order_id)}">Decline</button>
      <a class="btn btn-paypal btn-sm" href="${esc(it.approve_url)}" data-approve="${esc(it.order_id)}">Approve</a></div></div>`;
}

// The four checks, explained once, with what each has stopped under this mandate.
export const STAGE_NOTES = [
  "From your agent, fresh, never replayed",
  "Signed by you, active, naming this agent",
  "The merchant signed exact items and prices",
  "Within your budget, caps and categories",
];
export function checksFieldHTML(denials) {
  const stopped = [0, 0, 0, 0], value = [0, 0, 0, 0];
  for (const d of denials) {
    const i = checkStates({ kind: "denial", rules: d.rules }).indexOf("fail");
    if (i >= 0) { stopped[i] += 1; value[i] += Number(d.amount || 0); }
  }
  // Said once: either nothing has been stopped yet, or each check names what it stopped.
  const any = stopped.some(Boolean);
  return `<section class="checks-row" aria-labelledby="checks-title">
    <div class="checks-lede"><h2 id="checks-title">Four checks before any payment</h2>
      <p>Every purchase your agent asks for passes these in order. A fooled agent still can't spend outside your mandate.</p>
      ${any ? "" : `<p class="checks-none">Nothing stopped yet.</p>`}
      <a class="btn btn-sm btn-ghost" href="#/security">Run the attack test</a></div>
    <ol class="checks-list">${STAGES.map((label, i) => `<li>
      <span class="checks-n" aria-hidden="true">${i + 1}</span>
      <b>${label}</b><span>${STAGE_NOTES[i]}</span>
      ${stopped[i] ? `<em>Stopped ${stopped[i]}${value[i] ? `, ${money(value[i])}` : ""}</em>` : ""}</li>`).join("")}</ol>
  </section>`;
}

// The optional rules a mandate carries, each with how much of it is used now, as [label, value
// HTML] pairs for a definition list. A rule the mandate doesn't set isn't listed.
export function extraRules(m) {
  const c = m.constraints, b = m.budget, out = [];
  const shopName = (id) => (state.config.merchants || []).find((x) => x.id === id)?.name || id;
  if (c.max_purchases_per_day) out.push(["Purchases a day", `${c.max_purchases_per_day}<span class="sub">${b.purchases_today || 0} made today</span>`]);
  if (c.max_spend_per_day) out.push(["Spending a day", `${money(c.max_spend_per_day)}<span class="sub">${money(Math.max(Number(c.max_spend_per_day) - Number(b.spent_today || 0), 0))} left today</span>`]);
  for (const [cat, cap] of Object.entries(c.category_caps || {})) {
    out.push([`${esc(titleCase(cat))} limit`, `${money(cap)}<span class="sub">${money(Math.max(Number(cap) - Number(b.by_category?.[cat] || 0), 0))} left</span>`]);
  }
  if (c.allowed_merchants?.length) out.push(["Shops", esc(c.allowed_merchants.map(shopName).join(", "))]);
  if (c.pause_after_blocks) out.push(["Pause the agent", b.paused ? "Paused now" : `After ${c.pause_after_blocks} blocked attempts in a day<span class="sub">${b.recent_blocks || 0} so far</span>`]);
  return out;
}

// Why a purchase was blocked, in plain words, from the rules that fired and what each was
// measured against. A rule this page has no words for keeps the server's own sentence; the
// server's wording also stays in the evidence file.
export function plainReasons(r, c) {
  const p = state.products.get(r.product_id) || {};
  const cat = titleCase(p.category || "a blocked category"), store = merchantOf(r.product_id) || "a store";
  const amt = r.amount ? money(r.amount) : "The amount";
  const said = {
    "item.blocked_category": `This is in ${cat}, a category no mandate allows, whatever the agent is told.`,
    "item.category_not_allowed": `This is in ${cat}, which isn't one of the categories you allowed${c?.allowed_categories?.length ? ` (${c.allowed_categories.map(titleCase).join(", ")})` : ""}.`,
    "item.merchant_not_allowed": `It's sold by ${store}, which isn't one of the stores you allowed.`,
    "item.quantity": c ? `It asked for ${r.quantity || "more than allowed"}, and your limit is ${c.max_quantity_per_item} of any one item.` : "It asked for more of one item than you allow.",
    "budget.per_txn": c ? `${amt} is over your ${money(c.per_txn_max)} limit for one purchase.` : `${amt} is over your limit for one purchase.`,
    "budget.total": `${amt} is more than was left in your budget.`,
    "budget.category_cap": c?.category_caps?.[p.category] ? `${amt} is more than was left of your ${money(c.category_caps[p.category])} limit for ${cat}.` : `${amt} is more than was left of your limit for this category.`,
    "velocity.daily_count": c?.max_purchases_per_day ? `You allow ${c.max_purchases_per_day} ${c.max_purchases_per_day === 1 ? "purchase" : "purchases"} a day, and the agent had already made ${c.max_purchases_per_day === 1 ? "it" : "them"}.` : "The agent had already made as many purchases as you allow in a day.",
    "velocity.daily_spend": c?.max_spend_per_day ? `${amt} is more than was left of your ${money(c.max_spend_per_day)} for one day.` : `${amt} is more than was left of your spending for the day.`,
    "mandate.paused": "Your agent was paused after repeated blocked attempts, so it can't buy anything until you resume it.",
    "mandate.unsupported": "The mandate has a rule this version of Mandate doesn't understand, so nothing can be bought under it.",
    "mandate.revoked": "You had revoked this mandate.",
    "mandate.expired": "The mandate had expired.",
    "mandate.not_yet_valid": "The mandate hadn't started yet.",
    "mandate.superseded": "The agent used an older version of the mandate, already replaced by new limits.",
    "mandate.signature": "The mandate it named doesn't carry your signature.",
    "mandate.unknown": "The mandate it named isn't one you signed.",
    "agent.not_delegated": "The request came from an agent you never gave this mandate to.",
    "request.signature": "The agent's request was changed after it was signed.",
    "request.replay": "The same signed request was sent twice. Each can be used only once.",
    "request.stale": "The request was too old to accept.",
    "cart.signature": "The cart wasn't signed by the merchant, so its prices couldn't be trusted.",
    "cart.expired": "The merchant's cart had expired.",
    "product.unknown": "The product isn't in the catalogue.",
  };
  const out = (r.rules || []).map((rule, i) => said[rule] || (/^cart\./.test(rule) ? "The merchant's cart didn't match what the agent asked for." : r.reasons?.[i]));
  const plain = [...new Set(out.filter(Boolean))];
  return plain.length ? plain : r.reasons || [];
}

// What you can do about a block, if anything: renew an expired mandate, or change limits that
// were too tight. Blocked categories are said to be fixed, so nobody hunts for a setting.
export function nextStep(r, m) {
  const rules = r.rules || [];
  if (!m || m.budget.status !== "active") return "";
  const step = (text, label) => `<div class="next-step"><p>${text}</p><button class="btn btn-ghost btn-sm" data-amend="${esc(m.id)}">${label}</button></div>`;
  if (isExpired(m)) return step("Renew the mandate to let your agent shop again.", "Renew");
  if (rules.includes("item.blocked_category")) return `<div class="next-step"><p>${esc(m.constraints.blocked_categories.map(titleCase).join(", "))} are blocked on every mandate, and that can't be changed.</p></div>`;
  if (rules.includes("mandate.paused")) return m.budget.paused ? `<div class="next-step"><p>Check what it tried, then let it buy again.</p><button class="btn btn-ghost btn-sm" data-resume="${esc(m.id)}">Resume the agent</button></div>` : "";
  if (rules.every((x) => x === "budget.total") && m.budget.resets_at) return step(`Your budget refills ${resetDay(m.budget.resets_at)}. To allow more sooner, change your limits.`, "Change limits");
  if (rules.every((x) => x.startsWith("velocity."))) return step("Your daily limits start again at midnight. To allow more today, change your limits.", "Change limits");
  const fixable = ["item.category_not_allowed", "item.merchant_not_allowed", "item.quantity", "budget.per_txn", "budget.total", "budget.category_cap", "velocity.daily_count", "velocity.daily_spend"];
  return rules.some((x) => fixable.includes(x)) ? step("Meant to allow it? Change your limits to sign a new version.", "Change limits") : "";
}

export function shortReason(d) {
  const rule = (d.rules || [])[0] || "";
  return {
    "item.blocked_category": "Category is never allowed",
    "item.category_not_allowed": "Category not in your mandate",
    "item.quantity": "Quantity over your limit",
    "budget.per_txn": "Over your per-purchase cap",
    "budget.total": "Over your remaining budget",
    "budget.category_cap": "Over your limit for the category",
    "velocity.daily_count": "Over your purchases a day",
    "velocity.daily_spend": "Over your spending a day",
    "item.merchant_not_allowed": "Shop not in your mandate",
    "mandate.paused": "Agent was paused",
    "mandate.revoked": "Mandate was revoked",
    "mandate.expired": "Mandate had expired",
    "agent.not_delegated": "Unknown agent",
    "request.replay": "Replayed request",
    "request.stale": "Stale request",
    "cart.signature": "Cart not signed by merchant",
  }[rule] || "Outside your mandate";
}
