/* STARLIGHT NOEL - Premium Christmas ASCII Pixel-Art Animation (JavaScript / Canvas port)
   Controls: F11 / F fullscreen | Q cycle quality | 1-4 select quality | B bloom | H HUD | R replay intro */
"use strict";
const W = 1920, H = 1080, CX = 800;
const backgroundMode = new URLSearchParams(location.search).get("mode") === "background";
const TREE_TOP = 170, TREE_BOT = 852, TRUNK_BOT = 906;
const STAR_POS = [CX, 126];
const BODIES = [[[1500, 400], 108], [[190, 165], 40]];
const BODY_STEPS = 30, TCW = 6, TCH = 10, PCW = 7, PCH = 11, PAD = 64;
const QUALITY = [
  { name: "Low",    snow: [140, 90, 30],   motes: 24, lights: 0.45, twinkle: 140, bloom: 0, spill: 0, vignette: false, meteors: false },
  { name: "Medium", snow: [320, 200, 60],  motes: 44, lights: 0.75, twinkle: 240, bloom: 1, spill: 1, vignette: true,  meteors: true },
  { name: "High",   snow: [700, 440, 140], motes: 80, lights: 1.0,  twinkle: 460, bloom: 2, spill: 2, vignette: true,  meteors: true },
  { name: "Ultra",  snow: [800, 520, 160], motes: 90, lights: 1.0,  twinkle: 600, bloom: 3, spill: 2, vignette: true,  meteors: true },
];
const FF = 'Consolas,"Lucida Console","Courier New","DejaVu Sans Mono",Menlo,"Liberation Mono",monospace';

// ------------------------------------------------------------------ helpers
const clamp = (v, a = 0, b = 1) => v < a ? a : v > b ? b : v;
const mix = (c1, c2, t) => { t = clamp(t); return [0, 1, 2].map(i => Math.trunc(c1[i] + (c2[i] - c1[i]) * t)); };
const shade = (c, k) => c.map(v => Math.max(0, Math.min(255, Math.trunc(v * k))));
const quant = c => c.map(v => Math.min(255, ((Math.trunc(v) >> 2) << 2) + 2));
const rgb = c => `rgb(${c[0]},${c[1]},${c[2]})`;
const pmod = (a, b) => ((a % b) + b) % b;
function interp(x, xs, ys) {
  if (x <= xs[0]) return ys[0];
  if (x >= xs[xs.length - 1]) return ys[ys.length - 1];
  let i = 1; while (xs[i] < x) i++;
  return ys[i - 1] + (ys[i] - ys[i - 1]) * (x - xs[i - 1]) / (xs[i] - xs[i - 1]);
}
function makeLut(stops, n = 256) {
  const pos = stops.map(s => s[0]), out = [];
  for (let i = 0; i < n; i++) { const x = i / (n - 1); out.push([0, 1, 2].map(c => Math.trunc(interp(x, pos, stops.map(s => s[1][c]))))); }
  return out;
}
function RNG(seed) {
  let a = seed >>> 0;
  const r = () => { a |= 0; a = a + 0x6D2B79F5 | 0; let t = Math.imul(a ^ a >>> 15, 1 | a); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; };
  r.u = (x, y) => x + (y - x) * r();
  r.c = s => s[Math.floor(r() * s.length)];
  r.w = (items, ws) => { let x = r() * ws.reduce((p, q) => p + q, 0); for (let i = 0; i < items.length; i++) { x -= ws[i]; if (x < 0) return items[i]; } return items[items.length - 1]; };
  return r;
}
const mk = (w, h) => { const c = document.createElement("canvas"); c.width = Math.max(1, Math.ceil(w)); c.height = Math.max(1, Math.ceil(h)); return c; };
const cx2 = c => c.getContext("2d");

// glyph atlas: monospace characters fitted to a cell width
const _fz = {}, _mc = cx2(mk(1, 1)), _gc = {};
function fsize(w, b) {
  const k = w + (b ? "b" : ""); if (_fz[k]) return _fz[k];
  let best = 6;
  for (let s = 6; s < 60; s++) { _mc.font = `${b ? "bold " : ""}${s}px ${FF}`; if (Math.round(_mc.measureText("M").width) <= w) best = s; else break; }
  return _fz[k] = best;
}
const G = {
  put(ctx, w, ch, col, x, y, b = false) {
    if (ch === " ") return;
    const q = quant(col);
    ctx.font = `${b ? "bold " : ""}${fsize(w, b)}px ${FF}`;
    ctx.fillStyle = rgb(q); ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.fillText(ch, x, y);
  },
  get(w, ch, col, b = false) {
    const key = [w, ch, col, b].join("|"); let s = _gc[key];
    if (!s) {
      const sz = fsize(w, b); s = mk(w, Math.ceil(sz * 1.25)); const x = cx2(s);
      x.font = `${b ? "bold " : ""}${sz}px ${FF}`; x.fillStyle = rgb(col); x.textAlign = "center"; x.textBaseline = "middle";
      x.fillText(ch, s.width / 2, s.height / 2); _gc[key] = s;
    }
    return s;
  },
};

// radial additive glow sprite (cached); lvl 0..15
const _GL = {};
function glow(col, r, lvl = 15, gain = 1.0, pw = 2.0) {
  const key = [col, r, lvl, gain, pw].join(); let s = _GL[key];
  if (!s) {
    const n = 2 * r; s = mk(n, n); const x = cx2(s), im = x.createImageData(n, n), d = im.data, m = (lvl + 1) / 16 * gain;
    for (let j = 0; j < n; j++) for (let i = 0; i < n; i++) {
      const dx = i - r + .5, dy = j - r + .5; let f = 1 - Math.sqrt(dx * dx + dy * dy) / r;
      f = f > 0 ? Math.pow(f, pw) * m : 0; const o = (j * n + i) * 4;
      d[o] = Math.min(255, f * col[0]); d[o + 1] = Math.min(255, f * col[1]); d[o + 2] = Math.min(255, f * col[2]); d[o + 3] = 255;
    }
    x.putImageData(im, 0, 0); _GL[key] = s;
  }
  return s;
}
function streak(col, len, th, gain) {
  const s = mk(len, th), x = cx2(s), im = x.createImageData(len, th), d = im.data;
  for (let j = 0; j < th; j++) for (let i = 0; i < len; i++) {
    const ax = Math.abs(i - len / 2 + .5) / (len / 2), ay = Math.abs(j - th / 2 + .5) / (th / 2);
    const f = Math.pow(Math.max(0, 1 - ax), 1.8) * Math.pow(Math.max(0, 1 - ay), 1.6) * gain, o = (j * len + i) * 4;
    d[o] = Math.min(255, f * col[0]); d[o + 1] = Math.min(255, f * col[1]); d[o + 2] = Math.min(255, f * col[2]); d[o + 3] = 255;
  }
  x.putImageData(im, 0, 0); return s;
}
function rot45(s) {
  const L = s.width, T = s.height, n = Math.ceil((L + T) * Math.SQRT1_2), c = mk(n, n), x = cx2(c);
  x.fillStyle = "#000"; x.fillRect(0, 0, n, n); x.translate(n / 2, n / 2); x.rotate(-Math.PI / 4); x.drawImage(s, -L / 2, -T / 2); return c;
}
function halo(s, col, div, gain) {          // soft coloured halo behind the non-transparent pixels
  const w = s.width, h = s.height, m = mk(w, h), mx = cx2(m);
  mx.drawImage(s, 0, 0); mx.globalCompositeOperation = "source-in"; mx.fillStyle = rgb(col); mx.fillRect(0, 0, w, h);
  const sm = mk(Math.max(2, Math.floor(w / div)), Math.max(2, Math.floor(h / div))), sx = cx2(sm);
  sx.imageSmoothingQuality = "high"; sx.drawImage(m, 0, 0, sm.width, sm.height);
  const big = mk(w, h), bx = cx2(big); bx.imageSmoothingQuality = "high";
  bx.globalAlpha = Math.min(1, gain); bx.drawImage(sm, 0, 0, w, h); bx.globalAlpha = 1; bx.drawImage(s, 0, 0);
  return big;
}

