// Profile: who you are and how the app looks.

import { $, state } from "./core.js";
import { icon } from "./icons.js";
import { esc, meta, titleCase } from "./format.js";
import { animateFigures } from "./motion.js";
import { toast } from "./api.js";
import { currentMandate, userKey } from "./data.js";
import { cardHTML } from "./card.js";
import { shortDid } from "./views.js";

// ------------------------------------------------------------------ profile
// A simple local profile: a display name, an avatar colour and how the card looks. It lives in
// this browser; accounts, sign-in and email come later (see the roadmap).
// Light, dark, or whatever the device uses. Kept in this browser; a script in the page head
// applies it before the first paint, so the page never flashes the wrong colours.
export const THEME_KEY = "mandate.theme";
export const THEMES = [["system", "System"], ["light", "Light"], ["dark", "Dark"]];
export const DARK_QUERY = window.matchMedia("(prefers-color-scheme: dark)");
export function themePref() {
  try { const v = localStorage.getItem(THEME_KEY); return THEMES.some(([k]) => k === v) ? v : "system"; } catch { return "system"; }
}
export function applyTheme(pref = themePref()) {
  document.documentElement.dataset.theme = pref === "dark" || (pref === "system" && DARK_QUERY.matches) ? "dark" : "light";
  syncThemeColor();
}
DARK_QUERY.addEventListener("change", () => applyTheme());
// The page's paper: lavender unless the person picks another on Profile. Each paper has a
// partner that dark mode uses (its name is the third field).
export const PAPER_KEY = "mandate.paper";
export const PAPERS = [["lavender", "Lavender", "Midnight"], ["white", "White", "Graphite"], ["ivory", "Ivory", "Espresso"], ["mist", "Mist", "Slate"], ["sage", "Sage", "Forest"]];
export function paperPref() {
  try { const v = localStorage.getItem(PAPER_KEY); return PAPERS.some(([k]) => k === v) ? v : "lavender"; } catch { return "lavender"; }
}
export function applyPaper(paper = paperPref()) { document.documentElement.dataset.scheme = paper; syncThemeColor(); }
// the browser's own bar takes the page's colour, passed as plain rgb (a canvas pixel), since
// not every browser reads oklch() in theme-color
export function syncThemeColor() {
  const meta = document.querySelector('meta[name="theme-color"]'), ctx = document.createElement("canvas").getContext("2d");
  if (!meta || !ctx) return;
  ctx.fillStyle = getComputedStyle(document.documentElement).backgroundColor; ctx.fillRect(0, 0, 1, 1);
  const [r, g, b] = ctx.getImageData(0, 0, 1, 1).data;
  meta.setAttribute("content", `rgb(${r}, ${g}, ${b})`);
}
syncThemeColor();

