// Talking to the gateway, and the messages that report back.

import { $, REDUCED } from "./core.js";
import { I, icon } from "./icons.js";
import { esc } from "./format.js";

// ------------------------------------------------------------------ api, toast
// Paths are relative to the store's page (/us/ or /in/), so "/api/state" reaches that store's API.
export async function api(path, opts = {}) {
  const res = await fetch(path.replace(/^\//, ""), {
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
export const toastHold = { hover: false, held: false };
export function flip(host, mutate) {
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
export function syncToastHold() {
  const held = toastHold.hover || document.hidden;
  if (held === toastHold.held) return;
  toastHold.held = held;
  const host = $("#toasts");
  host.classList.toggle("is-paused", held);
  for (const el of host.children) el._toast?.[held ? "hold" : "run"]();
}
export function toast(msg, ok = true) {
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