// ------------------------------------------------------------------ scene building
const S = {};
const GREEN = makeLut([[0, [8, 70, 30]], [.3, [14, 134, 50]], [.55, [30, 196, 70]], [.75, [72, 238, 100]], [.9, [150, 255, 140]], [1, [232, 255, 200]]]);
const RAMP = "=xX#%&@@";
const LIGHTS = [[255, 40, 45], [40, 255, 90], [60, 130, 255], [255, 214, 60], [190, 70, 255], [40, 232, 255]];
const ORN = [[[235, 35, 55], .38], [[245, 245, 255], .20], [[255, 196, 60], .20], [[60, 120, 255], .08], [[170, 70, 245], .07], [[40, 220, 240], .07]];
const nearBody = (x, y, pad) => BODIES.some(([p, r]) => (x - p[0]) ** 2 + (y - p[1]) ** 2 < (r + pad) ** 2);

function buildScene() {
  const rng = RNG(2026); S.nrng = RNG(4052);
  buildSky(rng); buildLayers(rng); buildTree(rng); buildPresents(rng); buildFx(rng);
}

function buildSky(rng) {
  const bg = mk(W, H), x = cx2(bg);
  const stops = [0, .5, .8, 1], cols = [[2, 3, 12], [4, 8, 26], [8, 18, 52], [8, 18, 52]];
  for (let y = 0; y < H; y++) {
    const v = y / (H - 1);
    x.fillStyle = rgb([0, 1, 2].map(k => Math.floor(interp(v, stops, cols.map(a => a[k]))))); x.fillRect(0, y, W, 1);
  }
  const tints = [[200, 215, 255], [255, 240, 215], [170, 195, 255]];
  for (let gy = 0; gy < 800; gy += 22) for (let gx = 0; gx < W; gx += 22) {
    if (rng() > 0.95 * Math.pow(1 - gy / 900, .7) + .04) continue;
    const px = gx + rng.u(2, 20), py = gy + rng.u(2, 20);
    if (nearBody(px, py, 14)) continue;
    const b = rng() ** 2, ch = b < .8 ? rng.c(".'`,") : "*", tint = rng.c(tints);
    G.put(x, 5, ch, shade(tint, .22 + .6 * b), px, py);
  }
  const cons = [
    [[[150, 250], [225, 228], [300, 236], [368, 270], [392, 332], [480, 346], [520, 280]], [[0, 1], [1, 2], [2, 3], [3, 0], [3, 4], [4, 5], [5, 6]]],
    [[[980, 112], [1028, 168], [1082, 124], [1136, 182], [1190, 130]], [[0, 1], [1, 2], [2, 3], [3, 4]]],
    [[[1210, 150], [1340, 165], [1255, 238], [1277, 243], [1299, 247], [1222, 336], [1344, 340]], [[0, 2], [1, 4], [2, 3], [3, 4], [2, 5], [4, 6]]],
    [[[300, 420], [350, 395], [392, 440], [340, 470]], [[0, 1], [1, 2], [2, 3], [3, 0]]],
  ];
  S.conNodes = [];
  for (const [pts, edges] of cons) {
    for (const [a, b] of edges) {
      const [x1, y1] = pts[a], [x2, y2] = pts[b], n = Math.trunc(Math.hypot(x2 - x1, y2 - y1) / 9);
      for (let k = 1; k < n; k++) G.put(x, 5, ".", [86, 112, 170], x1 + (x2 - x1) * k / n, y1 + (y2 - y1) * k / n);
    }
    S.conNodes.push(...pts);
  }
  buildBodies(rng);
  S.bg0 = bg;
  S.twinkle = [];
  for (const [px, py] of S.conNodes) S.twinkle.push([px, py, 7, "*", Math.floor(rng() * 4), rng.u(0, 6.28), rng.u(.5, 1.2), true]);
  for (let i = 0; i < 460; i++) {
    const y = 780 * rng() ** 1.5, px = rng.u(0, W);
    if (nearBody(px, y, 24)) continue;
    const big = rng() < .12;
    S.twinkle.push([px, y, big ? 7 : 5, big ? "*" : rng.c("+."), Math.floor(rng() * 4), rng.u(0, 6.28), rng.u(.4, 1.6), big]);
  }
  S.twCols = [[255, 255, 255], [190, 215, 255], [255, 232, 190], [255, 200, 225]];
}

function buildBodies(rng) {   // textured ASCII spheres, tint slowly cycles
  const stops = [[0, [226, 240, 255]], [.18, [70, 140, 235]], [.36, [72, 84, 218]], [.52, [226, 240, 255]], [.72, [246, 150, 72]], [.86, [255, 208, 150]], [1, [226, 240, 255]]];
  const tints = makeLut(stops, BODY_STEPS + 1).slice(0, BODY_STEPS), ramp = ".:-=+*#%@";
  S.bodies = [];
  [[[6, 9], 0, 28], [[5, 8], .55, 36]].forEach(([[cw, chh], phase, period], bi) => {
    const [pos, R] = BODIES[bi];
    const craters = Array.from({ length: 14 }, () => [rng.u(-.7, .7) * R, rng.u(-.7, .7) * R, rng.u(.07, .17) * R]);
    const cells = [];
    for (let cy = -R; cy <= R; cy += chh) for (let cx = -R; cx <= R; cx += cw) {
      const d = Math.hypot(cx, cy);
      if (d > R || (d > R * .93 && rng() < .4)) continue;
      const nx = cx / R, ny = cy / R, nz = Math.sqrt(Math.max(0, 1 - nx * nx - ny * ny));
      const L = clamp(-.5 * nx - .55 * ny + .66 * nz);
      let b = .28 + .78 * Math.pow(L, .8);
      b -= .20 * (.5 + .5 * Math.sin(cx * .06 + 1) * Math.sin(cy * .07 + 2));
      for (const [ox, oy, r] of craters) { const dd = Math.hypot(cx - ox, cy - oy); b *= dd < r ? (.7 + .3 * (dd / r) ** 2) : (dd < r + 4 ? 1.12 : 1); }
      b = clamp(b + rng.u(-.05, .05));
      cells.push([cx, cy, b, ramp[Math.trunc(b * 8.99)]]);
    }
    const surfs = tints.map(tint => {
      const sf = mk(2 * R + 24, 2 * R + 24), x = cx2(sf);
      for (const [cx, cy, b, ch] of cells) {
        let col = shade(tint, .55 + .6 * b); if (b > .85) col = mix(col, [255, 255, 255], (b - .85) * 2.2);
        x.fillStyle = rgb(shade(col, .42)); x.fillRect(R + 12 + cx - (cw >> 1), R + 12 + cy - (chh >> 1), cw, chh);
        G.put(x, cw, ch, col, R + 12 + cx, R + 12 + cy, true);
      }
      return sf;
    });
    S.bodies.push({ pos, r: R, surfs, tints, phase, period });
  });
}

