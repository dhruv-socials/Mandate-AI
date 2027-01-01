// The gateway's four checks and its decision.

import { state } from "./core.js";
import { I, icon } from "./icons.js";
import { esc, meta, money, railLabel } from "./format.js";
import { art, merchantOf } from "./art.js";
import { constraintsOf, plainReasons } from "./data.js";

// ------------------------------------------------------------------ gateway decision
export const STAGES = ["Agent signature", "Your mandate", "Merchant cart", "Spending rules"];
export const STAGE_ICONS = ["ckSig", "ckMandate", "ckCart", "ckRules"];
export const STAGE_STATE = { pass: "passed", fail: "failed", warn: "needs your approval", none: "not reached" };
// The state of each of the four checks, in the order the gateway runs them.
export function checkStates(r) {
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
export function checkMarks(states, cls = "") {
  const label = STAGES.map((s, i) => `${s} ${STAGE_STATE[states[i]]}`).join(", ");
  return `<span class="checks4 ${cls}" role="img" aria-label="${esc(label)}">${states.map((st, i) =>
    `<span class="ck ${st}" style="--i:${i}" title="${STAGES[i]}: ${STAGE_STATE[st]}"><svg viewBox="0 0 24 24" aria-hidden="true">${I[STAGE_ICONS[i]]}</svg></span>`).join("")}</span>`;
}
export function stageOf(rule) {
  if (/^request\./.test(rule)) return 0;
  if (/^(mandate|agent)\./.test(rule)) return 1;
  if (/^(cart|product)\./.test(rule)) return 2;
  return 3;
}
// The four checks written out, for the verdict and the blocked-attempt record: each
// pictogram over its name and what happened there, in the order the gateway ran them.
export const STAGE_WORD = { pass: "Passed", fail: "Failed", warn: "Needs you", none: "Not reached" };
export function checksHTML(r, cls = "") {
  const states = checkStates(r);
  return `<ol class="vchecks ${cls}" aria-label="Gateway checks">${states.map((st, i) =>
    `<li class="vck ${st}" style="--i:${i}"><span class="ck ${st}"><svg viewBox="0 0 24 24" aria-hidden="true">${I[STAGE_ICONS[i]]}</svg></span>
      <span class="vck-name">${STAGES[i]}</span><span class="vck-state">${STAGE_WORD[st]}</span></li>`).join("")}</ol>`;
}

export const VERDICT = {
  captured: { cls: "is-ok", icon: "checkCircle", head: "Paid with {rail}" },
  awaiting_approval: { cls: "is-wait", icon: "clock", head: "Allowed. Approve with {rail} to pay" },
  step_up_required: { cls: "is-wait", icon: "clock", head: "Above your approval threshold" },
  duplicate: { cls: "is-wait", icon: "clock", head: "Already submitted, not charged again" },
  denied: { cls: "is-denied", icon: "xCircle", head: "Blocked by your mandate" },
  error: { cls: "is-denied", icon: "alert", head: "The payment didn't go through" },
};

export function verdictHTML(r, { productId, name, quantity } = {}) {
  const v = VERDICT[r.status] || VERDICT.error;
  const title = r.product || name || productId;
  const canApprove = r.approve_url && (r.status === "awaiting_approval" || r.status === "step_up_required");
  const action = canApprove
    ? `<a class="btn btn-paypal btn-sm" href="${esc(r.approve_url)}" data-approve="${esc(r.order_id || "")}">Review and approve</a>`
    : r.status === "captured" && r.order_id
      ? `<button class="link" data-open-order="${esc(r.order_id)}">View receipt</button>`
      : r.status === "denied" ? `<span class="verdict-note">No money moved</span>` : "";
  const said = r.status === "denied" ? plainReasons({ ...r, product_id: productId, quantity }, constraintsOf(state.mandateId)) : r.status === "error" ? r.reasons || [] : [];
  const reasons = said.length ? `<ul class="verdict-reasons">${said.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : "";
  return `<div class="verdict ${v.cls}">
    <div class="verdict-main">${art(productId)}
      <div><p class="verdict-name">${esc(title)}</p><p class="verdict-qty meta">${meta(`Qty ${esc(quantity || 1)}`, esc(merchantOf(productId) || ""))}</p></div>
      ${r.amount ? `<span class="verdict-amount">${money(r.amount)}</span>` : ""}</div>
    ${checksHTML(r)}
    <div class="verdict-bar"><span class="verdict-headline">${icon(v.icon)}${v.head.replace("{rail}", r.rail === "card" ? "card" : railLabel(r.rail))}</span>${action}</div>
    ${reasons}</div>`;
}
