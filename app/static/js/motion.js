// Figures that count and meters that grow.

import { $$, REDUCED } from "./core.js";
import { money } from "./format.js";

// ------------------------------------------------------------------ motion: figures count up, meters grow
// Figures are rendered with their final value; this only animates the way there. Each one
// starts from the value last on screen under the same key (even mid-animation), so a
// refresh continues from there instead of restarting at zero. Meters carry a fraction in
// --w and are drawn with clip-path, so growing one never re-lays out the page.
export const shownFigure = new Map();
export const shownWidth = new Map();
export const FORMAT = { money: (v) => money(v), int: (v) => String(Math.round(v)) };
export const easeOut = (t) => 1 - (1 - t) ** 3;
export const frac = (part, whole) => (whole > 0 ? Math.min(1, Math.max(0, part / whole)) : 0).toFixed(4);

export function countUp(el, key, from, to, fmt) {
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

export function animateFigures(root) {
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