function ridge(rng, base, amps, freqs) {
  const ph = amps.map(() => rng.u(0, 6.28));
  return x => {
    const k = .55 + .45 * clamp(Math.abs(x - CX) / 700); let y = 0;
    amps.forEach((a, i) => y += a * (.5 + .5 * Math.sin(x * freqs[i] + ph[i])));
    y += .22 * amps[0] * Math.abs(Math.sin(x * freqs[freqs.length - 1] * 2.3 + ph[0]));
    return base - y * k;
  };
}
function mountains(rng, y0, y1, base, amps, freqs, cw, chh, snowLvl, rock, haze) {
  const surf = mk(W + 2 * PAD, y1 - y0), x = cx2(surf), f = ridge(rng, base, amps, freqs);
  for (let ix = 0; ix <= Math.floor((W + 2 * PAD) / cw); ix++) {
    const px = ix * cw - PAD, yt = f(px), slope = f(px + cw * 2) - f(px - cw * 2), lit = clamp(.5 + slope * .05);
    const capd = Math.max(0, (base - yt) - snowLvl) * .7;
    for (let y = yt; y < y1; y += chh) {
      const d = y - yt, t2 = clamp(d / Math.max(1, y1 - yt)); let ch, col;
      if (d < capd) { ch = lit > .5 ? "#" : "%"; col = mix(haze, shade([220, 232, 255], .45 + .5 * lit), .6 - .45 * clamp(d / Math.max(1, capd))); }
      else {
        if (d < chh * 5) ch = slope > 0 ? "/" : "\\"; else ch = t2 > .25 ? rng.c(":.;'") : rng.c(":;|!");
        col = mix(shade(rock, .65 + .7 * lit), haze, t2 * 1.05);
      }
      G.put(x, Math.min(cw, 7), ch, col, px, y - y0 + chh / 2);
    }
  }
  return [surf, y0];
}
function forest(rng, cw, chh, baseFn, hmin, hmax, col, rim, gap, y0, y1, sep) {
  const surf = mk(W + 2 * PAD, y1 - y0), x = cx2(surf), xs = []; let px = -PAD + rng.u(0, 20);
  while (px < W + PAD) { xs.push(px); px += rng.u(sep[0], sep[1]); }
  for (const px of xs) {
    const dxc = Math.abs(px - CX); if (gap && dxc < gap) continue;
    const h = rng.u(hmin, hmax) * (.55 + .7 * clamp(dxc / 900)), base = baseFn(px);
    const rows = Math.max(5, Math.trunc(h / chh)), tiers = Math.max(3, Math.floor(rows / 4)), maxhw = Math.max(1.5, .23 * h / cw);
    for (let j = 0; j < rows; j++) {
      const frac = (j * tiers / rows) % 1, hw = (j / rows) * maxhw * (.72 + .28 * frac) + .4, y = base - (rows - j) * chh - y0, n = Math.trunc(hw);
      for (let i = -n; i <= n; i++) {
        const nd = i / (hw + .5);
        let c = nd > .35 ? mix(col, rim, clamp((nd - .35) * 1.3)) : shade(col, .8 + .4 * rng()), ch = rng.c("^A#%&");
        if (frac < .18 && Math.abs(nd) > .55 && rng() < .5) { ch = "."; c = [118, 142, 190]; }
        G.put(x, cw, ch, c, px + i * cw, y);
      }
    }
    for (let k = 0; k < 2; k++) G.put(x, cw, "|", [36, 24, 20], px, base - y0 - k * chh + 2);
  }
  return [surf, y0];
}
const groundY = x => 884 + 9 * Math.sin(x * .0041 + 1) + 5 * Math.sin(x * .012) - .000052 * (x - CX) ** 2;

function makeFog(rng, hf, col, amax) {
  const n = new Float32Array(W * hf), ks = [];
  for (let k = 1; k < 8; k++) ks.push([rng.u(.4, 1), rng.u(0, 6.28)]);
  let mn = 1e9, mxv = -1e9;
  for (let i = 0; i < W; i++) for (let j = 0; j < hf; j++) {
    let v = 0; const xx = i / W, yy = j / hf;
    for (let k = 1; k < 8; k++) v += ks[k - 1][0] / Math.pow(k, .6) * Math.sin(2 * Math.PI * k * xx + ks[k - 1][1] + 1.3 * yy * k);
    n[j * W + i] = v; if (v < mn) mn = v; if (v > mxv) mxv = v;
  }
  const s = mk(W, hf), x = cx2(s), im = x.createImageData(W, hf), d = im.data;
  for (let j = 0; j < hf; j++) {
    const env = Math.pow(Math.sin(Math.PI * j / hf), 1.6) * amax;
    for (let i = 0; i < W; i++) {
      const nn = (n[j * W + i] - mn) / (mxv - mn), a = clamp((nn - .25) * 1.5) * env, o = (j * W + i) * 4;
      d[o] = col[0]; d[o + 1] = col[1]; d[o + 2] = col[2]; d[o + 3] = Math.trunc(a);
    }
  }
  x.putImageData(im, 0, 0); return s;
}

