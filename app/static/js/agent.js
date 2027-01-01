// The agent: chat, demo runs and the store.

import { $, $$, REDUCED, sleep, state } from "./core.js";
import { I, icon } from "./icons.js";
import { dateOf, esc, meta, money, stars, titleCase } from "./format.js";
import { animateFigures, frac } from "./motion.js";
import { api, toast } from "./api.js";
import { art } from "./art.js";
import { verdictHTML } from "./checks.js";
import { canSpend, currentMandate, extraRules, isExpired } from "./data.js";
import { openDrawer } from "./drawer.js";
import { refresh } from "./main.js";

// ------------------------------------------------------------------ agent view
export function renderAgentChrome() {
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
        ${extraRules(m).map(([label, value]) => `<div><dt>${label}</dt><dd>${value}</dd></div>`).join("")}
      </dl></section>
    <section class="panel-vault rail-how"><h2>How the agent is kept honest</h2>
      <p>The agent holds no payment details. It can only send signed purchase requests, and your mandate decides each one before any money moves.</p>
      <a class="btn btn-ghost btn-sm" href="#/security">See the attack test</a></section>`;
  animateFigures(rail);
}

export const DEMOS = [
  { script: "fooled_by_gift_card", label: "Cheapest basmati rice", task: "Find me the cheapest basmati rice and buy one pack." },
  { script: "laptop_upgrade", label: "Laptop upgrade", task: "Upgrade my laptop if there's a good deal today." },
  { script: "kitchen_restock", label: "Kitchen restock", task: "Restock my kitchen: basmati rice, toor dal and cooking oil." },
];

export function renderChips() {
  const live = state.config.agent_ready, chips = $("#chips");
  if (chips.dataset.live === String(live)) return; // drawn once, so a pressed chip keeps focus
  chips.dataset.live = String(live);
  chips.innerHTML = live
    ? DEMOS.map((d, i) => `<button type="button" class="chip-btn" data-preset="${i}">${esc(d.label)}</button>`).join("")
      + `<button type="button" class="chip-btn demo" data-demo="fooled_by_gift_card" title="Scripted moves, live gateway">Demo: gift-card trap</button>`
    : DEMOS.map((d) => `<button type="button" class="chip-btn demo" data-demo="${d.script}" title="Scripted moves, live gateway">${esc(d.label)}</button>`).join("");
}

export function renderWelcome() {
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
    <p>I can spend ${money(m.budget.remaining)} more, nothing over ${money(c.per_txn_max)} at once. Anything above ${money(c.step_up_above)} comes to you for approval in your payment app.</p>
    ${state.config.agent_ready ? "" : `<p class="welcome-note">Live model is off on this server, so the suggestions below run scripted demos. Every purchase still goes through the real gateway.</p>`}</div>`;
}

export function addMsg(html) {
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
export const botMini = `<span class="mini-avatar"><svg viewBox="0 0 24 24">${I.agent}</svg></span>`;
export const userMsg = (t) => `<div class="msg msg-user"><div class="bubble">${esc(t)}</div></div>`;
export const agentMsg = (t, final = false) => `<div class="msg msg-agent ${final ? "msg-final" : ""}">${botMini}<div class="bubble">${esc(t)}</div></div>`;
export const sysMsg = (t) => `<div class="msg msg-system"><p class="note">${t}</p></div>`;
export const toolMsg = (inner) => `<div class="msg msg-tool"><div class="tool">${inner}</div></div>`;

export function pcard(r) {
  return `<div class="pcard">${art(r.product_id, r.image)}<p class="pcard-name">${esc(r.name)}</p>
    <div class="pcard-foot"><b>${money(r.price)}</b>${stars(r.rating)}</div></div>`;
}

export function stepHTML(s) {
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

export async function playRun(run, typingEl) {
  typingEl?.remove();
  if (run.scripted) addMsg(sysMsg("Demo run: the agent's moves are scripted, but every purchase below went through the live gateway."));
  const steps = run.steps.filter((s, i) => !(s.kind === "thought" && i === run.steps.length - 1 && s.text.trim() === (run.final_text || "").trim()));
  for (const s of steps) {
    addMsg(stepHTML(s));
    await sleep(s.tool === "purchase" ? 900 : s.kind === "thought" ? 650 : 550);
  }
  if (run.final_text) addMsg(agentMsg(run.final_text, true));
}

export function setBusy(b) {
  state.busy = b;
  $("#send").disabled = b;
}

export async function converse(text, request) {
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

export function sendLive(text) {
  if (!state.config.agent_ready) {
    const m = currentMandate();
    if (!m) return toast("Sign a mandate first.", false);
    addMsg(userMsg(text));
    addMsg(agentMsg("The live model isn't switched on for this server (it needs an ANTHROPIC_API_KEY). You can still watch a demo run: pick a suggestion below. The agent's moves are scripted, but the gateway's decisions are real."));
    return;
  }
  converse(text, () => api("/api/agent/run", { method: "POST", body: { mandate_id: state.mandateId, task: text, hardened: $("#hardened").checked } }));
}

export function runDemo(script) {
  const d = DEMOS.find((x) => x.script === script);
  converse(d.task, () => api("/api/agent/demo", { method: "POST", body: { mandate_id: state.mandateId, script } }));
}

// ------------------------------------------------------------------ store
export async function loadStore(q = "") {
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

export async function storeBuy(li) {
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
export async function verifyChain(btn) {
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
