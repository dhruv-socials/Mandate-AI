/* Card finishes. The indigo "Vault" card is the house finish; the others are drawn live in
   code from art-history recipes (ink wash, gold leaf, cut paper, pointillism, Bauhaus), each
   with its own small motion. The art is seeded from the mandate id, so no two cards match.
   The chosen finish is kept in this browser (localStorage); nothing goes to the server. */
(() => {
  const REDUCED = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const KEY = "mandate.cardFinish";
  const FINISHES = [
    { id: "vault", name: "Vault", light: false },
    { id: "ink", name: "Ink", light: true },
    { id: "gilded", name: "Gilded", light: true },
    { id: "cutpaper", name: "Cut paper", light: false },
    { id: "pointillist", name: "Pointillist", light: false },
    { id: "bauhaus", name: "Bauhaus", light: true },
  ];
  const known = (f) => FINISHES.some((x) => x.id === f);
  // One finish for all of this profile's cards (the art still differs per mandate, by its id).
  const get = () => { try { const v = localStorage.getItem(KEY); return known(v) ? v : "vault"; } catch { return "vault"; } };
  const set = (f) => { try { if (known(f)) localStorage.setItem(KEY, f); } catch { /* private mode */ } };
  // the profile's "Animate card art" preference
  const animated = () => { try { return JSON.parse(localStorage.getItem("mandate.profile") || "{}").motion !== false; } catch { return true; } };
  const isLight = (f) => !!FINISHES.find((x) => x.id === f)?.light;

  // ---------------------------------------------------------------- seeded helpers
  function seedOf(str) { let h = 2166136261; for (const ch of String(str)) { h ^= ch.charCodeAt(0); h = Math.imul(h, 16777619); } return h >>> 0; }
  function rng(seed) {
    let a = seed || 1;
    return () => { a = (a + 0x6D2B79F5) | 0; let t = Math.imul(a ^ (a >>> 15), 1 | a); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  }
  function noise2(seed) {
    const R = rng(seed), P = new Float32Array(1024);
    for (let i = 0; i < 1024; i++) P[i] = R();
    const h = (x, y) => P[(Math.imul(x, 73856093) ^ Math.imul(y, 19349663)) & 1023];
    return (x, y) => {
      const xi = Math.floor(x), yi = Math.floor(y), xf = x - xi, yf = y - yi;
      const u = xf * xf * (3 - 2 * xf), v = yf * yf * (3 - 2 * yf);
      const a = h(xi, yi), b = h(xi + 1, yi), c = h(xi, yi + 1), d = h(xi + 1, yi + 1);
      return a + (b - a) * u + (c - a) * v + (a - b - c + d) * u * v;
    };
  }
  const fbm = (N, x, y, oct = 4) => { let s = 0, amp = 0.5, f = 1, n = 0; for (let i = 0; i < oct; i++) { s += amp * N(x * f, y * f); n += amp; amp *= 0.5; f *= 2; } return s / n; };
  const clamp = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v));
  const ss = (a, b, x) => { const t = clamp((x - a) / (b - a)); return t * t * (3 - 2 * t); };
  const lerp = (a, b, t) => a + (b - a) * t;
  const hasFilter = (() => { try { return "filter" in document.createElement("canvas").getContext("2d"); } catch { return false; } })();

  // A low-resolution field painted per pixel, then scaled up (cheap paper and leaf textures).
  function field(ctx, w, h, step, fn) {
    const cw = Math.max(1, Math.ceil(w / step)), ch = Math.max(1, Math.ceil(h / step));
    const c = document.createElement("canvas"); c.width = cw; c.height = ch;
    const g = c.getContext("2d"), img = g.createImageData(cw, ch), d = img.data;
    for (let y = 0; y < ch; y++) for (let x = 0; x < cw; x++) {
      const [r, gg, b, a = 255] = fn(x * step, y * step), i = (y * cw + x) * 4;
      d[i] = r; d[i + 1] = gg; d[i + 2] = b; d[i + 3] = a;
    }
    g.putImageData(img, 0, 0);
    ctx.save(); ctx.imageSmoothingEnabled = true; ctx.drawImage(c, 0, 0, w, h); ctx.restore();
  }

  // The ink brush (recipe 17): a wet core ribbon, then bristles as continuous lines that break
  // where the brush runs dry, so the paper shows through ("flying white").
  function brush(ctx, pts, { w = 10, tone = 0.85, dry = 0.5, reveal = 1, seed = 1, ink = "16,14,12" }) {
    const N = noise2(seed), sm = [];
    for (let i = 0; i < pts.length - 1; i++) {
      const [x0, y0] = pts[i], [x1, y1] = pts[i + 1], L = Math.hypot(x1 - x0, y1 - y0), n = Math.max(1, Math.round(L / 3));
      for (let k = 0; k < n; k++) sm.push([lerp(x0, x1, k / n), lerp(y0, y1, k / n)]);
    }
    sm.push(pts[pts.length - 1]);
    const last = Math.max(2, Math.floor(sm.length * clamp(reveal)));
    if (last < 2) return;
    const prof = (q) => ss(0, 0.12, q) * (1 - 0.7 * ss(0.82, 1, q)) * (0.85 + 0.15 * N(q * 9, 3.1));
    const norm = (i) => { const a = sm[Math.max(0, i - 1)], b = sm[Math.min(sm.length - 1, i + 1)]; const dx = b[0] - a[0], dy = b[1] - a[1], l = Math.hypot(dx, dy) || 1; return [-dy / l, dx / l]; };
    const L = [], Rr = [];
    for (let i = 0; i < last; i++) {
      const q = i / (sm.length - 1), [nx, ny] = norm(i), hw = 0.5 * w * prof(q) * (1 - 0.85 * dry * q ** 0.8);
      L.push([sm[i][0] + nx * hw, sm[i][1] + ny * hw]); Rr.push([sm[i][0] - nx * hw, sm[i][1] - ny * hw]);
    }
    ctx.fillStyle = `rgba(${ink},${tone * 0.72})`;
    ctx.beginPath(); L.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
    for (let i = Rr.length - 1; i >= 0; i--) ctx.lineTo(Rr[i][0], Rr[i][1]);
    ctx.closePath(); ctx.fill();
    const nb = Math.max(4, Math.round(w / 1.6));
    ctx.strokeStyle = `rgba(${ink},${tone * 0.55})`; ctx.lineWidth = Math.max(0.8, w / nb * 0.9); ctx.lineCap = "butt";
    ctx.beginPath();
    for (let b = 0; b < nb; b++) {
      const off = (b / (nb - 1) - 0.5) * 0.95;
      let down = false;
      for (let i = 0; i < last; i++) {
        const q = i / (sm.length - 1), [nx, ny] = norm(i), p = prof(q);
        const gap = N(i * 0.19 * 1.9, b * 0.9) < dry * q ** 1.2 * 0.95 + 0.05;
        const x = sm[i][0] + nx * off * w * p, y = sm[i][1] + ny * off * w * p;
        if (gap) { down = false; continue; }
        if (!down) { ctx.moveTo(x, y); down = true; } else ctx.lineTo(x, y);
      }
    }
    ctx.stroke();
  }

  // A cut-paper outline (recipe 30): sample every ~12px with a small seeded jitter, straight cuts between.
  function cutPath(path, pts, R, j = 1.8) {
    pts.forEach(([x, y], i) => { const px = x + (R() - 0.5) * 2 * j, py = y + (R() - 0.5) * 2 * j; i ? path.lineTo(px, py) : path.moveTo(px, py); });
    path.closePath();
  }
  function capsule(cx, cy, len, wid, ang, R) {
    const pts = [], r = wid / 2, ca = Math.cos(ang), sa = Math.sin(ang);
    const P = (u, v) => [cx + ca * u - sa * v, cy + sa * u + ca * v];
    for (let u = 0; u <= len; u += 12) pts.push(P(u, -r));
    for (let a = -Math.PI / 2; a <= Math.PI / 2; a += 0.45) pts.push(P(len + Math.cos(a) * r, Math.sin(a) * r));
    for (let u = len; u >= 0; u -= 12) pts.push(P(u, r));
    const p = new Path2D(); cutPath(p, pts, R, 1.4); return p;
  }

  // ---------------------------------------------------------------- the finishes
  const P = {};

  // Vault: the house card's own material, for the picker thumbnail only (the real card uses its SVG).
  P.vault = {
    base(ctx, w, h) {
      const g = ctx.createRadialGradient(w, 0, 0, w, 0, Math.hypot(w, h) * 1.1);
      g.addColorStop(0, "#3C3194"); g.addColorStop(0.55, "#231C5C"); g.addColorStop(1, "#1A1547");
      ctx.fillStyle = g; ctx.fillRect(0, 0, w, h);
      ctx.strokeStyle = "rgba(255,255,255,.12)"; ctx.lineWidth = 0.6;
      const cx = w * 0.82, cy = h * 0.1, s = h / 2.2;
      for (let k = 0; k < 18; k++) { ctx.beginPath(); ctx.ellipse(cx, cy, s, s * 0.35, (k * 10 * Math.PI) / 180, 0, Math.PI * 2); ctx.stroke(); }
    },
  };

  // Ink (recipe 17): rice paper, a red sun, ink-wash hills, a bamboo branch written in
  // with a dry brush, mist drifting over the hills, and a red seal.
  P.ink = {
    base(ctx, w, h, R, N) {
      field(ctx, w, h, 3, (x, y) => { const v = (fbm(N, x * 0.02, y * 0.02, 3) - 0.5) * 18; return [239 + v, 230 + v, 208 + v * 0.8]; });
      for (let i = 0, n = Math.round((w * h) / 160); i < n; i++) {
        const x = R() * w, y = R() * h, a = R() * Math.PI, l = 4 + R() * 12, dark = R() < 0.5;
        ctx.strokeStyle = dark ? `rgba(120,90,50,${0.04 + R() * 0.08})` : `rgba(255,251,238,${0.12 + R() * 0.15})`;
        ctx.lineWidth = 0.6; ctx.beginPath(); ctx.arc(x, y, l, a, a + 0.5); ctx.stroke();
      }
      const vg = ctx.createRadialGradient(w / 2, h / 2, Math.min(w, h) * 0.35, w / 2, h / 2, Math.hypot(w, h) * 0.62);
      vg.addColorStop(0, "rgba(90,70,40,0)"); vg.addColorStop(1, "rgba(90,70,40,.2)");
      ctx.fillStyle = vg; ctx.fillRect(0, 0, w, h);
      ctx.save(); ctx.globalCompositeOperation = "multiply";
      ctx.fillStyle = "rgba(216,85,63,.82)"; ctx.beginPath(); ctx.arc(w * 0.74, h * 0.24, h * 0.1, 0, Math.PI * 2); ctx.fill();
      [[0.06, 0.0, h * 0.62], [0.1, 0.6, h * 0.74]].forEach(([a, ph, base], k) => {
        if (hasFilter) ctx.filter = `blur(${6 - k * 2}px)`;
        ctx.fillStyle = `rgba(16,14,12,${a})`; ctx.beginPath(); ctx.moveTo(w * 0.42, h);
        for (let x = w * 0.42; x <= w + 10; x += 8) { const t = (x - w * 0.42) / (w * 0.58), env = ss(0, 0.35, t); ctx.lineTo(x, h - env * (h - base + Math.sin(t * Math.PI) * h * 0.14 + fbm(N, x * 0.012 + ph * 9, k * 7, 3) * h * 0.18)); }
        ctx.lineTo(w + 10, h); ctx.closePath(); ctx.fill();
      });
      ctx.filter = "none"; ctx.restore();
    },
    frame(ctx, w, h, t, S) {
      const lt = clamp(t / 1.3);
      ctx.save();
      if (hasFilter) ctx.filter = "blur(10px)";
      for (let i = 0; i < 3; i++) {
        const span = w * 0.7 + 300, x = ((t * (14 + i * 6) + i * 260) % span) - 150 + w * 0.35;
        ctx.fillStyle = "rgba(239,230,208,.55)"; ctx.beginPath(); ctx.ellipse(x, h * (0.42 + i * 0.05), 120, 12, 0, 0, Math.PI * 2); ctx.fill();
      }
      ctx.restore();
      const stem = [[w + 6, h * 0.04], [w * 0.9, h * 0.12], [w * 0.8, h * 0.2], [w * 0.66, h * 0.31]];
      brush(ctx, stem, { w: 6, tone: 0.8, dry: 0.55, reveal: ss(0, 0.5, lt), seed: S.seed });
      S.leaves.forEach(([u, ang, len], k) => {
        const i = Math.min(stem.length - 2, Math.floor(u * 3)), f = u * 3 - i;
        const bx = lerp(stem[i][0], stem[i + 1][0], f), by = lerp(stem[i][1], stem[i + 1][1], f);
        const a = ang + (REDUCED ? 0 : Math.sin(2.9 * t + k) * 0.12 * (0.5 + u));
        brush(ctx, [[bx, by], [bx + Math.cos(a) * len * 0.5, by + Math.sin(a) * len * 0.5], [bx + Math.cos(a + 0.12) * len, by + Math.sin(a + 0.12) * len]],
          { w: 12, tone: 0.8, dry: 0.22, reveal: ss(0.35 + k * 0.03, 0.75 + k * 0.03, lt), seed: S.seed + k + 1 });
      });
      const sp = clamp((lt - 0.75) / 0.2), sc = 1 + 0.5 * (1 - sp), s = h * 0.075;
      if (sp > 0) {
        ctx.save(); ctx.translate(w * 0.92, Math.min(h * 0.3, 118)); ctx.scale(sc, sc); ctx.globalAlpha = sp; ctx.globalCompositeOperation = "multiply";
        ctx.fillStyle = "#c4281e"; ctx.beginPath(); ctx.roundRect(-s / 2, -s / 2, s, s, 3); ctx.fill();
        ctx.globalCompositeOperation = "source-over"; ctx.strokeStyle = "#f3e7cf"; ctx.lineWidth = s * 0.09; ctx.lineCap = "square";
        ctx.beginPath(); ctx.moveTo(-s * 0.26, s * 0.24); ctx.lineTo(-s * 0.26, -s * 0.24); ctx.lineTo(0, s * 0.04); ctx.lineTo(s * 0.26, -s * 0.24); ctx.lineTo(s * 0.26, s * 0.24); ctx.stroke();
        ctx.restore();
      }
    },
    init(S, R, w, h) { S.leaves = Array.from({ length: 9 }, (_, k) => [0.25 + (k / 9) * 0.7, Math.PI * (0.45 + R() * 0.45) + (k % 2 ? 0.5 : -0.2), h * (0.1 + R() * 0.05)]); },
  };

  // Gilded (recipe 18): hand-laid gold leaf with seams, spirals that turn, ringed roundels and
  // eyes, a column of black-and-white blocks, gold dust that twinkles, and a slanted gleam.
  P.gilded = {
    base(ctx, w, h, R, N) {
      const c0 = [150, 104, 30], c1 = [204, 158, 62], c2 = [246, 216, 128];
      field(ctx, w, h, 2, (x, y) => {
        const f = clamp(0.45 + fbm(N, x / 110, y / 110, 4) * 0.5 + (N(x / 70, y / 9) - 0.5) * 0.07, 0.42, 1);
        const t = f < 0.7 ? (f - 0.42) / 0.28 : (f - 0.7) / 0.3, a = f < 0.7 ? c0 : c1, b = f < 0.7 ? c1 : c2;
        return [lerp(a[0], b[0], t), lerp(a[1], b[1], t), lerp(a[2], b[2], t)];
      });
      ctx.strokeStyle = "rgba(110,70,10,.08)"; ctx.lineWidth = 1;
      for (let x = 56; x < w; x += 56) { ctx.beginPath(); ctx.moveTo(x + R() * 3, 0); ctx.lineTo(x + R() * 3, h); ctx.stroke(); }
      for (let y = 56; y < h; y += 56) { ctx.beginPath(); ctx.moveTo(0, y + R() * 3); ctx.lineTo(w, y + R() * 3); ctx.stroke(); }
      const colW = Math.max(30, w * 0.06), x0 = w - colW - 10;
      for (let y = -8; y < h; ) {
        const bh = 20 + R() * 34; ctx.fillStyle = R() < 0.5 ? "#17110a" : "#f3ead6";
        ctx.fillRect(x0, y, colW, bh - 4); ctx.strokeStyle = "rgba(246,216,128,.9)"; ctx.lineWidth = 1.5; ctx.strokeRect(x0, y, colW, bh - 4); y += bh;
      }
      const rings = [["#b3261e", "#f6efe2", "#2b4aa0"], ["#2b4aa0", "#e9c46a", "#b3261e"], ["#5b2a86", "#f6efe2", "#e9c46a"]];
      for (let i = 0; i < 15; i++) {
        const x = w * (0.58 + R() * 0.32), y = h * (0.04 + R() * 0.36), r = 5 + R() * 9;
        if (R() < 0.6) { rings[i % 3].forEach((c, k) => { ctx.fillStyle = c; ctx.beginPath(); ctx.arc(x, y, r * (1 - k * 0.3), 0, Math.PI * 2); ctx.fill(); }); }
        else {
          ctx.fillStyle = "#f6efe2"; ctx.beginPath(); ctx.ellipse(x, y, r * 1.3, r * 0.6, 0, 0, Math.PI * 2); ctx.fill();
          ctx.fillStyle = "#1e2c66"; ctx.beginPath(); ctx.arc(x, y, r * 0.45, 0, Math.PI * 2); ctx.fill();
        }
      }
      for (let i = 0, n = Math.round((w * h) / 120); i < n; i++) { ctx.fillStyle = R() < 0.5 ? "rgba(255,236,170,.5)" : "rgba(110,70,10,.25)"; ctx.fillRect(R() * w, R() * h, 1, 1); }
    },
    init(S, R, w, h) {
      S.spirals = Array.from({ length: 5 }, () => [w * (0.6 + R() * 0.28), h * (0.08 + R() * 0.32), 9 + R() * 8, (R() < 0.5 ? -1 : 1) * (0.6 + R())]);
      S.dust = Array.from({ length: 34 }, () => [w * (0.5 + R() * 0.45), R() * h * 0.5, 1 + R() * 1.6, R() * 6, 1.5 + R() * 2.5]);
    },
    frame(ctx, w, h, t, S) {
      S.spirals.forEach(([x, y, r, sp]) => {
        ctx.fillStyle = "#3b2208"; ctx.beginPath(); ctx.arc(x, y, r, 0, Math.PI * 2); ctx.fill();
        ctx.strokeStyle = "#e9c46a"; ctx.lineWidth = 1.4; ctx.beginPath();
        for (let a = 0; a < Math.PI * 6; a += 0.2) { const rr = (a / (Math.PI * 6)) * r * 0.9, aa = a + (REDUCED ? 0 : t * sp); ctx.lineTo(x + Math.cos(aa) * rr, y + Math.sin(aa) * rr); }
        ctx.stroke();
      });
      ctx.save(); ctx.globalCompositeOperation = "lighter";
      S.dust.forEach(([x, y, s, ph, spd]) => {
        const a = Math.sin(t * spd + ph); if (a < 0.55) return;
        const r = s * (0.6 + 1.1 * (a - 0.55) / 0.45) * 2.2; ctx.fillStyle = "rgba(255,240,190,.7)";
        ctx.beginPath(); ctx.moveTo(x, y - r); ctx.lineTo(x + r * 0.22, y - r * 0.22); ctx.lineTo(x + r, y); ctx.lineTo(x + r * 0.22, y + r * 0.22);
        ctx.lineTo(x, y + r); ctx.lineTo(x - r * 0.22, y + r * 0.22); ctx.lineTo(x - r, y); ctx.lineTo(x - r * 0.22, y - r * 0.22); ctx.closePath(); ctx.fill();
      });
      if (!REDUCED) {
        const cyc = 5.5, p = (t % cyc) / 1.4;
        if (p < 1) {
          const x = lerp(-0.4 * w, 1.4 * w, p);
          ctx.setTransform(ctx.getTransform().multiply(new DOMMatrix([1, 0, -0.45, 1, 0, 0])));
          const g = ctx.createLinearGradient(x - 120, 0, x + 120, 0);
          g.addColorStop(0, "rgba(255,240,200,0)"); g.addColorStop(0.5, "rgba(255,240,200,.24)"); g.addColorStop(1, "rgba(255,240,200,0)");
          ctx.fillStyle = g; ctx.fillRect(x - 120, 0, 240 + h, h);
        }
      }
      ctx.restore();
    },
  };

  // Cut paper (recipe 30): cobalt ground with gouache streaks, cut blocks in a second blue,
  // seaweed shapes cut with scissors and pinned (a soft paper shadow), and stars that turn.
  P.cutpaper = {
    base(ctx, w, h, R) {
      ctx.fillStyle = "#1d4fb8"; ctx.fillRect(0, 0, w, h);
      ctx.save(); ctx.shadowColor = "rgba(10,20,40,.28)"; ctx.shadowOffsetX = 4; ctx.shadowOffsetY = 5; ctx.shadowBlur = 4;
      ctx.fillStyle = "#2a63c9";
      [[0.6, -0.05, 0.24, 0.34], [0.84, 0.3, 0.2, 0.3]].forEach(([x, y, bw, bh]) => {
        const p = new Path2D(), X = w * x, Y = h * y, W = w * bw, H = h * bh, pts = [];
        for (let u = 0; u <= W; u += 16) pts.push([X + u, Y]);
        for (let v = 0; v <= H; v += 16) pts.push([X + W, Y + v]);
        for (let u = W; u >= 0; u -= 16) pts.push([X + u, Y + H]);
        for (let v = H; v >= 0; v -= 16) pts.push([X, Y + v]);
        cutPath(p, pts, R, 2.2); ctx.fill(p);
      });
      ctx.restore();
      ctx.save(); ctx.globalCompositeOperation = "overlay";
      for (let i = 0, n = Math.round((w * h) / 260); i < n; i++) {
        ctx.strokeStyle = R() < 0.5 ? `rgba(255,255,255,${0.04 + R() * 0.08})` : `rgba(0,0,0,${0.04 + R() * 0.08})`;
        ctx.lineWidth = 4 + R() * 14; const x = R() * w, y = R() * h, l = 40 + R() * 160;
        ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(x + l * Math.cos(-0.25), y + l * Math.sin(-0.25)); ctx.stroke();
      }
      ctx.restore();
    },
    init(S, R, w, h) {
      const weed = (rx, ry, height, width, lobes, color, k) => {
        const Rk = rng(S.seed + k * 97), path = new Path2D();
        path.addPath(capsule(0, 0, height, width * 0.34, -Math.PI / 2, Rk));
        for (let i = 0; i < lobes * 2; i++) {
          const u = (i + 1) / (lobes * 2 + 1), side = i % 2 ? 1 : -1;
          path.addPath(capsule(0, -height * u, width * (1 - 0.45 * u), width * (0.34 - 0.12 * u), -Math.PI / 2 + side * (1.05 - 0.55 * u), Rk));
        }
        return { rx, ry, path, color, ph: R() * 6 };
      };
      S.weeds = [
        weed(w * 0.79, h * 0.58, h * 0.48, h * 0.16, 3, "#f8f4e8", 1),
        weed(w * 0.62, h * 0.5, h * 0.26, h * 0.1, 2, "#e0432a", 2),
        weed(w * 0.94, h * 0.5, h * 0.3, h * 0.1, 2, "#f2cf3a", 3),
      ];
      S.stars = Array.from({ length: 5 }, (_, k) => {
        const x = w * (0.55 + R() * 0.4), y = h * (0.05 + R() * 0.5), r = 5 + R() * 6, p = new Path2D(), pts = [];
        for (let i = 0; i < 10; i++) { const a = (i / 10) * Math.PI * 2 - Math.PI / 2, rr = i % 2 ? r * 0.45 : r * (0.9 + R() * 0.3); pts.push([Math.cos(a) * rr, Math.sin(a) * rr]); }
        cutPath(p, pts, R, 0.6); return { x, y, p, k };
      });
    },
    frame(ctx, w, h, t, S) {
      ctx.save(); ctx.shadowColor = "rgba(10,20,40,.3)"; ctx.shadowOffsetX = 4; ctx.shadowOffsetY = 5; ctx.shadowBlur = 4;
      S.weeds.forEach((s) => {
        ctx.save(); ctx.translate(s.rx, s.ry);
        ctx.rotate(REDUCED ? 0 : Math.sin(2.2 * t + s.ph) * 0.09); ctx.scale(REDUCED ? 1 : 0.965 + 0.035 * Math.sin(1.6 * t + s.ph), 1);
        ctx.fillStyle = s.color; ctx.fill(s.path); ctx.restore();
      });
      S.stars.forEach((s) => {
        ctx.save(); ctx.translate(s.x, s.y); const sc = REDUCED ? 1 : 0.85 + 0.18 * Math.sin(5 * t + 1.9 * s.k);
        ctx.rotate(REDUCED ? 0 : t * 0.4 + s.k); ctx.scale(sc, sc); ctx.fillStyle = "#f2cf3a"; ctx.fill(s.p); ctx.restore();
      });
      ctx.restore();
    },
  };

  // Pointillist (recipe 29): a night river built only from equal dots of pure colour, mixed in
  // the eye from pairs; complementary dots; the water and the lamp glow shimmer a few times a second.
  const PAL = ["#1a2058", "#2a3a9a", "#3f6fd0", "#6aaee6", "#1f6a52", "#2f9a5a", "#f2cf3a", "#f08a2a", "#e0432a", "#7a4aa8", "#f8f4e8", "#b0cff0", "#f6c48a"].map((x) => [x, parseInt(x.slice(1, 3), 16), parseInt(x.slice(3, 5), 16), parseInt(x.slice(5, 7), 16)]);
  const COMP = { "#2a3a9a": "#f08a2a", "#3f6fd0": "#f08a2a", "#1a2058": "#f2cf3a", "#f08a2a": "#3f6fd0", "#f2cf3a": "#7a4aa8", "#1f6a52": "#e0432a" };
  P.pointillist = {
    base(ctx, w, h, R) {
      const g = ctx.createLinearGradient(0, 0, 0, h); g.addColorStop(0, "#1b2260"); g.addColorStop(1, "#1d3f5a");
      ctx.fillStyle = g; ctx.fillRect(0, 0, w, h);
    },
    init(S, R, w, h) {
      const N = noise2(S.seed), pitch = 8.5, row = pitch * 0.866, r = pitch * 0.42, dots = [];
      const lamp = [w * 0.8, h * 0.24];
      const target = (x, y) => {
        const v = y / h; let c = [lerp(26, 34, v), lerp(32, 46, v), lerp(88, 120, v)];
        const river = ss(0.3, 0.38, v) * (1 - ss(0.44, 0.52, v)) * ss(0.5, 0.75, x / w);
        c = c.map((ch, i) => lerp(ch, [63, 111, 208][i], river * 0.85));
        const d = Math.hypot(x - lamp[0], (y - lamp[1]) * 1.3) / (h * 0.34), glow = clamp(1 - d) ** 1.6;
        c = c.map((ch, i) => lerp(ch, [242, 196, 90][i], glow));
        return [c, river + glow * 0.8];
      };
      const nearest2 = ([r0, g0, b0]) => {
        let a = null, b = null;
        PAL.forEach((p) => { const d = (p[1] - r0) ** 2 + (p[2] - g0) ** 2 + (p[3] - b0) ** 2; if (!a || d < a.d) { b = a; a = { p, d }; } else if (!b || d < b.d) b = { p, d }; });
        return [a, b];
      };
      for (let y = 0, j = 0; y < h + row; y += row, j++) for (let x = (j % 2) * pitch / 2; x < w + pitch; x += pitch) {
        const px = x + (R() - 0.5) * 2.4, py = y + (R() - 0.5) * 2.4, dj = (R() - 0.5) * 16, [c, live] = target(px, py);
        const [a, b] = nearest2([c[0] + dj, c[1] + dj * 0.8, c[2] - dj * 0.6]);
        let col = R() < Math.sqrt(b.d) / (Math.sqrt(a.d) + Math.sqrt(b.d) + 1) ? a.p[0] : b.p[0];
        if (live > 0.25 && R() < 0.08 && COMP[col]) col = COMP[col];
        dots.push([px, py, col, live > 0.25 ? b.p[0] : null]);
      }
      S.dots = dots; S.r = r; S.N = N;
    },
    frame(ctx, w, h, t, S) {
      const tick = REDUCED ? 0 : Math.floor(t * 6), groups = new Map();
      S.dots.forEach(([x, y, col, alt], i) => {
        const c = alt && ((Math.imul(i + 1, 2654435761) ^ Math.imul(tick + 7, 40503)) >>> 0) % 100 < 9 ? alt : col;
        if (!groups.has(c)) groups.set(c, new Path2D());
        const p = groups.get(c); p.moveTo(x + S.r, y); p.arc(x, y, S.r, 0, Math.PI * 2);
      });
      groups.forEach((p, c) => { ctx.fillStyle = c; ctx.fill(p); });
      const g = ctx.createLinearGradient(0, 0, w * 0.75, 0); g.addColorStop(0, "rgba(14,18,52,.55)"); g.addColorStop(1, "rgba(14,18,52,.12)");
      ctx.fillStyle = g; ctx.fillRect(0, 0, w, h);
      const g2 = ctx.createLinearGradient(0, h * 0.5, 0, h); g2.addColorStop(0, "rgba(14,18,52,0)"); g2.addColorStop(1, "rgba(14,18,52,.45)");
      ctx.fillStyle = g2; ctx.fillRect(0, h * 0.5, w, h * 0.5);
    },
  };

  // Bauhaus (recipe 12): aged paper, a red circle printed with uneven ink, a blue square and a
  // yellow triangle, a black bar that swings like a gauge needle, and arcs that pulse outward.
  P.bauhaus = {
    base(ctx, w, h, R, N) {
      field(ctx, w, h, 3, (x, y) => { const v = (fbm(N, x / 60, y / 60, 4) - 0.5) * 22; return [235 + v, 227 + v, 207 + v * 0.8]; });
      const cx = w * 0.8, cy = h * 0.27, r = h * 0.24;
      ctx.strokeStyle = "rgba(22,21,20,.55)"; ctx.lineWidth = 1.5; ctx.beginPath(); ctx.moveTo(w * 0.46, -4); ctx.lineTo(w + 4, h * 0.66); ctx.stroke();
      ctx.fillStyle = "#2a58b4"; ctx.fillRect(w * 0.6, h * 0.3, h * 0.17, h * 0.17);
      ctx.save(); ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2); ctx.clip();
      ctx.fillStyle = "#d3262b"; ctx.fillRect(cx - r, cy - r, r * 2, r * 2);
      for (let i = 0; i < 260; i++) { ctx.fillStyle = `rgba(240,200,180,${R() * 0.12})`; ctx.beginPath(); ctx.arc(cx - r + R() * r * 2, cy - r + R() * r * 2, 2 + R() * 7, 0, Math.PI * 2); ctx.fill(); }
      ctx.restore();
      ctx.fillStyle = "#efc12f"; ctx.beginPath(); ctx.moveTo(w * 0.97, h * 0.42); ctx.lineTo(w * 0.97, h * 0.6); ctx.lineTo(w * 0.86, h * 0.6); ctx.closePath(); ctx.fill();
      for (let i = 0, n = Math.round(w * h * 0.004); i < n; i++) { ctx.fillStyle = `rgba(22,21,20,${R() * 0.3})`; ctx.fillRect(R() * w, R() * h, 1, 1); }
    },
    frame(ctx, w, h, t) {
      const cx = w * 0.8, cy = h * 0.27, r = h * 0.24;
      const deg = REDUCED ? 38 : 38 + 11 * Math.sin(t * 0.7);
      ctx.save(); ctx.translate(cx, cy); ctx.rotate((deg * Math.PI) / 180);
      ctx.fillStyle = "#161514"; ctx.fillRect(-r * 1.55, -h * 0.022, r * 2.2, h * 0.044);
      ctx.fillStyle = "#d3262b"; ctx.fillRect(r * 0.2, h * 0.04, r * 0.45, h * 0.02);
      ctx.restore();
      ctx.fillStyle = "#f2ecdf"; ctx.beginPath(); ctx.arc(cx, cy, h * 0.03, 0, Math.PI * 2); ctx.fill();
      ctx.strokeStyle = "#161514"; ctx.lineWidth = 3; ctx.stroke();
      ctx.lineWidth = 1.6;
      for (let i = 0; i < 4; i++) {
        const rr = r + 10 + i * 8 + (REDUCED ? 0 : Math.sin(3 * t - 0.7 * i) * 2), sweep = REDUCED ? 1 : 0.6 + 0.4 * ((Math.sin(t * 1.2 - i * 0.5) + 1) / 2);
        ctx.beginPath(); ctx.arc(cx, cy, rr, Math.PI * 0.62, Math.PI * (0.62 + 0.5 * sweep)); ctx.stroke();
      }
    },
  };

  // ---------------------------------------------------------------- mounting and the loop
  const live = new Set();
  function setup(canvas, finish, seedStr, still = false) {
    const p = P[finish]; if (!p) return null;
    return { canvas, p, finish, seed: seedOf(seedStr + finish), still, w: 0, h: 0, base: null, S: null, t0: performance.now(), visible: true };
  }
  function size(e) {
    const host = e.canvas.parentElement, r = host.getBoundingClientRect();
    const w = Math.round(r.width), h = Math.round(r.height);
    if (!w || !h || (w === e.w && h === e.h)) return !!e.base;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    e.w = w; e.h = h; e.dpr = dpr;
    e.canvas.width = w * dpr; e.canvas.height = h * dpr;
    const base = document.createElement("canvas"); base.width = w * dpr; base.height = h * dpr;
    const b = base.getContext("2d"); b.scale(dpr, dpr);
    const R = rng(e.seed);
    e.p.base(b, w, h, R, noise2(e.seed));
    e.S = { seed: e.seed }; e.p.init?.(e.S, rng(e.seed ^ 0x9e3779b9), w, h);
    e.base = base;
    return true;
  }
  function draw(e, now) {
    if (!size(e)) return;
    const ctx = e.canvas.getContext("2d");
    ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.clearRect(0, 0, e.canvas.width, e.canvas.height);
    ctx.drawImage(e.base, 0, 0);
    ctx.scale(e.dpr, e.dpr);
    const t = e.still || REDUCED || !animated() ? 9 : (now - e.t0) / 1000;
    e.p.frame?.(ctx, e.w, e.h, t, e.S);
  }
  const io = "IntersectionObserver" in window ? new IntersectionObserver((ents) => ents.forEach((en) => { const e = en.target.__finish; if (e) e.visible = en.isIntersecting; })) : null;
  let raf = 0, last = 0;
  function loop(now) {
    raf = 0;
    for (const e of live) if (!e.canvas.isConnected) { live.delete(e); io?.unobserve(e.canvas); }
    if (!live.size) return;
    if (now - last > 33) { last = now; for (const e of live) if (e.visible && !document.hidden) draw(e, now); }
    raf = requestAnimationFrame(loop);
  }
  function mount(root = document) {
    root.querySelectorAll?.("canvas.card-art:not([data-mounted]), canvas.finish-thumb:not([data-mounted])").forEach((c) => {
      c.dataset.mounted = "1";
      const host = c.closest("[data-finish]"), thumb = c.classList.contains("finish-thumb");
      const finish = thumb ? c.dataset.thumb : host?.dataset.finish, seed = (thumb ? c.dataset.seed : host?.dataset.seed) || "mandate";
      const e = setup(c, finish, seed, thumb);
      if (!e) return;
      c.__finish = e;
      if (thumb || REDUCED || !animated() || !P[finish].frame) { requestAnimationFrame(() => draw(e, performance.now())); return; }
      live.add(e); io?.observe(c);
      if (!raf) raf = requestAnimationFrame(loop);
    });
  }
  new MutationObserver(() => mount(document)).observe(document.documentElement, { childList: true, subtree: true });
  window.addEventListener("resize", () => { for (const e of live) e.w = 0; });

  window.CardFinish = { list: FINISHES, get, set, isLight, mount };
})();