function buildLayers(rng) {
  S.far = mountains(rng, 400, 780, 690, [125, 70, 30], [.0028, .0067, .0141], 5, 8, 400, [40, 60, 118], [16, 30, 70]);
  S.near = mountains(rng, 470, 860, 770, [110, 66, 32], [.0039, .0089, .0163], 7, 11, 400, [30, 50, 104], [14, 28, 66]);
  S.back = forest(rng, 7, 11, x => groundY(x) - 24, 120, 210, [20, 70, 150], [90, 160, 245], 0, 560, 900, [13, 28]);
  S.front = forest(rng, 9, 13, x => groundY(x) + 10, 150, 280, [12, 46, 112], [70, 135, 230], 330, 520, 940, [40, 84]);
  const gs = mk(W, H - 800), g = cx2(gs), ramp = ".:-=+*#%";
  for (let x = 0; x < W; x += 6) {
    const yt = groundY(x);
    for (let y = yt; y < H; y += 10) {
      const d = y - yt, lit = clamp(.55 + .16 * Math.sin(x * .007 + y * .01) + .08 * Math.sin(x * .019) - d / 330);
      let col = mix([16, 48, 136], [72, 152, 255], lit), ch = d < 7 ? "~" : ramp[Math.trunc(lit * 7.99)];
      if (rng() < .07) { ch = "*"; col = [170, 215, 255]; }
      G.put(g, 6, ch, col, x, y - 800);
    }
  }
  S.ground = [gs, 800];
  S.fogs = [makeFog(rng, 150, [50, 80, 150], 50), makeFog(rng, 130, [44, 74, 146], 56), makeFog(rng, 120, [90, 140, 230], 30)];
}

function buildTree(rng) {
  const ox = CX - 360, oy = 100, surf = mk(720, 830), sx = cx2(surf), deco = mk(720, 830), dx = cx2(deco);
  S.treeOrg = [ox, oy];
  const nrng = S.nrng, nzAll = Array.from({ length: 90 }, () => Array.from({ length: 123 }, () => nrng()));
  const ys = []; for (let y = TREE_TOP; y < TREE_BOT + TCH; y += TCH) ys.push(y);
  const R = ys.length, C = 123, xs = Array.from({ length: C }, (_, i) => CX + (i - 61) * TCW);
  const idx = (r, c) => r * C + c, N = R * C;
  const tier = new Int8Array(N).fill(-1), Sx = new Float32Array(N), Wd = new Float32Array(N).fill(1), YA = new Float32Array(N), EDGE = new Float32Array(N).fill(999);
  const spec = [[0, .24, 76], [.13, .38, 110], [.27, .52, 148], [.41, .66, 188], [.56, .80, 222], [.71, .93, 254], [.84, 1, 282]];
  const fac = [0, .20, .23, .26, .28, .29, .31], span = TREE_BOT - TREE_TOP;
  for (let r = 0; r < R; r++) for (let c = 0; c < C; c++) {
    const X = xs[c], Y = ys[r], k = idx(r, c);
    spec.forEach(([fa, fb, w1], i) => {
      const ya = TREE_TOP + fa * span, yb = TREE_TOP + fb * span, w0 = i === 0 ? 3 : fac[i] * spec[i - 1][2];
      const s = (Y - ya) / (yb - ya), w = w0 + (w1 - w0) * clamp(s), d = Math.abs(X - CX), droop = .12 * (yb - ya);
      const ylim = yb - droop * Math.pow(1 - Math.min(1, d / w1), 1.3) - 8 * Math.abs(Math.sin(d * .07 + i * 1.7));
      if (s >= 0 && d <= w && Y <= ylim) { tier[k] = i; Sx[k] = s; Wd[k] = w; YA[k] = ya; EDGE[k] = ylim - Y; }
    });
  }
  const m = (r, c) => r >= 0 && r < R && c >= 0 && c < C && tier[idx(r, c)] >= 0;
  const hwRows = ys.map((_, r) => { let mx = 0; for (let c = 0; c < C; c++) if (m(r, c)) mx = Math.max(mx, Math.abs(xs[c] - CX)); return mx; });
  S.halfw = y => interp(y, ys, hwRows);
  // trunk
  for (let y = TREE_BOT - 40; y < TRUNK_BOT; y += TCH) {
    const flare = Math.max(0, y - 870) * .35;
    for (let x = CX - 22 - flare; x < CX + 23 + flare; x += TCW) {
      const u = (x - CX) / 26, col = mix([58, 34, 20], [140, 92, 52], clamp(.45 + .35 * u + .2 * rng()));
      G.put(sx, TCW, rng.c("|IH!"), col, x - ox, y - oy, true);
    }
  }
  // foliage glyphs
  S.sparkles = [];
  for (let r = 0; r < R; r++) for (let c = 0; c < C; c++) {
    if (!m(r, c)) continue;
    const k = idx(r, c), X = xs[c], Y = ys[r], nz = nzAll[r][c], dxv = X - CX, U = dxv / Math.max(Wd[k], 1), s = Sx[k], e = EDGE[k];
    const br = .5 + .5 * Math.sin((Math.abs(dxv) - .85 * (Y - YA[k])) * .23 + nz * 1.2);
    let b = .50 + .22 * br + .16 * U + .14 * (1 - s) - .10 * s * s + .38 * Math.exp(-clamp(e, 0, 999) / 9) - .14 * (1 - Math.abs(U)) * s
      - .24 * Math.exp(-(((e - 24) / 9) ** 2)) + .05 * (1 - tier[k] / 6) + .25 * Math.exp(-(Y - TREE_TOP) / 70) + (nz - .5) * .10;
    b = clamp(b);
    const left = !m(r, c - 1), right = !m(r, c + 1), top = !m(r - 1, c), bottom = !m(r + 1, c);
    let ch;
    if (bottom && e < TCH * .9 && Math.abs(U) > .3) ch = rng.c("vVwW");
    else if (left) ch = "/";
    else if (right) ch = "\\";
    else if (top && tier[k] === 0) ch = "^";
    else if (br > .8 && b < .82 && rng() < .55) ch = dxv < 0 ? "/" : "\\";
    else ch = RAMP[Math.trunc(b * (RAMP.length - .01))];
    let col = GREEN[Math.trunc(b * 255)];
    if (e < TCH * 1.2 && Math.abs(U) > .55 && nz > .62) { col = mix(col, [225, 242, 255], .65); ch = "*"; }
    else if (nz > .988 && b > .5) { col = mix(col, [255, 210, 90], .8); S.sparkles.push([X, Y, rng.u(0, 6.28), rng.u(.5, 1.3)]); }
    sx.fillStyle = rgb(shade(col, .40)); sx.fillRect(Math.trunc(X - ox - TCW / 2), Math.trunc(Y - oy - TCH / 2), TCW, TCH);
    G.put(sx, TCW, ch, col, X - ox, Y - oy, true);
  }
  // gold garland
  for (const phase of [0, Math.PI]) for (const [x, y, cz] of strand(phase, .0185, .88, 5.5, 0, rng, 4)) {
    G.put(dx, 7, "o", mix([200, 140, 30], [255, 226, 120], cz), x - ox, y - oy, true);
    if (rng() < .12) G.put(dx, 7, "*", [255, 250, 210], x - ox, y - oy, true);
  }
  // lights (positions only; animated at runtime)
  S.lights = []; let li = 0;
  for (const [phase, fr] of [[0, .0262], [2.1, .0262], [4.2, .0262], [1, .031]])
    for (const [x, y] of strand(phase, fr, .80, 56, .3, rng, TREE_TOP + 34)) { S.lights.push([x, y, li % 6, rng.u(0, 6.28), rng.u(1.4, 2.6), rng()]); li++; }
  // ornaments
  S.ornaments = []; const sprites = {}, ocols = ORN.map(o => o[0]), ow = ORN.map(o => o[1]); let tries = 0;
  while (S.ornaments.length < 140 && tries < 9000) {
    tries++;
    const y = rng.u(TREE_TOP + 70, TREE_BOT - 34), hw = S.halfw(y) * .78 - 14; if (hw < 10) continue;
    const x = CX + rng.u(-hw, hw), big = y > 470 && rng() < .22, rad = big ? 30 : 22;
    if (S.ornaments.some(o => (x - o[0]) ** 2 + (y - o[1]) ** 2 < rad ** 2)) continue;
    S.ornaments.push([x, y, rng.w(ocols, ow), big, rng.u(0, 6.28)]);
  }
  for (const [x, y, col, big] of [...S.ornaments].sort((a, b) => a[1] - b[1])) {
    const key = col + "|" + big; if (!sprites[key]) sprites[key] = ornamentSprite(col, big ? 3.6 : 2.6, rng);
    const sp = sprites[key]; dx.drawImage(sp, Math.trunc(x - ox - (sp.width >> 1)), Math.trunc(y - oy - (sp.height >> 1)));
  }
  // snow mound at the foot
  for (let y = TRUNK_BOT - 30; y < TRUNK_BOT + 20; y += TCH) for (let x = CX - 190; x <= CX + 190; x += TCW) {
    const e = ((x - CX) / 180) ** 2 + ((y - (TRUNK_BOT + 4)) / 26) ** 2;
    if (e <= 1) {
      const lit = clamp(.95 - (y - (TRUNK_BOT - 26)) / 70 + .12 * rng());
      G.put(sx, TCW, e < .9 ? rng.c("~:.*") : "~", mix([70, 96, 160], [230, 242, 255], lit), x - ox, y - oy);
    }
  }
  S.tree = surf; S.deco = deco;
}
function strand(phase, freq, amp, spacing, jitter, rng, yFrom) {
  const pts = []; let acc = spacing * .5, nxt = spacing, px = null, py = null;
  for (let y = yFrom; y < TREE_BOT - 8; y += 1) {
    const ph = y * freq + phase, x = CX + S.halfw(y) * amp * Math.sin(ph), cz = Math.cos(ph);
    if (px !== null) acc += Math.hypot(x - px, y - py);
    px = x; py = y;
    if (acc >= nxt) { acc = 0; nxt = spacing * (1 - jitter / 2 + jitter * rng()); if (cz > .08) pts.push([x, y, cz]); }
  }
  return pts;
}
function ornamentSprite(color, rc) {
  const surf = mk(96, 104), x = cx2(surf), cx = 48, cy = 56, ramp = ".:+x#%@", ic = Math.trunc(rc) + 1, jc = Math.trunc(rc * .62) + 1;
  for (let j = -jc; j <= jc; j++) for (let i = -ic; i <= ic; i++) {
    const nx = i / rc, ny = j / (rc * .62), e = nx * nx + ny * ny; if (e > .93) continue;
    const nzv = Math.sqrt(Math.max(0, 1 - nx * nx - ny * ny * .8)), L = clamp(-.45 * nx - .55 * ny + .7 * nzv), bb = .22 + .78 * L;
    let col = shade(color, .35 + .85 * bb); if (ny > .5 && nx > 0) col = mix(col, color, .35);
    let ch = ramp[Math.trunc(bb * 6.99)]; if (L > .93) { ch = "*"; col = [255, 255, 255]; }
    G.put(x, TCW, ch, col, cx + i * TCW, cy + j * TCH, true);
  }
  G.put(x, TCW, "=", [255, 205, 80], cx, cy - jc * TCH - 6, true);
  return surf;
}

