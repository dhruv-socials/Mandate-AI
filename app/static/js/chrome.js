// Navigation, badges and the environment note.

import { $, $$, REDUCED, state } from "./core.js";
import { NAV, VIEWS, icon } from "./icons.js";
import { pendingOrders } from "./data.js";
import { esc } from "./format.js";

// ------------------------------------------------------------------ chrome: nav, badges, environment
// The links are drawn once and then only updated, so a focused link keeps its focus.
export function renderNav() {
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
  if (VIEWS[state.view]) document.title = `${count ? `(${count}) ` : ""}${VIEWS[state.view][0]} · ${state.config?.store?.name || "Mandate"} · Mandate`;
  const bell = $("#bell-count");
  bell.hidden = !count;
  bell.textContent = count;
  $("#bell").setAttribute("aria-label", count ? `${count} approvals waiting` : "Approvals");
  slidePill($("#nav-pill"), $("#nav a.is-active"));
}

// Moves a .slide-pill under the selected item. The first placement (and every one under
// reduced motion) is instant; after that the CSS transition makes it slide.
export function slidePill(pill, target) {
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
export const placeSegThumb = () => slidePill($("#seg-thumb"), $(".seg.is-active"));
export const placePills = () => { slidePill($("#nav-pill"), $("#nav a.is-active")); placeSegThumb(); };

export function renderEnv() {
  const c = state.config;
  const rails = c.rails || [];
  const live = rails.filter((r) => r.mode !== "mock");
  const offered = rails.filter((r) => r.currencies.includes(c.currency));
  const testing = live.length ? `${live.map((r) => `${r.label} ${r.mode}`).join(", ")}` : "";
  const pill = $("#mode-pill");
  pill.hidden = false;
  pill.className = `pill ${live.length ? "is-live" : ""}`;
  pill.innerHTML = `<i></i>${live.length ? esc(testing) : "Offline demo"}`;
  pill.title = live.length ? `Payments go through ${testing}` : "Payments are simulated locally; no money moves";
  const here = c.store || {};
  const others = (c.stores || []).filter((st) => st.code !== here.code);
  const sw = $("#store-switch");
  sw.hidden = !(c.stores || []).length;
  sw.innerHTML = (c.stores || []).map((st) => `<a class="seg" href="${esc(st.url)}"${st.code === here.code ? ' aria-current="page"' : ""}>${esc(st.short)}</a>`).join("");
  $("#env-card").innerHTML = `<p>You're in the <b>${esc(here.name || "store")}</b>, paying in ${esc({ USD: "dollars", INR: "rupees" }[c.currency] || c.currency)}.${others.map((st) => ` <a class="link" href="${esc(st.url)}">Switch to the ${esc(st.name)}</a>.`).join("")}
    <b>${live.length ? esc(testing) : "Offline demo"}.</b> ${live.length ? "Real test checkout." : "Checkout is simulated; no money moves."}
    Pays with: ${esc(offered.map((r) => r.label).join(", ") || "nothing for this currency")}. Agent: ${c.agent_ready ? "live model" : "demo runs"}. Saved wallet: ${c.vault_enabled ? "on" : "off"}.</p>
    <p>Every purchase is checked against your signed mandate before any money moves.</p>`;
}
