// The mandate card. Frozen: its markup must not change.

import { REDUCED } from "./core.js";
import { dateOf, esc, money, titleCase } from "./format.js";
import { frac } from "./motion.js";
import { profile } from "./profile.js";

// ------------------------------------------------------------------ the mandate card
export function guilloche() {
  const rings = [];
  for (let k = 0; k < 18; k++) rings.push(`<ellipse cx="220" cy="220" rx="210" ry="74" transform="rotate(${k * 10} 220 220)"/>`);
  for (let k = 0; k < 12; k++) rings.push(`<ellipse cx="220" cy="220" rx="130" ry="46" transform="rotate(${k * 15 + 5} 220 220)"/>`);
  return `<svg class="guilloche" viewBox="0 0 440 440" aria-hidden="true">${rings.join("")}</svg>`;
}

// A weekly or monthly budget says so wherever the amount left is shown.
export const PERIOD_WORD = { week: " this week", month: " this month" };
export const PERIOD_LABEL = { once: "One budget", week: "Every week", month: "Every month" };
export const resetDay = (ts) => new Date(ts).toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });

export function mcardHTML(m, { actions = true } = {}) {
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
export function cardHTML(m, opts) {
  const html = mcardHTML(m, opts);
  const f = window.CardFinish?.get() || "vault";
  // With animated card art on, every finish's status seal turns; Vault's rosette and light sweep move too.
  const anim = profile().motion && !REDUCED ? " is-animated" : "";
  if (f === "vault") return html.replace('<article class="mcard spotlight"', `<article class="mcard spotlight${anim}"`);
  return html
    .replace('<article class="mcard spotlight"', `<article class="mcard spotlight${anim} finish-${f}${CardFinish.isLight(f) ? " is-light" : ""}" data-finish="${f}" data-seed="${esc(m.id)}"`)
    .replace(guilloche(), `<canvas class="card-art" aria-hidden="true"></canvas>`);
}