function makePresent(w, h, body, ribbon) {
  const D = 3, pad = 14, cols = w + D, oyr = 5;
  const surf = mk(cols * PCW + 2 * pad, (h + oyr) * PCH + 2 * pad), x = cx2(surf), ox = pad, oy = pad + oyr * PCH;
  const face = (i, j) => {
    if (j >= 0 && j < h && i >= 0 && i < w) return "F";
    if (j >= -D && j <= -1 && i >= -j && i <= w - 1 - j) return "T";
    const m = i - (w - 1); if (m >= 1 && m <= D && j >= -m && j <= h - 1 - m) return "S";
    return null;
  };
  const bw = .6, K = { F: .72, T: 1, S: .42 }, CH = { F: "=", T: "+", S: ":" };
  for (let j = -D; j < h; j++) for (let i = 0; i <= w + D; i++) {
    const f = face(i, j); if (!f) continue;
    let onRib;
    if (f === "T") { const t = -j; onRib = Math.abs(i - t - (w - 1) / 2) <= bw || t === 2; }
    else if (f === "F") onRib = Math.abs(i - (w - 1) / 2) <= bw;
    else onRib = (i - (w - 1)) === 2;
    const edge = [[1, 0], [-1, 0], [0, 1], [0, -1]].some(([di, dj]) => face(i + di, j + dj) !== f);
    const k = K[f], base = onRib ? ribbon : body; let col = shade(base, k), ch;
    if (edge) { col = shade(mix(base, [255, 255, 255], .22), k + .08); ch = "#"; }
    else if (onRib) { ch = "H"; col = shade(base, k); }
    else if (pmod(i * 3 + j * 5, 9) === 0) { ch = "*"; col = shade(mix(body, [255, 255, 255], .6), k); }
    else ch = CH[f];
    x.fillStyle = rgb(shade(col, .5)); x.fillRect(ox + i * PCW, oy + j * PCH, PCW, PCH);
    G.put(x, PCW, ch, col, ox + i * PCW + PCW / 2, oy + j * PCH + PCH / 2, true);
  }
  const ic = (w - 1) / 2 + 2, L = w < 9 ? 1 : 2, row = "(" + "@".repeat(L) + " " + "@".repeat(L) + ")";
  [...row].forEach((chx, n) => G.put(x, PCW, chx, shade(ribbon, 1.15), ox + (ic - row.length / 2 + n + .5) * PCW, oy + (-D - 1) * PCH + PCH / 2, true));
  [..."\\@/"].forEach((chx, n) => G.put(x, PCW, chx, shade(ribbon, 1.25), ox + (ic - 1.5 + n + .5) * PCW, oy + (-D) * PCH + PCH / 2 - 2, true));
  return halo(surf, ribbon, 7, .6);
}
function buildPresents() {
  const RED = [205, 32, 48], GOLD = [228, 172, 40], PUR = [126, 54, 196], BLUE = [44, 96, 216], SIL = [228, 236, 255], GL = [255, 214, 90];
  const spec = [[CX - 440, 926, 10, 7, RED, GL], [CX - 310, 952, 12, 8, RED, GL], [CX - 175, 978, 9, 6, GOLD, RED], [CX - 60, 994, 7, 5, PUR, GL],
    [CX + 75, 990, 8, 5, BLUE, SIL], [CX + 195, 964, 12, 8, RED, GL], [CX + 345, 946, 10, 7, GOLD, RED], [CX + 450, 924, 9, 6, RED, GL]];
  const ps = mk(W, 340), x = cx2(ps);
  for (const [px, yb, w, h, body, rib] of [...spec].sort((a, b) => a[1] - b[1])) {
    const sp = makePresent(w, h, body, rib); x.drawImage(sp, Math.trunc(px - (sp.width >> 1)), yb - sp.height - 760);
  }
  S.presents = [ps, 760];
}

