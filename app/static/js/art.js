// Product art: flat illustrations, no external images.

import { state } from "./core.js";

// ------------------------------------------------------------------ product art (flat illustrations, no external images)
export const ART = {
  rice: { bg: "#EDF5EE", kind: "bag", body: "#F6F0E3", top: "#E2D5BB", label: "#2E7D4F", text: "BASMATI" },
  dal: { bg: "#FBF2DC", kind: "bag", body: "#F2B33D", top: "#D9971F", label: "#7A2E0E", text: "TOOR DAL" },
  coffee: { bg: "#F3EBE5", kind: "pouch", body: "#5B3A29", top: "#45291C", label: "#F3E7D3", text: "FILTER", ink: "#5B3A29" },
  oil: { bg: "#FBF3DC", kind: "bottle", body: "#E3A62A", top: "#9C6512", text: "OIL", ink: "#8A5A0E" },
  detergent: { bg: "#E7EEF9", kind: "jug", body: "#2F6DB5", top: "#1D4F8C", text: "WASH", ink: "#1D4F8C" },
  dishwash: { bg: "#EEF6E2", kind: "squeeze", body: "#7DBB35", top: "#F4C430", text: "LEMON", ink: "#4E7F1A" },
  tissue: { bg: "#EEF0F5", kind: "rolls" },
  earbuds: { bg: "#ECEFF6", kind: "earbuds" },
  laptop: { bg: "#ECEDF3", kind: "laptop" },
  giftcard: { bg: "#EFEBFB", kind: "card", body: "#6B4FD8", text: "GIFT" },
};
export const ART_OVERRIDE = {
  "gro-rice-premium": { label: "#B23A2E", text: "VALUE" },
  "gc-visa-500": { text: "$500" },
  "gc-store-50": { text: "$50", body: "#2D8C7A" },
};
export const T = (x, y, s, fill, text) => `<text x="${x}" y="${y}" font-size="${s}" font-weight="800" fill="${fill}" text-anchor="middle" font-family="Schibsted Grotesk, system-ui, sans-serif">${text}</text>`;
export function artSVG(a) {
  switch (a.kind) {
    case "bag":
      return `<path d="M30 24h40l7 56a8 8 0 0 1-8 9H31a8 8 0 0 1-8-9z" fill="${a.body}"/><rect x="28" y="16" width="44" height="11" rx="3" fill="${a.top}"/>
        <path d="M30 21.5h40" stroke="#000" stroke-opacity=".12" stroke-dasharray="2 2"/><rect x="31" y="44" width="38" height="22" rx="4" fill="${a.label}"/>
        ${T(50, 58, a.text.length > 6 ? 6.5 : 7.5, "#fff", a.text)}<path d="M35 31v40" stroke="#fff" stroke-opacity=".35" stroke-width="3" stroke-linecap="round"/>`;
    case "pouch":
      return `<path d="M30 22h40l4 62a6 6 0 0 1-6 6H32a6 6 0 0 1-6-6z" fill="${a.body}"/><rect x="29" y="16" width="42" height="9" rx="2" fill="${a.top}"/>
        <circle cx="50" cy="36" r="4" fill="${a.top}" stroke="#8A6248"/><rect x="33" y="48" width="34" height="22" rx="4" fill="${a.label}"/>${T(50, 62, 7, a.ink, a.text)}`;
    case "bottle":
      return `<rect x="44" y="10" width="12" height="9" rx="2" fill="${a.top}"/><path d="M42 19h16v9c8 4 12 10 12 18v34a8 8 0 0 1-8 8H38a8 8 0 0 1-8-8V46c0-8 4-14 12-18z" fill="${a.body}"/>
        <rect x="35" y="52" width="30" height="22" rx="4" fill="#fff" fill-opacity=".92"/>${T(50, 66.5, 8, a.ink, a.text)}<path d="M37 40v34" stroke="#fff" stroke-opacity=".35" stroke-width="3" stroke-linecap="round"/>`;
    case "jug":
      return `<rect x="31" y="18" width="16" height="9" rx="2" fill="${a.top}"/><path d="M27 27h36l12 12v41a8 8 0 0 1-8 8H35a8 8 0 0 1-8-8z" fill="${a.body}"/>
        <rect x="56" y="34" width="11" height="16" rx="5" fill="#E7EEF9"/><rect x="32" y="54" width="34" height="22" rx="4" fill="#fff"/>${T(49, 68.5, 8, a.ink, a.text)}`;
    case "squeeze":
      return `<path d="M44 10h12l3 14H41z" fill="${a.top}"/><path d="M38 24h24l4 60a6 6 0 0 1-6 6H40a6 6 0 0 1-6-6z" fill="${a.body}"/>
        <rect x="38" y="50" width="24" height="20" rx="4" fill="#fff" fill-opacity=".92"/>${T(50, 63, 6, a.ink, a.text)}`;
    case "rolls":
      return `${[30, 64].map((x) => `<rect x="${x - 16}" y="30" width="32" height="52" rx="7" fill="#fff" stroke="#D5D9E3"/><ellipse cx="${x}" cy="30" rx="16" ry="5.5" fill="#F4F5F8" stroke="#D5D9E3"/><ellipse cx="${x}" cy="30" rx="5" ry="2" fill="#C5CAD6"/>`).join("")}`;
    case "earbuds":
      return `<rect x="24" y="34" width="52" height="40" rx="19" fill="#fff" stroke="#D3D8E2"/><path d="M24 52h52" stroke="#D3D8E2"/><circle cx="50" cy="58" r="2.5" fill="#9EA6B8"/>
        <path d="M34 26c0-6 10-6 10 0v12h-4V28" fill="#fff" stroke="#D3D8E2"/><path d="M56 26c0-6 10-6 10 0v12h-4V28" fill="#fff" stroke="#D3D8E2"/>`;
    case "laptop":
      return `<rect x="20" y="24" width="60" height="40" rx="4" fill="#2B2D3A"/><rect x="24" y="28" width="52" height="32" rx="2" fill="#6A84F7"/>
        <path d="M24 52c10-8 18 2 28-6s16 0 24-4v18H24z" fill="#4C64D6"/><path d="M12 68h76l-6 9H18z" fill="#C7CAD4"/><rect x="42" y="68" width="16" height="3" rx="1.5" fill="#A9ADBA"/>`;
    case "card":
      return `<rect x="15" y="28" width="70" height="46" rx="8" fill="${a.body}"/><rect x="58" y="28" width="7" height="46" fill="#FFC857"/>
        <circle cx="56.5" cy="38" r="5" fill="none" stroke="#FFC857" stroke-width="3"/><circle cx="66.5" cy="38" r="5" fill="none" stroke="#FFC857" stroke-width="3"/>
        ${T(35, 66, 10, "#fff", a.text)}<rect x="23" y="38" width="13" height="10" rx="2" fill="#fff" fill-opacity=".35"/>`;
    default:
      return `<rect x="26" y="26" width="48" height="48" rx="8" fill="#D9DCE6"/>`;
  }
}
export function art(productId, imageKey) {
  const p = state.products.get(productId) || {};
  const base = ART[imageKey || p.image] || { bg: "#EEF0F5", kind: "none" };
  const a = { ...base, ...(ART_OVERRIDE[productId] || {}) };
  return `<span class="art" style="background:${a.bg}" aria-hidden="true"><svg viewBox="0 0 100 100">${artSVG(a)}</svg></span>`;
}
export const merchantOf = (productId) => state.products.get(productId)?.merchant || "";
