// Money, dates and text.

// ------------------------------------------------------------------ formatting
export const money = (v, cur = "USD") => new Intl.NumberFormat("en-US", { style: "currency", currency: cur }).format(Number(v || 0));
export const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
export const shortId = (s, head = 12, tail = 6) => (s && s.length > head + tail + 1 ? `${s.slice(0, head)}…${s.slice(-tail)}` : s || "");
export const titleCase = (s) => String(s || "").replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());
export const timeOf = (ts) => new Date(ts).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
// meta parts sit side by side with a gap between them (no separator glyph); parts are HTML already escaped
export const meta = (...parts) => parts.filter(Boolean).map((p) => `<span>${p}</span>`).join("");
export const dateOf = (ts) => new Date(ts).toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" });
export function dayLabel(ts) {
  const d = new Date(ts), today = new Date();
  const start = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((start(today) - start(d)) / 864e5);
  if (diff === 0) return "Today";
  if (diff === 1) return "Yesterday";
  return d.toLocaleDateString([], { weekday: "long", day: "numeric", month: "short" });
}
export function stars(r) {
  if (!r) return "";
  const full = Math.round(r);
  const star = (on) => `<svg viewBox="0 0 24 24" aria-hidden="true" class="${on ? "on" : ""}"><path d="M12 3.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9l-5.2 2.7 1-5.8-4.3-4.1 5.9-.9z"/></svg>`;
  return `<span class="stars" role="img" aria-label="Rated ${r} out of 5">${Array.from({ length: 5 }, (_, i) => star(i < full)).join("")}<span aria-hidden="true">${r.toFixed(1)}</span></span>`;
}