function buildFx() {
  const R = 64, r = 26, pts = [];
  for (let k = 0; k < 10; k++) { const a = -Math.PI / 2 + k * Math.PI / 5, rad = k % 2 === 0 ? R : r; pts.push([rad * Math.cos(a), rad * Math.sin(a)]); }
  const inside = (px, py) => {
    let c = false;
    for (let i = 0; i < 10; i++) { const [x1, y1] = pts[i], [x2, y2] = pts[(i + 1) % 10]; if ((y1 > py) !== (y2 > py) && px < (x2 - x1) * (py - y1) / (y2 - y1) + x1) c = !c; }
    return c;
  };
  S.starCells = [];
  for (let yy = -R; yy <= R; yy += 8) for (let xx = -R; xx <= R; xx += 5) if (inside(xx, yy)) S.starCells.push([STAR_POS[0] + xx, STAR_POS[1] + yy + 6, Math.hypot(xx, yy) / R]);
  const rng8 = f => Array.from({ length: 8 }, (_, k) => f(k));
  S.streakH = rng8(k => streak([255, 226, 140], 460, 24, .12 * (k + 1)));
  S.streakV = rng8(k => streak([255, 226, 140], 330, 20, .1 * (k + 1)));
  S.streakD = rng8(k => rot45(streak([255, 215, 120], 240, 14, .08 * (k + 1))));
  S.pool = [];
  for (let k = 0; k < 6; k++) {
    const s = mk(1000, 260), x = cx2(s), im = x.createImageData(1000, 260), d = im.data;
    for (let j = 0; j < 260; j++) for (let i = 0; i < 1000; i++) {
      const f = Math.pow(clamp(1 - Math.sqrt(((i - 500) / 500) ** 2 + ((j - 130) / 130) ** 2)), 1.8) * (.05 + .02 * k), o = (j * 1000 + i) * 4;
      d[o] = Math.min(255, f * 255); d[o + 1] = Math.min(255, f * 176); d[o + 2] = Math.min(255, f * 96); d[o + 3] = 255;
    }
    x.putImageData(im, 0, 0); S.pool.push(s);
  }
  const vs = mk(W, H), vx = cx2(vs), vim = vx.createImageData(W, H), vd = vim.data;
  for (let j = 0; j < H; j++) { const yy = (j - H / 2) / (H / 2); for (let i = 0; i < W; i++) {
    const xx = (i - W / 2) / (W / 2), v = clamp(1 - .30 * Math.pow(xx * xx * .8 + yy * yy * 1.1, 1.2), .5, 1) * 255, o = (j * W + i) * 4;
    vd[o] = vd[o + 1] = vd[o + 2] = v; vd[o + 3] = 255; } }
  vx.putImageData(vim, 0, 0); S.vignette = vs;
  const r11 = RNG(11); S.snow = [];
  [800, 520, 160].forEach((n, L) => {
    const [lo, hi] = [[24, 50], [52, 95], [100, 165]][L], A = () => new Float32Array(n);
    const o = { x: A(), y: A(), sp: A(), ph: A(), sw: A(), k: new Uint8Array(n) };
    for (let i = 0; i < n; i++) { o.x[i] = r11.u(-60, W + 60); o.y[i] = r11.u(-20, H); o.sp[i] = r11.u(lo, hi); o.ph[i] = r11.u(0, 6.283); o.sw[i] = r11.u(4, 16) * (.6 + .4 * L); o.k[i] = Math.floor(r11() * 3); }
    S.snow.push(o);
  });
  S.snowSpr = [[5, ".,'", [190, 205, 240], 170], [7, ".*'", [235, 244, 255], 215], [11, "*.+", [245, 250, 255], 235]]
    .map(([w, chars, col, alpha], L) => ({ alpha: alpha / 255, spr: [...chars].map(ch => G.get(w, ch, col, L === 2)) }));
  const nm = 90, A = (a, b) => Float64Array.from({ length: nm }, () => r11.u(a, b));
  S.mote = { x0: A(CX - 420, CX + 420), y0: A(420, 900), vx: A(-8, 8), vy: A(-26, -9), ph: A(0, 6.28), T: A(9, 16), l0: A(0, 1) };
}

// ------------------------------------------------------------------ show / renderer
const stage = document.getElementById("stage"), ctx = stage.getContext("2d", { alpha: false });
const mkSmall = (w, h) => { const c = mk(w, h), x = cx2(c); x.imageSmoothingQuality = "high"; return c; };
const bufA = mk(W, H), bufB = mk(W, H), bufC = mk(W, H);
const smallC = mk(W / 6, H / 6), midC = mk(W / 24, H / 24), wideC = mk(W / 64, H / 64);
const smallX = smallC.getContext("2d", { willReadFrequently: true });
[smallX, cx2(midC), cx2(wideC), cx2(bufA), cx2(bufB), cx2(bufC)].forEach(x => x.imageSmoothingQuality = "high");

const show = { q: backgroundMode ? 1 : 2, bloom: true, t0: 0, ti: 0, meteors: [], nextMeteor: 8, tw: {} };