export const AVATAR_COLORS = [["indigo", "#2B2170"], ["graphite", "#2E3138"], ["emerald", "#0B6B4A"], ["ochre", "#9A5B0B"], ["crimson", "#A3243A"], ["teal", "#0E6170"]];
export const HEX = /^#[0-9a-f]{6}$/i;
export function profile() {
  let p = {};
  try { p = JSON.parse(localStorage.getItem("mandate.profile") || "{}"); } catch { /* private mode */ }
  const color = AVATAR_COLORS.some(([c]) => c === p.color) || HEX.test(p.color || "") ? p.color : "indigo";
  const photo = typeof p.photo === "string" && p.photo.startsWith("data:image/jpeg;base64,") ? p.photo : null;
  return { name: (p.name || "").trim() || "Demo shopper", color, photo, motion: p.motion !== false };
}
export function saveProfile(patch) {
  const p = { ...profile(), ...patch };
  try { localStorage.setItem("mandate.profile", JSON.stringify(p)); }
  catch { toast("Couldn't save your profile in this browser.", false); }
  renderAvatar();
  return p;
}
export const initialsOf = (name) => name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]).join("").toUpperCase() || "?";
export const colorOf = (c) => (HEX.test(c || "") ? c : AVATAR_COLORS.find(([k]) => k === c)?.[1] || "#2B2170");
// initials in whichever of ink or white reads better on the chosen colour
export function inkOn(hex) {
  const lin = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
  const [r, g, b] = [1, 3, 5].map((i) => lin(parseInt(hex.slice(i, i + 2), 16)));
  const L = 0.2126 * r + 0.7152 * g + 0.0722 * b;
  return (L + 0.05) / 0.05 > 1.05 / (L + 0.05) ? "#141322" : "#fff";
}
// draws an avatar: the photo if there is one, otherwise initials on the chosen colour
export function paintAvatar(el, p = profile()) {
  if (!el) return;
  const hex = colorOf(p.color);
  el.style.background = hex;
  el.style.color = inkOn(hex);
  el.classList.toggle("has-photo", !!p.photo);
  el.innerHTML = p.photo ? `<img src="${p.photo}" alt="">` : esc(initialsOf(p.name));
}
// a photo becomes a centred 256 px square JPEG, kept in the local profile
export async function photoFrom(file) {
  if (!file.type.startsWith("image/")) throw new Error("That file isn't an image. Choose a JPG, PNG or similar.");
  if (file.size > 20 * 1024 * 1024) throw new Error("That image is over 20 MB. Choose a smaller one.");
  const url = URL.createObjectURL(file);
  try {
    const img = await new Promise((ok, no) => { const i = new Image(); i.onload = () => ok(i); i.onerror = () => no(new Error("This browser can't read that image. Try a JPG or PNG.")); i.src = url; });
    const side = Math.min(img.naturalWidth, img.naturalHeight), c = document.createElement("canvas");
    c.width = c.height = 256;
    c.getContext("2d").drawImage(img, (img.naturalWidth - side) / 2, (img.naturalHeight - side) / 2, side, side, 0, 0, 256, 256);
    return c.toDataURL("image/jpeg", 0.85);
  } finally { URL.revokeObjectURL(url); }
}
export function renderAvatar() {
  const p = profile(), a = $("#avatar");
  if (!a) return;
  paintAvatar(a, p);
  a.classList.toggle("is-active", state.view === "profile");
  a.setAttribute("aria-label", `Your profile: ${p.name}`);
  if (state.view === "profile") a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
}

export function finishPickerHTML(m) {
  const cur = window.CardFinish?.get() || "vault";
  return `<div class="finish-list" role="radiogroup" aria-label="Card finish">${(window.CardFinish?.list || []).map((f) => `
      <label class="finish-opt"><input type="radio" name="card-finish" value="${f.id}" ${f.id === cur ? "checked" : ""}>
        <canvas class="finish-thumb" data-thumb="${f.id}" data-seed="${esc(m?.id || "mandate")}" aria-hidden="true"></canvas><span>${esc(f.name)}${f.id === "vault" ? " <em>Signature</em>" : ""}</span></label>`).join("")}
    </div>`;
}