const sm = (a, b) => { const x = clamp((show.ti - a) / (b - a)); return x * x * (3 - 2 * x); };
function add(list) {
  ctx.globalCompositeOperation = "lighter";
  for (const [img, x, y] of list) ctx.drawImage(img, x, y);
  ctx.globalCompositeOperation = "source-over";
}
function twSprite(w, ch, ci, lvl) {
  const k = [w, ch, ci, lvl].join(); let s = show.tw[k];
  if (!s) s = show.tw[k] = G.get(w, ch, quant(shade(S.twCols[ci], .22 + .055 * lvl)), w === 7);
  return s;
}
function updateSnow(dt, t) {
  const wind = 16 * Math.sin(t * .21) + 9 * Math.sin(t * .57 + 1.3) + 6;
  S.snow.forEach((o, L) => {
    const f = [.5, .8, 1.3][L], n = o.x.length;
    for (let i = 0; i < n; i++) {
      o.y[i] += o.sp[i] * dt;
      o.x[i] += (wind * f + o.sw[i] * Math.cos(t * .9 + o.ph[i] + o.y[i] * .01)) * dt;
      if (o.y[i] > H + 10) o.y[i] = -10 - Math.random() * 30;
      if (o.x[i] > W + 60) o.x[i] -= W + 120; else if (o.x[i] < -60) o.x[i] += W + 120;
    }
  });
}
function drawSnow(L, n, t) {
  const o = S.snow[L], sp = S.snowSpr[L], gl = [];
  ctx.globalAlpha = sp.alpha;
  for (let i = 0; i < n; i++) ctx.drawImage(sp.spr[o.k[i]], Math.trunc(o.x[i]), Math.trunc(o.y[i]));
  ctx.globalAlpha = 1;
  if (L > 0) for (let i = 0; i < n; i++) if (Math.sin(t * 2.4 + o.ph[i] * 7.3) > .993) gl.push([glow([190, 210, 255], 12, 11), Math.trunc(o.x[i]) - 12, Math.trunc(o.y[i]) - 12]);
  add(gl);
}
function drawFog(i, t, y, speed) {
  const s = S.fogs[i], off = Math.trunc((t * speed) % W);
  ctx.drawImage(s, off, y); ctx.drawImage(s, off - W, y);
}
function drawLights(t, q, k) {
  const gl = [], cores = [];
  for (const [x, y, ci, ph, sp, rank] of S.lights) {
    if (rank > q.lights) continue;
    const col = LIGHTS[ci], wave = .5 + .5 * Math.sin(t * sp + ph), chase = .5 + .5 * Math.sin(t * 1.6 - y * .013 + ci);
    const b = .25 + .75 * (.6 * wave + .4 * chase), lvl = Math.trunc(b * k * 15.99);
    gl.push([glow(col, 12, lvl, .6), Math.trunc(x) - 12, Math.trunc(y) - 12]);
    if (q.spill) { const r = q.spill === 1 ? 34 : 44; gl.push([glow(col, r, lvl, .08, 2.6), Math.trunc(x) - r, Math.trunc(y) - r]); }
    cores.push([x, y, mix(col, [255, 255, 255], b * .55), b]);
  }
  for (const o of S.ornaments) {
    const lvl = Math.trunc(clamp(.35 + .25 * Math.sin(t * .9 + o[4])) * k * 15.99);
    gl.push([glow(o[2], 28, lvl, .55, 2.4), Math.trunc(o[0]) - 28, Math.trunc(o[1]) - 28]);
  }
  add(gl);
  for (const [x, y, col, b] of cores) G.put(ctx, 7, "o", shade(col, (.6 + .4 * b) * k), x, y, true);
  const g2 = [];
  for (const [x, y, ph, sp] of S.sparkles) {
    const v = Math.pow(Math.max(0, Math.sin(t * sp + ph)), 12);
    if (v > .12 && k > .6) { G.put(ctx, 7, "+", mix([255, 210, 90], [255, 255, 255], v), x, y, true); g2.push([glow([255, 210, 120], 16, Math.trunc(v * 15.8), 1), Math.trunc(x) - 16, Math.trunc(y) - 16]); }
  }
  add(g2);
}
function drawStar(t, k) {
  const pulse = .5 + .5 * Math.sin(t * 1.3), [x, y] = STAR_POS;
  add([[glow([255, 190, 80], 200, Math.trunc((7 + pulse * 4) * k), 1, 2.2), x - 200, y - 200], [glow([255, 235, 170], 96, Math.trunc((11 + pulse * 4) * k), 1, 2), x - 96, y - 96]]);
  const lv = Math.trunc((3 + pulse * 4) * k), d = S.streakD[Math.max(0, lv - 2)];
  add([[S.streakH[lv], x - 230, y - 12], [S.streakV[lv], x - 10, y - 165], [d, x - (d.width >> 1), y - (d.height >> 1)]]);
  for (const [px, py, u] of S.starCells) {
    const kk = ((.84 + .16 * pulse) - .2 * u) * k, col = mix([255, 250, 220], [255, 188, 48], u * 1.15), ch = u < .3 ? "@" : u < .6 ? "#" : "%";
    G.put(ctx, 5, ch, shade(col, kk), px, py, true);
  }
  for (let n = 0; n < 8; n++) {
    const a = t * .35 + n * Math.PI / 4, rr = 82 + 8 * Math.sin(t * .9 + n), v = .5 + .5 * Math.sin(t * 2 + n * 1.7);
    G.put(ctx, 7, "+", shade([255, 230, 150], (.3 + .7 * v) * k), x + rr * Math.cos(a), y + 6 + rr * .8 * Math.sin(a), true);
  }
}
function drawMotes(t, q) {
  const m = S.mote, n = q.motes, gl = [];
  for (let i = 0; i < n; i++) {
    const u = t / m.T[i] + m.l0[i], cyc = Math.floor(u), lf = pmod(u, 1);
    const off = (pmod(Math.sin(cyc * 12.9898 + i * 78.233) * 43758.5453, 1) - .5) * 200;
    const x = m.x0[i] + off + m.vx[i] * lf * m.T[i] + 18 * Math.sin(lf * 6 + m.ph[i]), y = m.y0[i] + m.vy[i] * lf * m.T[i];
    const a = Math.pow(Math.sin(Math.PI * lf), 1.2);
    gl.push([glow([255, 206, 110], 10, Math.trunc(a * 15.8), 1), Math.trunc(x) - 10, Math.trunc(y) - 10]);
  }
  add(gl);
}
function bloom(level) {
  smallX.drawImage(stage, 0, 0, smallC.width, smallC.height);
  const im = smallX.getImageData(0, 0, smallC.width, smallC.height), d = im.data;
  for (let i = 0; i < d.length; i += 4) { d[i] = clamp((d[i] - 140) * 1.15, 0, 255); d[i + 1] = clamp((d[i + 1] - 140) * 1.15, 0, 255); d[i + 2] = clamp((d[i + 2] - 140) * 1.15, 0, 255); d[i + 3] = 255; }
  smallX.putImageData(im, 0, 0);
  cx2(bufA).drawImage(smallC, 0, 0, W, H);
  ctx.globalCompositeOperation = "lighter"; ctx.drawImage(bufA, 0, 0);
  if (level >= 2) {
    cx2(midC).drawImage(smallC, 0, 0, midC.width, midC.height); cx2(bufB).drawImage(midC, 0, 0, W, H); ctx.drawImage(bufB, 0, 0);
    if (level >= 3) { cx2(wideC).drawImage(midC, 0, 0, wideC.width, wideC.height); cx2(bufC).drawImage(wideC, 0, 0, W, H); ctx.drawImage(bufC, 0, 0); }
  }
  ctx.globalCompositeOperation = "source-over";
}
function drawMeteors(t, dt) {
  if (show.ti > 6 && t > show.nextMeteor && show.meteors.length < 3) {
    const ang = (18 + Math.random() * 20) * Math.PI / 180, sp = 700 + Math.random() * 400, sgn = Math.random() < .5 ? -1 : 1;
    show.meteors.push([200 + Math.random() * (W - 400), 20 + Math.random() * 240, sgn * Math.cos(ang) * sp, Math.sin(ang) * sp, 0, .9 + Math.random() * .5]);
    show.nextMeteor = t + 4 + Math.random() * 5;
  }
  const alive = [];
  for (const m of show.meteors) {
    m[0] += m[2] * dt; m[1] += m[3] * dt; m[4] += dt; if (m[4] > m[5]) continue;
    const fade = Math.sin(Math.PI * m[4] / m[5]), ln = Math.hypot(m[2], m[3]), ux = m[2] / ln, uy = m[3] / ln;
    for (let n = 0; n < 16; n++) G.put(ctx, 5, n < 2 ? "*" : n < 6 ? "+" : ".", shade([220, 235, 255], (1 - n / 16) * fade), m[0] - ux * n * 9, m[1] - uy * n * 9);
    add([[glow([200, 225, 255], 16, Math.trunc(fade * 11), .9), Math.trunc(m[0]) - 16, Math.trunc(m[1]) - 16]]);
    alive.push(m);
  }
  show.meteors = alive;
}

function draw(t, dt) {
  const q = QUALITY[show.q], c = ctx; show.ti = t - show.t0;
  const sway = Math.sin(t * .12) + .6 * Math.sin(t * .047 + 1);
  c.globalAlpha = 1; c.globalCompositeOperation = "source-over";
  c.drawImage(S.bg0, 0, 0);
  const gl = [], n = q.twinkle + S.conNodes.length;
  for (let i = 0; i < n && i < S.twinkle.length; i++) {
    const [x, y, w, ch, ci, ph, sp, big] = S.twinkle[i], v = .5 + .5 * Math.sin(t * sp + ph), lvl = Math.trunc(v * v * 15.99);
    c.drawImage(twSprite(w, ch, ci, lvl), Math.trunc(x) - 3, Math.trunc(y) - 5);
    if (big && lvl >= 10) gl.push([glow(S.twCols[ci], 14, lvl - 4, .7), Math.trunc(x) - 14, Math.trunc(y) - 14]);
  }
  add(gl);
  if (q.meteors) drawMeteors(t, dt);
  S.bodies.forEach((bd, i) => {   // colour-cycling moon + planet
    const k = sm(2.4 + .7 * i, 4.6 + .7 * i); if (k <= 0) return;
    const idx = Math.trunc(pmod(t / bd.period + bd.phase, 1) * BODY_STEPS) % BODY_STEPS, [x, y] = bd.pos;
    if (k > .1) { const gr = Math.trunc(bd.r * 1.7); add([[glow(bd.tints[idx], gr, Math.trunc(7 * k + .5), .55, 2.3), x - gr, y - gr]]); }
    const sf = bd.surfs[idx]; c.globalAlpha = k; c.drawImage(sf, x - (sf.width >> 1), y - (sf.height >> 1)); c.globalAlpha = 1;
  });
  c.drawImage(S.far[0], -PAD + sway * 4, S.far[1]);
  drawFog(0, t, 620, 8);
  c.drawImage(S.near[0], -PAD + sway * 9, S.near[1]);
  drawFog(1, t, 730, 14);
  c.drawImage(S.back[0], -PAD + sway * 16, S.back[1]);
  c.drawImage(S.front[0], -PAD + sway * 26, S.front[1]);
  c.drawImage(S.ground[0], 0, S.ground[1]);
  drawFog(2, t, 842, 20);
  const vis = Math.trunc(sm(.3, 2.8) * S.tree.height);
  if (vis > 0) c.drawImage(S.tree, 0, 0, S.tree.width, vis, S.treeOrg[0], S.treeOrg[1], S.tree.width, vis);
  const kd = sm(2.6, 4.4);
  if (kd > 0) { c.globalAlpha = kd; c.drawImage(S.deco, S.treeOrg[0], S.treeOrg[1]); c.globalAlpha = 1; }
  const kp = sm(3.4, 5.2);
  if (kp > 0) { c.globalAlpha = kp; c.drawImage(S.presents[0], 0, S.presents[1]); c.globalAlpha = 1; }
  if (kp > .6) { const pulse = .5 + .5 * Math.sin(t * 1.1); add([[S.pool[2 + Math.trunc(pulse * 3)], CX - 500, 800]]); }
  const kl = sm(3, 5); if (kl > 0) drawLights(t, q, kl);
  const ks = sm(5.2, 6.8); if (ks > 0) drawStar(t, ks);
  updateSnow(dt, t);
  const sf = .15 + .85 * sm(0, 4);
  for (const L of [0, 1]) drawSnow(L, Math.trunc(q.snow[L] * sf), t);
  drawMotes(t, q);
  drawSnow(2, Math.trunc(q.snow[2] * sf), t);
  if (show.bloom && q.bloom) bloom(q.bloom);
  if (q.vignette) { c.globalCompositeOperation = "multiply"; c.drawImage(S.vignette, 0, 0); c.globalCompositeOperation = "source-over"; }
}

// ------------------------------------------------------------------ app
let hudUntil = backgroundMode ? 0 : 9, hudOn = !backgroundMode, fps = 60, last = 0, T = 0;
function toggleFullscreen() {
  if (document.fullscreenElement) document.exitFullscreen(); else document.documentElement.requestFullscreen().catch(() => {});
}
addEventListener("keydown", e => {
  hudUntil = T + 4;
  const k = e.key;
  if (k === "F11" || k === "f" || k === "F") { e.preventDefault(); toggleFullscreen(); }
  else if (k === "q" || k === "Q") show.q = (show.q + 1) % QUALITY.length;
  else if (k >= "1" && k <= "4") show.q = +k - 1;
  else if (k === "b" || k === "B") show.bloom = !show.bloom;
  else if (k === "r" || k === "R") show.t0 = T;
  else if (k === "h" || k === "H") hudOn = !hudOn;
});

function frame(now) {
  const raw = Math.max(.001, (now - last) / 1000); last = now;
  const dt = Math.min(raw, .05); fps += (1 / raw - fps) * .1; T += dt;
  draw(T, dt);
  if (T < 2) { const k = Math.trunc(255 * T / 2); ctx.globalCompositeOperation = "multiply"; ctx.fillStyle = `rgb(${k},${k},${k})`; ctx.fillRect(0, 0, W, H); ctx.globalCompositeOperation = "source-over"; }
  if (hudOn && T < hudUntil) {
    ctx.font = `18px ${FF}`; ctx.fillStyle = "rgb(190,210,255)"; ctx.textAlign = "left"; ctx.textBaseline = "top";
    ctx.fillText(`Quality: ${QUALITY[show.q].name}   FPS: ${fps.toFixed(0)}   [Q] quality  [F11] fullscreen  [B] bloom  [R] replay intro  [H] hud  [Esc] exit fullscreen`, 18, 14);
  }
  requestAnimationFrame(frame);
}
ctx.fillStyle = "#000"; ctx.fillRect(0, 0, W, H);
setTimeout(() => {
  buildScene();
  document.getElementById("loading").classList.add("hidden");
  last = performance.now(); requestAnimationFrame(frame);
}, 30);