export function renderProfile() {
  const el = $("#v-profile"), p = profile(), m = currentMandate();
  el.innerHTML = `<div class="profile-grid">
    <section class="profile-card-col" aria-labelledby="design-title">
      <div class="sec-head"><h2 id="design-title">Card design</h2></div>
      <div class="card-stage">${m ? cardHTML(m, { actions: false }) : `<div class="empty-state is-compact">${icon("mandates")}<h3>No card yet</h3><p>Sign a mandate to get your card.</p><button class="btn btn-primary" data-new-mandate>${icon("plus")}New mandate</button></div>`}</div>
      ${finishPickerHTML(m)}
      <p class="profile-note">Vault is the signature Mandate card. Your finish applies to all your mandate cards, and each is drawn from its mandate's id, so no two look the same.</p>
    </section>
    <aside class="profile-side">
      <div class="profile-id">
        <span class="avatar avatar-lg" aria-hidden="true"></span>
        <div><p class="profile-name">${esc(p.name)}</p><p class="profile-sub">${userKey() ? `Signs mandates with<span class="mono">${esc(shortDid(userKey()))}</span>` : "Your signing key is made when you sign your first mandate"}</p>
          <div class="photo-actions"><label class="btn btn-ghost btn-sm">${p.photo ? "Change photo" : "Upload photo"}<input type="file" name="photo" accept="image/*" class="sr-only"></label>
            ${p.photo ? `<button type="button" class="link" data-remove-photo>Remove photo</button>` : ""}</div></div>
      </div>
      <form class="form profile-form" id="profile-form" autocomplete="off">
        <div class="sec-head"><h2>Your details</h2><span class="profile-saved" id="profile-saved" role="status" aria-live="polite"></span></div>
        <label class="field">Display name<input name="name" maxlength="40" value="${esc(p.name)}" required></label>
        <fieldset class="field fieldset"><legend>Avatar colour</legend>
          <div class="swatches">${AVATAR_COLORS.map(([k, hex]) => `<label class="swatch"><input type="radio" name="color" value="${k}" ${k === p.color ? "checked" : ""}><span style="--c:${hex}"></span><b class="sr-only">${titleCase(k)}</b></label>`).join("")}
            <label class="swatch swatch-any ${HEX.test(p.color) ? "is-on" : ""}" title="Any colour"><input type="color" name="custom-color" value="${colorOf(p.color)}" aria-label="Pick any colour"><span style="--c:${colorOf(p.color)}"></span></label>
            <label class="hex-field"><span class="sr-only">Colour code</span><input name="hex" value="${colorOf(p.color).toUpperCase()}" maxlength="7" spellcheck="false" aria-label="Colour code, like #2B2170"></label></div>
        </fieldset>
        <div class="sec-head"><h2>Preferences</h2></div>
        <fieldset class="field fieldset"><legend>Appearance</legend>
          <div class="theme-pick">${THEMES.map(([k, label]) => `<label class="theme-opt"><input type="radio" name="theme" value="${k}" ${k === themePref() ? "checked" : ""}><span>${label}</span></label>`).join("")}</div>
          <small>System follows your device's light or dark setting. Your card looks the same in both.</small>
        </fieldset>
        <fieldset class="field fieldset"><legend>Paper</legend>
          <div class="paper-pick">${PAPERS.map(([k, label, dark]) => `<label class="paper-opt"><input type="radio" name="paper" value="${k}" ${k === paperPref() ? "checked" : ""} aria-label="${label}, with ${dark} in dark mode"><span><i class="paper-dot" style="--c: var(--paper-${k}); --d: var(--paper-${k}-dark)" aria-hidden="true"></i><span class="paper-name-light" aria-hidden="true">${label}</span><span class="paper-name-dark" aria-hidden="true">${dark}</span></span></label>`).join("")}</div>
          <small>Each paper comes with a dark partner, the other half of its dot, used in dark mode.</small>
        </fieldset>
        <label class="switch"><input type="checkbox" name="motion" ${p.motion ? "checked" : ""}><span class="switch-track" aria-hidden="true"></span><span><b>Animate card art</b><small>Finishes move gently while on screen. Off shows a still picture.</small></span></label>
      </form>
      ${state.config.private_sandbox ? `<section class="profile-sandbox" aria-labelledby="sandbox-title">
        <div class="sec-head"><h2 id="sandbox-title">Your private demo</h2></div>
        <p>Your mandates, purchases and signing key belong to this browser only. Nobody else sees them. Starting over gives you an empty demo; this one can't be reopened.</p>
        <button type="button" class="btn btn-ghost" data-reset-sandbox>Start over</button>
      </section>` : ""}
      <div class="profile-later"><b>Coming later</b><p>Sign-in, email, devices and your payment setup. For now your profile is kept in this browser and nothing is sent to the server.</p></div>
    </aside></div>`;
  paintAvatar($(".avatar-lg", el), p);
  animateFigures(el);
}
