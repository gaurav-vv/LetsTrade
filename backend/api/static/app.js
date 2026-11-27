// MarketMind AI - single-page app (no build step, no external libraries).
// All dynamic text is inserted via textContent / createTextNode (never innerHTML) to prevent XSS.
"use strict";

/* DOM append/replaceChildren print "null"/"undefined"/"false" for empty slots; drop them everywhere. */
for (const proto of [Element.prototype, DocumentFragment.prototype]) {
  for (const m of ["append", "prepend", "replaceChildren"]) {
    const orig = proto[m];
    proto[m] = function (...kids) { return orig.apply(this, kids.filter((k) => k !== null && k !== undefined && k !== false)); };
  }
}

/* =============================================================== utilities */
const SVGNS = "http://www.w3.org/2000/svg";
const $ = (sel, root = document) => root.querySelector(sel);

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  applyAttrs(el, attrs);
  appendKids(el, children);
  return el;
}
function s(tag, attrs, ...children) {
  const el = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v !== null && v !== undefined) el.setAttribute(k, v);
  appendKids(el, children);
  return el;
}
function applyAttrs(el, attrs) {
  if (!attrs) return;
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k === "style" && typeof v === "object") for (const [sk, sv] of Object.entries(v)) { if (sk.startsWith("--")) el.style.setProperty(sk, sv); else el.style[sk] = sv; }
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (k === "dataset") Object.assign(el.dataset, v);
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, v);
  }
}
function appendKids(el, kids) {
  for (const c of kids.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
}

const isNum = (x) => typeof x === "number" && Number.isFinite(x);
const inr = (x, d = 2) => (isNum(x) ? "₹" + x.toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }) : "–");
const inrShort = (x) => {
  if (!isNum(x)) return "–";
  const a = Math.abs(x);
  if (a >= 1e7) return "₹" + (x / 1e7).toFixed(2) + " Cr";
  if (a >= 1e5) return "₹" + (x / 1e5).toFixed(2) + " L";
  return inr(x, 0);
};
const num = (x, d = 2) => (isNum(x) ? x.toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }) : "–");
const pct = (x, d = 2) => (isNum(x) ? (x * 100).toFixed(d) + "%" : "–");
const spct = (x, d = 2) => (isNum(x) ? (x > 0 ? "+" : x < 0 ? "−" : "") + Math.abs(x * 100).toFixed(d) + "%" : "–");
const cls = (x) => (isNum(x) ? (x > 0 ? "up" : x < 0 ? "down" : "") : "");
const fmtDate = (d) => (d ? new Date(d + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" }) : "–");

const PALETTE = ["#00b386", "#5367ff", "#e8a33d", "#b05bd6", "#eb5b3c", "#1ea7c5", "#7b8b2f", "#d6458a"];
const COMPANIES = {};
const coName = (sym) => (COMPANIES[sym] && COMPANIES[sym].name) || sym;
const shortName = (sym) => coName(sym).replace(/\s+(Ltd\.?|Limited|Corporation|Company|Co\.)$/i, "").replace(/\.$/, "");
function monogram(sym) {
  const words = shortName(sym).replace(/[^A-Za-z0-9& ]/g, " ").split(/\s+/).filter((w) => w && !/^(of|the|and|&|india|ltd)$/i.test(w));
  return ((words[0] || sym)[0] + (words[1] ? words[1][0] : (words[0] || sym)[1] || "")).toUpperCase();
}
function avatar(symbol, big = false) {
  let hsh = 0;
  for (const ch of symbol) hsh = (hsh * 31 + ch.charCodeAt(0)) >>> 0;
  const hue = hsh % 360;
  const cls2 = "avatar logo" + (big ? " lg" : "");
  if (COMPANIES[symbol] && COMPANIES[symbol].logo) {
    return h("span", { class: cls2 + " img", "aria-hidden": "true" }, h("img", { src: "/api/logo/" + encodeURIComponent(symbol), alt: "", loading: "lazy",
      onerror: (e) => { const sp = e.target.parentNode; e.target.remove(); sp.classList.remove("img"); sp.textContent = monogram(symbol); } }));
  }
  return h("span", { class: cls2, style: { "--hue": hue }, "aria-hidden": "true", text: monogram(symbol) });
}
const VERDICT_LABEL = { validated: "Validated", promising: "Promising", no_edge: "No edge", negative: "Negative", insufficient_data: "Too few trades", not_testable: "No data", untested: "Untested" };
const VERDICT_CLASS = { validated: "ok", promising: "info", no_edge: "", negative: "bad", insufficient_data: "warn", not_testable: "warn" };
const verdictPill = (v) => h("span", { class: "pill " + (VERDICT_CLASS[v] ?? ""), text: VERDICT_LABEL[v] || v || "–" });

/* GET cache: pages re-open instantly; live endpoints are never cached here; any write clears it. */
const API_CACHE = new Map();
const API_TTL = 60000;
async function api(path, opts = {}) {
  const isGet = !opts.method || opts.method === "GET";
  const cacheable = isGet && !path.startsWith("/api/live") && !opts.noCache;
  if (!isGet && !opts.keepCache) API_CACHE.clear();
  if (cacheable) {
    const hit = API_CACHE.get(path);
    if (hit && Date.now() - hit.t < API_TTL) return hit.p;
  }
  const p = apiFetch(path, opts);
  if (cacheable) { API_CACHE.set(path, { t: Date.now(), p }); p.catch(() => API_CACHE.delete(path)); }
  return p;
}
const prefetch = (path) => { api(path).catch(() => {}); };
async function apiFetch(path, opts) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json", "X-MarketMind": "1" }, ...opts });
  if (r.status === 401 && path !== "/api/login") { location.href = "/login"; throw new Error("login required"); }
  if (!r.ok) {
    let msg = r.status + "";
    try { msg = (await r.json()).detail || msg; } catch { /* ignore */ }
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return r.json();
}
function toast(text, bad = false) {
  const t = h("div", { class: "toast glass " + (bad ? "down" : "up"), role: "status", text });
  document.body.append(t);
  setTimeout(() => t.remove(), 2600);
}
const section = (title, link, ...kids) =>
  h("section", null, h("div", { class: "sec-head" }, h("h2", { text: title }), link || null), ...kids);
const card = (...kids) => h("div", { class: "glass card" }, ...kids);
const loading = () => h("p", { class: "muted", text: "Loading…" });

/* ================================================================== charts */
let chartSeq = 0;
const CHART_ZOOM_ICONS = [["−", "Zoom out", 1.6], ["+", "Zoom in", 1 / 1.6], ["⟲", "Reset zoom", 0]];
/**
 * Groww-style SVG chart. Points are spaced by index (no gaps for nights/weekends/holidays).
 * opts: { points: [{x: ms, ...}], lines: [{key, color, width, area, dash}], candles: bool, height,
 *         yFmt, xFmt(x, prevX), tip(point) -> string[], tagFmt(x), markers: [{x, label}], href,
 *         zoom: bool (wheel / pinch / drag / buttons), lastTag: key of the value to tag at the right }
 * Calling chart() again on the same container updates it in place and keeps the zoom.
 * Returns a handle { update(opts), redraw() }.
 */
function chart(container, opts) {
  if (container._chart && container.contains(container._chart.wrap)) { container._chart.update(opts); return container._chart; }
  let O = opts;
  const pad = () => (O.minimal ? { l: 2, r: 2, t: 26, b: 10 } : { l: 8, r: 70, t: 14, b: 26 });
  let P = pad();
  const vp = { a: 0, b: 0, follow: true };
  const id = "g" + ++chartSeq;
  let G = null, hover = null, raf = 0, hraf = 0, drag = null, pinch = null, moved = false, reveal = null;
  const pointers = new Map();
  const wrap = h("div", { class: "chart-wrap" + (O.zoom ? " zoomable" : "") + (O.minimal ? " minimal" : ""), tabindex: O.zoom ? 0 : null,
    "aria-label": O.zoom ? "Chart. Drag to see prices, scroll or pinch to zoom, arrow keys to pan, 0 to reset." : null });
  const tip = h("div", { class: "chart-tip glass", hidden: true });
  let svg = s("svg");
  const zoomBar = O.zoom ? h("div", { class: "zoom-bar" }, ...CHART_ZOOM_ICONS.map(([t, lbl, f]) =>
    h("button", { type: "button", class: "icon-btn sm", "aria-label": lbl, title: lbl, text: t, onclick: (e) => { e.stopPropagation(); f ? zoomBy(f, 0.5) : reset(); } }))) : null;
  wrap.append(svg, tip, ...(zoomBar ? [zoomBar] : []));
  container.replaceChildren(wrap);
  const reduceMotion = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
  // left-to-right draw-in (Groww) when a chart first appears or its range changes
  const startReveal = () => {
    if (reduceMotion) return;
    reveal = { t0: performance.now(), dur: 560 };
    const step = (now) => {
      if (!reveal || !G || !G.clipRect) { reveal = null; return; }
      const k = Math.min(1, (now - reveal.t0) / reveal.dur), e = 1 - Math.pow(1 - k, 3);
      G.clipRect.setAttribute("width", Math.max(0, G.iw * e + G.slot));
      if (G.areaG) G.areaG.setAttribute("opacity", e);
      if (k < 1) requestAnimationFrame(step); else { reveal = null; G.clipRect.setAttribute("width", G.iw + 4); }
    };
    requestAnimationFrame(step);
  };
  const revealWidth = () => {
    if (!reveal || !G) return null;
    const k = Math.min(1, (performance.now() - reveal.t0) / reveal.dur);
    return 1 - Math.pow(1 - k, 3);
  };

  const n = () => O.points.length;
  const reset = () => { vp.a = 0; vp.b = Math.max(0, n() - 1); vp.follow = true; schedule(); };
  const clamp = () => {
    const last = Math.max(0, n() - 1);
    const minSpan = Math.min(last, 10);
    let span = Math.min(last, Math.max(minSpan, vp.b - vp.a));
    vp.a = Math.max(0, Math.min(vp.a, last - span));
    vp.b = vp.a + span;
    vp.follow = vp.b >= last - 0.01;
  };
  const zoomBy = (factor, frac) => {
    const span = vp.b - vp.a, anchor = vp.a + frac * span;
    const ns = span * factor;
    vp.a = anchor - frac * ns; vp.b = vp.a + ns;
    clamp(); schedule();
  };
  const panBy = (di) => { vp.a += di; vp.b += di; clamp(); schedule(); };
  const schedule = () => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; draw(); }); };

  function draw() {
    const pts = O.points;
    P = pad();
    const W = Math.max(280, container.clientWidth || 700);
    const H = O.fill ? Math.max(220, container.clientHeight || O.height || 320) : (O.height || 320);
    const svgNew = s("svg", { viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: "img", "aria-label": O.label || "Chart" });
    svgNew.style.height = H + "px";
    svg.replaceWith(svgNew); svg = svgNew;
    if (!pts.length) { svg.append(s("text", { x: W / 2, y: H / 2, "text-anchor": "middle", fill: "currentColor", "fill-opacity": 0.5 }, "No data")); G = null; return; }
    const { a, b } = vp;
    const i0 = Math.max(0, Math.floor(a)), i1 = Math.min(pts.length - 1, Math.ceil(b));
    const keys = O.lines.map((l) => l.key);
    let lo = Infinity, hi = -Infinity;
    for (let i = i0; i <= i1; i++) {
      const p = pts[i];
      const vals = O.candles ? [p.low, p.high, ...keys.map((k) => p[k])] : keys.map((k) => p[k]);
      for (const v of vals) if (isNum(v)) { if (v < lo) lo = v; if (v > hi) hi = v; }
    }
    if (!isFinite(lo)) { G = null; return; }
    const padY = (hi - lo) * (O.minimal ? 0.06 : 0.08) || Math.abs(hi) * 0.01 || 1;
    lo -= padY; hi += padY;
    const iw = W - P.l - P.r, ih = H - P.t - P.b;
    const span = b - a || 1;
    const slot = O.candles ? iw / (span + 1) : 0;
    const X = (i) => P.l + slot / 2 + ((i - a) / span) * (iw - slot);
    const Y = (v) => P.t + (1 - (v - lo) / (hi - lo)) * ih;
    G = { W, H, iw, ih, lo, hi, X, Y, slot };
    const e = revealWidth();
    G.clipRect = s("rect", { x: P.l - 2, y: 0, width: e === null ? iw + 4 : Math.max(0, iw * e + slot), height: H });
    const defs = s("defs", null, s("clipPath", { id: id + "clip" }, G.clipRect));
    svg.append(defs);
    const yFmt = O.yFmt || num;
    if (!O.minimal) {
      for (let k = 0; k <= 4; k++) {
        const v = lo + ((hi - lo) * k) / 4, y = Math.round(Y(v)) + 0.5;
        svg.append(s("line", { x1: P.l, x2: W - P.r, y1: y, y2: y, stroke: "currentColor", "stroke-opacity": 0.06 }));
        svg.append(s("text", { x: W - P.r + 8, y: y + 4, "font-size": 11, fill: "currentColor", "fill-opacity": 0.5 }, yFmt(v)));
      }
      const nLab = Math.max(2, Math.floor(iw / 120));
      const tspan = pts[i1].x - pts[i0].x;
      const xFmt = O.xFmt || ((x) => new Date(x).toLocaleDateString("en-IN", tspan > 3 * 365 * 864e5 ? { year: "numeric" } : { month: "short", year: "2-digit" }));
      let prevX = null;
      for (let k = 0; k < nLab; k++) {
        const i = Math.round(a + ((k + 0.5) * span) / nLab);
        if (i < 0 || i >= pts.length) continue;
        svg.append(s("text", { x: X(i), y: H - 7, "font-size": 11, "text-anchor": "middle", fill: "currentColor", "fill-opacity": 0.45 }, xFmt(pts[i].x, prevX)));
        prevX = pts[i].x;
      }
    }
    const plot = s("g", { "clip-path": `url(#${id}clip)` });
    svg.append(plot);
    for (const m of O.markers || []) {
      const i = nearest(m.x);
      if (i < i0 || i > i1 || Math.abs(pts[i].x - m.x) > 4 * 864e5) continue;
      const x = Math.round(X(i)) + 0.5;
      plot.append(s("line", { x1: x, x2: x, y1: P.t, y2: H - P.b, stroke: "currentColor", "stroke-opacity": 0.25, "stroke-dasharray": "3 4" }));
      plot.append(s("text", { x: x + 4, y: P.t + 10, "font-size": 11, fill: "currentColor", "fill-opacity": 0.55 }, m.label));
    }
    if (O.candles) {
      const bw = Math.max(1, Math.min(22, slot * 0.7));
      const up = s("path", { fill: "var(--up)", stroke: "var(--up)", "stroke-width": 1, "shape-rendering": "crispEdges" });
      const dn = s("path", { fill: "var(--down)", stroke: "var(--down)", "stroke-width": 1, "shape-rendering": "crispEdges" });
      let du = "", dd = "";
      for (let i = i0; i <= i1; i++) {
        const p = pts[i];
        if (!isNum(p.open) || !isNum(p.close)) continue;
        const x = Math.round(X(i)) + 0.5;
        const y1 = Math.round(Y(Math.max(p.open, p.close))), y2 = Math.max(y1 + 1, Math.round(Y(Math.min(p.open, p.close))));
        const half = bw / 2;
        const seg = `M${x},${Math.round(Y(p.high))}V${y1}M${x},${y2}V${Math.round(Y(p.low))}` +
          (bw > 2 ? `M${(x - half).toFixed(1)},${y1}h${bw.toFixed(1)}V${y2}h${(-bw).toFixed(1)}Z` : `M${x},${y1}V${y2}`);
        if (p.close >= p.open) du += seg; else dd += seg;
      }
      up.setAttribute("d", du || "M0,0"); dn.setAttribute("d", dd || "M0,0");
      plot.append(up, dn);
    }
    G.areaG = null;
    for (const ln of O.lines) {
      const xy = [];
      for (let i = i0; i <= i1; i++) { const v = pts[i][ln.key]; if (isNum(v)) xy.push([X(i), Y(v)]); }
      if (!xy.length) continue;
      const d = ln.dash || O.smooth === false ? linePath(xy) : smoothPath(xy);
      if (ln.area) {
        defs.append(s("linearGradient", { id: id + ln.key, x1: 0, y1: 0, x2: 0, y2: 1 },
          s("stop", { offset: "0%", "stop-color": ln.color, "stop-opacity": O.minimal ? 0.16 : 0.2 }),
          s("stop", { offset: "100%", "stop-color": ln.color, "stop-opacity": 0 })));
        G.areaG = s("g", { opacity: e === null ? 1 : e });
        G.areaG.append(s("path", { d: d + `L${xy[xy.length - 1][0].toFixed(1)},${H - P.b}L${xy[0][0].toFixed(1)},${H - P.b}Z`, fill: `url(#${id + ln.key})` }));
        plot.append(G.areaG);
      }
      plot.append(s("path", { d, fill: "none", stroke: ln.color, "stroke-width": ln.width || (O.minimal ? 1.8 : 2), "stroke-linejoin": "round", "stroke-linecap": "round",
        "stroke-dasharray": ln.dash || null, "stroke-opacity": ln.dash ? 0.6 : 1, "vector-effect": "non-scaling-stroke" }));
    }
    if (O.lastTag) {
      const lp = pts[pts.length - 1], v = lp[O.lastTag];
      if (isNum(v) && v >= lo && v <= hi && pts.length - 1 <= i1) {
        const y = Math.round(Y(v)) + 0.5, x = X(pts.length - 1);
        const c = O.lastColor || (isNum(lp.open) && lp.close < lp.open ? "var(--down)" : "var(--up)");
        if (O.minimal) {
          if (O.liveDot) plot.append(s("circle", { cx: x, cy: Y(v), r: 4, fill: c, class: "chart-live-dot" }));
          plot.append(s("circle", { cx: x, cy: Y(v), r: 3.5, fill: c }));
        } else {
          svg.append(s("line", { x1: P.l, x2: W - P.r, y1: y, y2: y, stroke: c, "stroke-opacity": 0.6, "stroke-dasharray": "2 3" }),
            s("rect", { x: W - P.r + 2, y: y - 9, width: P.r - 4, height: 18, rx: 9, fill: c }),
            s("text", { x: W - P.r + 8, y: y + 4, "font-size": 11, "font-weight": 600, fill: "var(--tag-on)" }, yFmt(v)));
          if (O.liveDot) plot.append(s("circle", { cx: x, cy: Y(v), r: 4, fill: c, class: "chart-live-dot" }), s("circle", { cx: x, cy: Y(v), r: 3.5, fill: c }));
        }
      }
    }
    G.cross = s("g", { visibility: "hidden", "pointer-events": "none" });
    G.vline = s("line", { y1: O.minimal ? 0 : P.t, y2: H - P.b, stroke: "currentColor", "stroke-opacity": O.minimal ? 0.35 : 0.4, "stroke-dasharray": O.minimal ? null : "3 3" });
    G.hline = s("line", { x1: P.l, x2: W - P.r, stroke: "currentColor", "stroke-opacity": 0.4, "stroke-dasharray": "3 3", visibility: O.minimal ? "hidden" : null });
    G.yTagBg = s("rect", { x: W - P.r + 2, width: Math.max(0, P.r - 4), height: 18, rx: 9, class: "tag-bg", visibility: O.minimal ? "hidden" : null });
    G.yTag = s("text", { x: W - P.r + 8, "font-size": 11, "font-weight": 600, class: "tag-fg", visibility: O.minimal ? "hidden" : null });
    G.xTagBg = s("rect", { y: H - P.b + 3, height: 18, rx: 9, class: "tag-bg", visibility: O.minimal ? "hidden" : null });
    G.xTag = s("text", { y: H - P.b + 16, "font-size": 11, "font-weight": 600, "text-anchor": "middle", class: "tag-fg", visibility: O.minimal ? "hidden" : null });
    G.dots = O.lines.map((ln) => s("circle", { r: 4.5, fill: ln.color, stroke: "var(--surface)", "stroke-width": 2.5 }));
    G.cross.append(G.vline, G.hline, G.yTagBg, G.yTag, G.xTagBg, G.xTag, ...G.dots);
    svg.append(G.cross);
    if (hover) showHover(hover.cx, hover.cy);
  }

  function nearest(t) {
    const pts = O.points;
    let lo2 = 0, hi2 = pts.length - 1;
    while (hi2 - lo2 > 1) { const m = (lo2 + hi2) >> 1; if (pts[m].x < t) lo2 = m; else hi2 = m; }
    return Math.abs(pts[lo2].x - t) <= Math.abs(pts[hi2].x - t) ? lo2 : hi2;
  }
  const toSvg = (ev) => {
    const r = rect || svg.getBoundingClientRect();
    return { mx: ((ev.clientX - r.left) / r.width) * G.W, my: ((ev.clientY - r.top) / r.height) * G.H, r };
  };
  let rect = null;
  const freshRect = () => { rect = svg.getBoundingClientRect(); };
  let tipKids = null;
  function showHover(cx, cy) {
    if (!G) return;
    const pts = O.points;
    const { mx, my, r } = toSvg({ clientX: cx, clientY: cy });
    if (mx < P.l - 4 || mx > G.W - P.r + 4 || my < -8 || my > G.H + 8) { hideHover(); return; }
    const span = vp.b - vp.a || 1;
    const fi = vp.a + ((mx - P.l - G.slot / 2) / (G.iw - G.slot)) * span;
    const i = Math.max(Math.max(0, Math.floor(vp.a)), Math.min(Math.min(pts.length - 1, Math.ceil(vp.b)), Math.round(fi)));
    const p = pts[i], x = Math.round(G.X(i)) + 0.5;
    const yc = Math.max(P.t, Math.min(G.H - P.b, my));
    G.vline.setAttribute("x1", x); G.vline.setAttribute("x2", x);
    const tt = (O.tagFmt || ((t) => new Date(t).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "2-digit" })))(p.x);
    if (!O.minimal) {
      const price = G.lo + (1 - (yc - P.t) / G.ih) * (G.hi - G.lo);
      G.hline.setAttribute("y1", yc); G.hline.setAttribute("y2", yc);
      G.yTagBg.setAttribute("y", yc - 9); G.yTag.setAttribute("y", yc + 4); G.yTag.textContent = (O.yFmt || num)(price);
      const tw = tt.length * 6.4 + 14, tx = Math.max(P.l + tw / 2, Math.min(G.W - P.r - tw / 2, x));
      G.xTagBg.setAttribute("x", tx - tw / 2); G.xTagBg.setAttribute("width", tw); G.xTag.setAttribute("x", tx); G.xTag.textContent = tt;
    }
    O.lines.forEach((ln, k) => {
      const v = p[ln.key];
      if (isNum(v) && ln.width !== 0 && !ln.dash) { G.dots[k].setAttribute("cx", G.X(i)); G.dots[k].setAttribute("cy", G.Y(v)); G.dots[k].setAttribute("visibility", "visible"); }
      else G.dots[k].setAttribute("visibility", "hidden");
    });
    G.cross.setAttribute("visibility", "visible");
    const left = (x / G.W) * r.width;
    if (O.minimal) {
      // Groww: one small time label riding on top of the line; the big price above the chart shows the value
      tip.className = "chart-tip top";
      tip.textContent = tt;
      const w = tip.offsetWidth || 90;
      tip.style.left = Math.max(w / 2, Math.min(r.width - w / 2, left)) + "px";
    } else {
      const lines = O.tip ? O.tip(p) : [new Date(p.x).toDateString()];
      if (!tipKids || tipKids.length !== lines.length) { tipKids = lines.map((_, k) => h("div", { class: k ? "" : "muted tiny" })); tip.replaceChildren(...tipKids); }
      lines.forEach((l, k) => { if (tipKids[k].textContent !== l) tipKids[k].textContent = l; });
      tip.className = "chart-tip glass";
      tip.style.left = left + "px";
      const tw = tip.offsetWidth || 160;
      tip.classList.toggle("flip", left + tw + 16 > r.width && left - tw - 16 > 0);
    }
    tip.hidden = false;
    if (O.onScrub && hoverIdx !== i) { hoverIdx = i; O.onScrub(p, i); }
  }
  let hoverIdx = -1;
  function hideHover() {
    hover = null; rect = null;
    if (G && G.cross) G.cross.setAttribute("visibility", "hidden");
    tip.hidden = true;
    if (O.onScrub && hoverIdx !== -1) { hoverIdx = -1; O.onScrub(null); }
  }
  const queueHover = (cx, cy) => {
    hover = { cx, cy };
    if (!hraf) hraf = requestAnimationFrame(() => { hraf = 0; if (hover) showHover(hover.cx, hover.cy); });
  };

  // ---- pointer input: scrub (all charts), drag-pan / pinch-zoom (zoom charts), click-through
  wrap.addEventListener("pointerenter", freshRect);
  wrap.addEventListener("pointerdown", (ev) => {
    freshRect();
    if (!G) return;
    if (!O.zoom) { if (ev.pointerType !== "mouse") queueHover(ev.clientX, ev.clientY); return; }
    pointers.set(ev.pointerId, ev.clientX);
    wrap.setPointerCapture(ev.pointerId);
    moved = false;
    if (pointers.size === 1) drag = { x: ev.clientX, a: vp.a, touch: ev.pointerType !== "mouse" };
    if (pointers.size === 2) { const xs = [...pointers.values()]; pinch = { d: Math.abs(xs[0] - xs[1]) || 1, a: vp.a, b: vp.b, c: (xs[0] + xs[1]) / 2 }; drag = null; }
    if (ev.pointerType !== "mouse") queueHover(ev.clientX, ev.clientY);
  });
  wrap.addEventListener("pointermove", (ev) => {
    if (pointers.has(ev.pointerId)) pointers.set(ev.pointerId, ev.clientX);
    if (pinch && pointers.size === 2 && G) {
      const xs = [...pointers.values()];
      const d = Math.abs(xs[0] - xs[1]) || 1;
      const r = rect || svg.getBoundingClientRect();
      const frac = Math.max(0, Math.min(1, ((pinch.c - r.left) / r.width * G.W - P.l) / G.iw));
      const span0 = pinch.b - pinch.a, ns = span0 * (pinch.d / d);
      const anchor = pinch.a + frac * span0;
      const shift = (((pinch.c - (xs[0] + xs[1]) / 2) / r.width) * G.W / G.iw) * ns; // two fingers moving together pan
      vp.a = anchor - frac * ns + shift; vp.b = vp.a + ns; clamp(); moved = true; schedule();
      return;
    }
    // mouse drag pans; a single finger scrubs like Groww (two fingers pinch, the zoom buttons zoom)
    if (drag && G && !drag.touch) {
      const r = rect || svg.getBoundingClientRect();
      const dx = ((ev.clientX - drag.x) / r.width) * G.W;
      if (Math.abs(dx) > 4) moved = true;
      if (moved) {
        const span = vp.b - vp.a;
        const na = drag.a - (dx / G.iw) * span;
        vp.b = na + span; vp.a = na; clamp(); schedule();
        wrap.classList.add("grabbing");
      }
    }
    if (drag && drag.touch && Math.abs(ev.clientX - drag.x) > 4) moved = true;
    queueHover(ev.clientX, ev.clientY);
  });
  const up = (ev) => {
    pointers.delete(ev.pointerId);
    if (pointers.size < 2) pinch = null;
    if (!pointers.size) { drag = null; wrap.classList.remove("grabbing"); }
    if (ev.pointerType !== "mouse" && !pointers.size) hideHover(); // finger lifted: back to the live price
  };
  wrap.addEventListener("pointerup", up);
  wrap.addEventListener("pointercancel", up);
  wrap.addEventListener("pointerleave", (ev) => { if (ev.pointerType === "mouse" && !drag) hideHover(); });
  wrap.addEventListener("click", () => { if (O.href && !moved) go(O.href); });
  wrap.addEventListener("dblclick", () => { if (O.zoom) reset(); });
  wrap.addEventListener("wheel", (ev) => {
    if (!O.zoom || !G) return;
    ev.preventDefault();
    const r = svg.getBoundingClientRect();
    if (Math.abs(ev.deltaX) > Math.abs(ev.deltaY)) { panBy((ev.deltaX / r.width) * (vp.b - vp.a)); return; }
    const frac = Math.max(0, Math.min(1, (((ev.clientX - r.left) / r.width) * G.W - P.l) / G.iw));
    zoomBy(Math.exp(ev.deltaY * 0.0018), frac);
  }, { passive: false });
  wrap.addEventListener("keydown", (ev) => {
    if (!O.zoom) return;
    const span = vp.b - vp.a;
    const k = { ArrowLeft: () => panBy(-span * 0.1), ArrowRight: () => panBy(span * 0.1), "+": () => zoomBy(1 / 1.4, 1), "=": () => zoomBy(1 / 1.4, 1), "-": () => zoomBy(1.4, 1), "0": reset }[ev.key];
    if (k) { ev.preventDefault(); k(); }
  });
  window.addEventListener("scroll", () => { rect = null; }, { passive: true });

  const handle = {
    wrap,
    update(next) {
      const prev = O;
      O = next;
      wrap.classList.toggle("zoomable", !!O.zoom);
      wrap.classList.toggle("minimal", !!O.minimal);
      tipKids = null;
      const same = (prev.key ?? "") === (O.key ?? "") && prev.points.length && O.points.length && prev.points[0].x === O.points[0].x && O.points.length >= prev.points.length;
      if (!same) { vp.a = 0; vp.b = Math.max(0, n() - 1); vp.follow = true; if ((prev.key ?? "") !== (O.key ?? "") || prev.candles !== O.candles) startReveal(); }
      else if (vp.follow) { const sp = vp.b - vp.a; vp.b = n() - 1; vp.a = vp.b - sp; clamp(); }
      schedule();
    },
    redraw() { if (vp.follow) { const sp = vp.b - vp.a; vp.b = n() - 1; vp.a = vp.b - sp; clamp(); } schedule(); },
  };
  container._chart = handle;
  vp.b = Math.max(0, n() - 1);
  if (O.href) wrap.style.cursor = "pointer";
  startReveal();
  draw();
  let seen = false, lastW = 0, lastH = 0;
  const ro = new ResizeObserver(() => {
    if (!container.isConnected) { if (seen) ro.disconnect(); return; }
    seen = true;
    const w = container.clientWidth, hh = O.fill ? container.clientHeight : 0;
    if (w !== lastW || hh !== lastH) { lastW = w; lastH = hh; rect = null; schedule(); }
  });
  ro.observe(container);
  return handle;
}

const INLINE_H = () => (window.innerWidth < 600 ? 250 : 320);
/* straight segments, or a monotone cubic curve (smooth like Groww, never overshoots the real high / low) */
function linePath(xy) { let d = ""; for (const [x, y] of xy) d += (d ? "L" : "M") + x.toFixed(1) + "," + y.toFixed(1); return d; }
function smoothPath(xy) {
  const n = xy.length;
  if (n < 3) return linePath(xy);
  const m = new Array(n - 1), t = new Array(n);
  for (let k = 0; k < n - 1; k++) { const dx = xy[k + 1][0] - xy[k][0]; m[k] = dx ? (xy[k + 1][1] - xy[k][1]) / dx : 0; }
  t[0] = m[0]; t[n - 1] = m[n - 2];
  for (let k = 1; k < n - 1; k++) t[k] = m[k - 1] * m[k] <= 0 ? 0 : (m[k - 1] + m[k]) / 2;
  for (let k = 0; k < n - 1; k++) {
    if (m[k] === 0) { t[k] = 0; t[k + 1] = 0; continue; }
    const a = t[k] / m[k], b = t[k + 1] / m[k], q = a * a + b * b;
    if (q > 9) { const tau = 3 / Math.sqrt(q); t[k] = tau * a * m[k]; t[k + 1] = tau * b * m[k]; }
  }
  let d = "M" + xy[0][0].toFixed(1) + "," + xy[0][1].toFixed(1);
  for (let k = 0; k < n - 1; k++) {
    const [x0, y0] = xy[k], [x1, y1] = xy[k + 1], dx = (x1 - x0) / 3;
    d += "C" + (x0 + dx).toFixed(1) + "," + (y0 + t[k] * dx).toFixed(1) + " " + (x1 - dx).toFixed(1) + "," + (y1 - t[k + 1] * dx).toFixed(1) + " " + x1.toFixed(1) + "," + y1.toFixed(1);
  }
  return d;
}

function sparkline(values, w = 120, hgt = 36) {
  const v = values.filter(isNum);
  if (v.length < 2) return h("span");
  const lo = Math.min(...v), hi = Math.max(...v);
  const X = (i) => (i / (v.length - 1)) * w;
  const Y = (x) => hgt - 2 - ((x - lo) / (hi - lo || 1)) * (hgt - 4);
  const color = v[v.length - 1] >= v[0] ? "var(--up)" : "var(--down)";
  const d = v.map((x, i) => (i ? "L" : "M") + X(i).toFixed(1) + "," + Y(x).toFixed(1)).join("");
  return s("svg", { viewBox: `0 0 ${w} ${hgt}`, width: w, height: hgt, "aria-hidden": "true" }, s("path", { d, fill: "none", stroke: color, "stroke-width": 1.8 }));
}

function reliabilityChart(bins, label) {
  const W = 320, H = 260, P = 36;
  const X = (v) => P + v * (W - P - 10);
  const Y = (v) => H - P - v * (H - P - 10);
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, style: "width:100%;max-width:420px;height:auto", role: "img", "aria-label": label });
  for (let i = 0; i <= 5; i++) {
    const v = i / 5;
    svg.append(s("line", { x1: X(0), x2: X(1), y1: Y(v), y2: Y(v), stroke: "currentColor", "stroke-opacity": 0.08 }));
    svg.append(s("text", { x: P - 6, y: Y(v) + 4, "font-size": 10, "text-anchor": "end", fill: "currentColor", "fill-opacity": 0.55 }, (v * 100).toFixed(0) + "%"));
    svg.append(s("text", { x: X(v), y: H - P + 14, "font-size": 10, "text-anchor": "middle", fill: "currentColor", "fill-opacity": 0.55 }, (v * 100).toFixed(0) + "%"));
  }
  svg.append(s("line", { x1: X(0), y1: Y(0), x2: X(1), y2: Y(1), stroke: "currentColor", "stroke-opacity": 0.35, "stroke-dasharray": "4 4" }));
  const maxN = Math.max(1, ...bins.map((b) => b.count));
  const pts = bins.map((b) => [X(b.predicted), Y(b.observed)]);
  if (pts.length > 1) svg.append(s("path", { d: pts.map((p, i) => (i ? "L" : "M") + p.join(",")).join(""), fill: "none", stroke: "var(--brand-2)", "stroke-width": 2 }));
  bins.forEach((b, i) => svg.append(s("circle", { cx: pts[i][0], cy: pts[i][1], r: 3 + 6 * Math.sqrt(b.count / maxN), fill: "var(--brand)", "fill-opacity": 0.8 },
    s("title", {}, `predicted ${pct(b.predicted, 0)} · observed ${pct(b.observed, 0)} · ${b.count} trades`))));
  svg.append(s("text", { x: W / 2, y: H - 4, "font-size": 11, "text-anchor": "middle", fill: "currentColor", "fill-opacity": 0.7 }, "Predicted probability"));
  return svg;
}

function hbars(items, fmt = (v) => num(v, 3)) {
  const max = Math.max(1e-9, ...items.map((i) => Math.abs(i.value)));
  return h("div", null, items.map((i) => {
    const w = (Math.abs(i.value) / max) * 50;
    const left = i.value >= 0 ? 50 : 50 - w;
    return h("div", { class: "hbar" },
      h("span", { class: "small", text: i.label, title: i.label, style: { overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" } }),
      h("div", { class: "track" }, h("span", { class: "fill", style: { left: left + "%", width: w + "%", background: i.value >= 0 ? "var(--up)" : "var(--down)" } })),
      h("span", { class: "small num " + cls(i.value), text: fmt(i.value), style: { textAlign: "right" } }));
  }));
}

function table(cols, rows, { onRow, empty = "Nothing here yet", tall = false } = {}) {
  const thead = h("thead", null, h("tr", null, cols.map((c) => h("th", { scope: "col", text: c.label }))));
  const tbody = h("tbody");
  for (const r of rows) {
    const tr = h("tr", onRow ? { class: "clickable", tabindex: 0, onclick: () => onRow(r), onkeydown: (e) => { if (e.key === "Enter") onRow(r); } } : null);
    for (const c of cols) {
      const raw = c.get ? c.get(r) : r[c.key];
      const content = c.render ? c.render(raw, r) : (c.fmt ? c.fmt(raw) : raw ?? "–");
      tr.append(h("td", { class: c.sign ? cls(raw) : "", "data-label": c.label || null }, content));
    }
    tbody.append(tr);
  }
  if (!rows.length) tbody.append(h("tr", null, h("td", { colspan: cols.length, class: "muted", text: empty, style: { textAlign: "center", padding: "24px" } })));
  return h("div", { class: "table-wrap" + (tall ? " tall" : "") }, h("table", null, thead, tbody));
}

const tabs = (options, current, onPick, label) => {
  const el = h("div", { class: "tabs", role: "tablist", "aria-label": label });
  for (const [val, text] of options) {
    el.append(h("button", { type: "button", role: "tab", "aria-selected": String(val === current), text, onclick: () => onPick(val) }));
  }
  return el;
};

const probRing = (p, watch = false) => h("div", { class: "prob-ring" + (watch ? " watch" : ""), style: { "--p": Math.round((p || 0) * 100) }, role: "img", "aria-label": `Probability ${pct(p, 0)}` },
  h("span", { text: pct(p, 0) }));

/* ================================================================== state */
const STATE = { status: null, stocks: null };
async function loadStatus() {
  try {
    STATE.status = await api("/api/status");
    const pill = $("#status-pill");
    const st = STATE.status;
    pill.className = "pill " + (st.synthetic ? "warn" : st.has_state ? "ok" : "warn");
    pill.textContent = !st.has_state ? "No data yet" : (st.synthetic ? "Synthetic demo data · " : "Data ") + "as of " + fmtDate(st.data_last_date);
  } catch { /* offline */ }
}
async function stocks() {
  if (!STATE.stocks) STATE.stocks = await api("/api/stocks");
  return STATE.stocks;
}

function noStateBanner(main) {
  main.append(card(h("div", { class: "empty" },
    h("div", { class: "big", text: "🧭" }),
    h("h3", { text: "No research state yet" }),
    h("p", { class: "muted", text: "Generate everything on demo data with one command, then refresh:" }),
    h("code", { class: "rule", text: "uv run marketmind demo --fresh" }))));
}

/* One navigation place per section: a curved pill bar of sub-pages, shown at the top of every page in that section. */
const SECTIONS = {
  markets: [["explore", "#/", "Explore"], ["watchlist", "#/watchlist", "Watchlist"], ["portfolio", "#/portfolio", "Paper portfolio"], ["alerts", "#/alerts", "Alerts"]],
  fno: [["fno", "#/fno", "Index & chain"], ["options", "#/options", "Option AI"], ["radar", "#/radar", "Intraday radar"], ["papertrade", "#/papertrade", "Paper trading"]],
  lab: [["setups", "#/setups", "Setups"], ["knowledge", "#/knowledge", "Knowledge"], ["ai", "#/ai", "AI model"], ["intraday", "#/intraday", "Intraday lab"]],
};
// shorter names so a section's tabs fit one line on a phone
const SHORT_LABEL = { "Paper portfolio": "Portfolio", "Index & chain": "Chain", "Intraday radar": "Radar", "Paper trading": "Paper", "Intraday lab": "Intraday", "Knowledge": "Tricks" };
function secnav(section, cur) {
  const items = SECTIONS[section];
  if (!items) return null;
  return h("nav", { class: "secnav", "aria-label": "Section pages" },
    items.map(([k, href, t]) => h("a", { href, "aria-current": k === cur ? "page" : null, "aria-label": t },
      h("span", { class: "sn-long", text: t }), h("span", { class: "sn-short", "aria-hidden": "true", text: SHORT_LABEL[t] || t }))));
}
const subnav = () => null; // kept for old call sites; navigation now lives in secnav()

/* ====================================================== Groww-style explore blocks */
const SCREENS = [
  ["gainers", "Top gainers", (a) => [...a].sort((x, y) => (y.change ?? -9) - (x.change ?? -9))],
  ["losers", "Top losers", (a) => [...a].sort((x, y) => (x.change ?? 9) - (y.change ?? 9))],
  ["volume", "Volume shockers", (a) => a.filter((x) => isNum(x.vol_ratio)).sort((x, y) => y.vol_ratio - x.vol_ratio)],
  ["active", "Most traded", (a) => [...a].sort((x, y) => (y.turnover ?? 0) - (x.turnover ?? 0))],
  ["high52", "52W high", (a) => a.filter((x) => isNum(x.dist_52w_high)).sort((x, y) => y.dist_52w_high - x.dist_52w_high)],
  ["low52", "52W low", (a) => a.filter((x) => isNum(x.price) && isNum(x.low_52w)).sort((x, y) => x.price / x.low_52w - y.price / y.low_52w)],
  ["delivery", "High delivery", (a) => a.filter((x) => isNum(x.delivery_pct)).sort((x, y) => y.delivery_pct - x.delivery_pct)],
  ["oversold", "RSI oversold", (a) => a.filter((x) => isNum(x.rsi) && x.rsi < 30).sort((x, y) => x.rsi - y.rsi), true],
  ["overbought", "RSI overbought", (a) => a.filter((x) => isNum(x.rsi) && x.rsi > 70).sort((x, y) => y.rsi - x.rsi), true],
  ["near52", "Near 52W high", (a) => a.filter((x) => isNum(x.dist_52w_high) && x.dist_52w_high > -0.05).sort((x, y) => y.dist_52w_high - x.dist_52w_high), true],
];

function moverRow(r, extra) {
  return h("div", { class: "mv-item" }, h("a", { class: "mv-row", href: "#/stock/" + r.symbol },
    avatar(r.symbol),
    h("div", { class: "mv-name" }, h("div", { class: "clamp strong", text: shortName(r.symbol) }), h("div", { class: "tiny muted", text: extra || r.symbol })),
    sparkline(r.spark || [], 72, 28),
    h("div", { class: "mv-px" }, h("div", { class: "num strong", text: inr(r.price) }),
      h("div", { class: "tiny num " + cls(r.change), text: spct(r.change) }))),
    h("span", { class: "mv-trade" }, tradeBtns({ kind: "equity", symbol: r.symbol, price: r.price }, true)));
}

function moversBlock(all, meta) {
  const wrap = h("div");
  let which = "gainers";
  const listeners = [];
  const extraFor = { volume: (r) => num(r.vol_ratio, 1) + "× avg volume", high52: (r) => spct(r.dist_52w_high) + " from 52W high",
    low52: (r) => spct(r.price / r.low_52w - 1) + " above 52W low", delivery: (r) => pct(r.delivery_pct, 0) + " delivery",
    active: (r) => inrShort(r.turnover) + " traded", oversold: (r) => "RSI " + num(r.rsi, 0), overbought: (r) => "RSI " + num(r.rsi, 0),
    near52: (r) => spct(r.dist_52w_high) + " from 52W high" };
  const render = () => {
    const fn = SCREENS.find((s) => s[0] === which)[2];
    const rows = fn(all).slice(0, 8);
    wrap.replaceChildren(h("div", { class: "chip-row", role: "tablist", "aria-label": "Market movers" },
      ...SCREENS.filter((s) => !s[3] || s[0] === which).map(([k, t]) => h("button", { type: "button", role: "tab", class: "exp-chip", "aria-pressed": String(k === which), text: t, onclick: () => set(k) }))),
      h("div", { class: "glass mv-list" }, ...(rows.length ? rows.map((r) => moverRow(r, extraFor[which] && extraFor[which](r))) : [h("p", { class: "muted small", style: { padding: "16px" }, text: "No stocks match right now." })])));
    listeners.forEach((f) => f(which));
  };
  const set = (k, scroll = false) => { which = k; render(); if (scroll) wrap.scrollIntoView({ behavior: "smooth", block: "start" }); };
  render();
  const live = async () => {
    if (!LIVE.open) return;
    try {
      const r = await api("/api/live/movers");
      for (const x of all) { const q = r.quotes[x.symbol]; if (q && isNum(q.ltp)) { x.price = q.ltp; x.change = q.change_pct; if (isNum(q.volume)) x.turnover = q.ltp * q.volume; } }
      liveTag.textContent = "Nifty 200 · live";
      render();
    } catch { /* keep last close */ }
  };
  const liveTag = h("span", { class: "small muted", text: meta || "Nifty 200 · last close" });
  live();
  if (LIVE.open) every(10000, live);
  return { el: section("Top movers today", liveTag, wrap), set, onChange: (f) => listeners.push(f) };
}

function toolsPanel() {
  const tools = [["#/fno/NIFTY", "📈", "F&O"], ["#/fno/NIFTY", "⛓️", "Option chain"], ["#/setups", "🎯", "Setups"],
    ["#/knowledge", "📚", "Knowledge"], ["#/ai", "🧠", "AI model"], ["#/journal", "📒", "Journal"], ["#/backtests", "🧪", "Backtests"], ["#/progress", "🛠️", "Progress"]];
  return h("div", { class: "glass card" }, h("h2", { class: "side-h", text: "Products & tools" }),
    h("div", { class: "tool-grid" }, ...tools.map(([href, ic, t]) => h("a", { class: "tool", href }, h("span", { class: "tool-ic", text: ic, "aria-hidden": "true" }), h("span", { text: t })))));
}

function screensPanel(all, movers) {
  const counts = [["Bullish setups", all.filter((x) => x.setup === "signal").length, "#/setups"], ["On watch", all.filter((x) => x.setup === "watch").length, "#/setups"],
    ["RSI oversold (<30)", all.filter((x) => isNum(x.rsi) && x.rsi < 30).length, "oversold"], ["RSI overbought (>70)", all.filter((x) => isNum(x.rsi) && x.rsi > 70).length, "overbought"],
    ["Near 52W high", all.filter((x) => isNum(x.dist_52w_high) && x.dist_52w_high > -0.05).length, "near52"]];
  const rows = counts.map(([t, n, target]) => target.startsWith("#")
    ? h("a", { class: "screen-row", href: target }, h("span", { text: t }), h("span", null, h("span", { class: "pill", text: String(n) }), h("span", { class: "go", text: "›" })))
    : h("button", { type: "button", class: "screen-row", "data-screen": target, "aria-pressed": "false", onclick: () => movers && movers.set(target, true) },
      h("span", { text: t }), h("span", null, h("span", { class: "pill", text: String(n) }), h("span", { class: "go", text: "›" }))));
  if (movers) movers.onChange((k) => rows.forEach((r) => r.dataset.screen && r.setAttribute("aria-pressed", String(r.dataset.screen === k))));
  return h("div", { class: "glass card" }, h("h2", { class: "side-h", text: "Trading screens" }), h("div", { class: "screen-list" }, ...rows));
}

/* ====================================================== paper trading: Buy / Sell everywhere (never a real order) */
const sinr = (x) => (isNum(x) ? (x > 0 ? "+" : x < 0 ? "−" : "") + inr(Math.abs(x)) : "-");
const isFo = (i) => i.kind === "future" || i.kind === "option";
function tradeBtns(inst, small = false) {
  const b = (side) => h("button", { type: "button", class: "trade-btn " + side.toLowerCase() + (small ? " sm" : ""), text: small ? side[0] : side === "BUY" ? "Buy" : "Sell",
    "aria-label": `${side === "BUY" ? "Buy" : "Sell"} ${inst.label || inst.symbol} (paper)`, title: `${side === "BUY" ? "Buy" : "Sell"} (paper trade)`,
    onclick: (e) => { e.preventDefault(); e.stopPropagation(); orderTicket(inst, side); } });
  return h("span", { class: "trade-btns" }, b("BUY"), b("SELL"));
}
function segBar(opts, cur, onPick, label, cls = "") {
  const bar = h("div", { class: "tabs " + cls, role: "radiogroup", "aria-label": label });
  const draw = (k) => bar.replaceChildren(...opts.map(([v, t]) => h("button", { type: "button", role: "radio", "aria-checked": String(v === k), "aria-selected": String(v === k), "data-v": v, text: t,
    onclick: () => { draw(v); onPick(v); } })));
  draw(cur);
  return bar;
}
/* Groww-style order panel: Buy/Sell · Delivery/Intraday · qty · Market/Limit/SL/SL-M · stop loss & target · margin */
function orderTicket(inst, side0 = "BUY", qty0 = 0, edit = null) {
  const prevFocus = document.activeElement;
  const fo = isFo(inst);
  const lot = fo ? Math.max(1, inst.lot || 1) : 1;
  const n0 = Math.max(1, Math.round(((edit && edit.qty) || qty0 || lot) / lot));
  const st = { side: (edit && edit.side) || side0, product: (edit && edit.product) || inst.product || (fo ? "NRML" : "CNC"), n: n0,
    type: (edit && edit.order_type) || "MARKET", ltp: isNum(inst.price) && inst.price > 0 ? inst.price : null, open: LIVE.open, bracket: false };
  const num0 = (v) => (isNum(v) ? String(v) : "");
  const field = (label, attrs) => { const i = h("input", { type: "number", inputmode: "decimal", step: "0.05", min: "0", ...attrs }); return [i, h("label", { class: "tk-field" }, h("span", { text: label }), i)]; };
  const [qtyIn, qtyLbl] = field(fo ? "Lots" : "Qty", { step: "1", min: "1", inputmode: "numeric", value: String(n0), "aria-label": fo ? "Lots" : "Quantity" });
  const [pxIn, pxLbl] = field("Price", { value: num0(edit && edit.price), placeholder: "Limit price", "aria-label": "Limit price" });
  const [trIn, trLbl] = field("Trigger price", { value: num0(edit && edit.trigger), placeholder: "Trigger", "aria-label": "Trigger price" });
  const [slIn, slLbl] = field("Stop loss", { placeholder: "Exit if price hits", "aria-label": "Stop loss price" });
  const [tgIn, tgLbl] = field("Target", { placeholder: "Book profit at", "aria-label": "Target price" });
  const [mlIn, mlLbl] = field("Max loss (₹)", { step: "100", placeholder: "e.g. 10000", "aria-label": "Maximum loss for this trade" });
  const optType = inst.kind === "option" ? ((String(inst.label || inst.symbol).toUpperCase().match(/(CE|PE)\s*$/) || [])[1] || null) : null;
  const refPx = () => (st.type === "LIMIT" ? parseFloat(pxIn.value) : null) || st.ltp;
  const tmQuery = (sl, tg) => new URLSearchParams(Object.entries({ kind: inst.kind, symbol: inst.symbol, side: st.side, entry: refPx(),
    stop: sl, target: tg, underlying: inst.underlying, strike: inst.strike, expiry: inst.expiry, opt_type: optType })
    .filter(([, v]) => v !== null && v !== undefined && v !== "")).toString();
  const sizeBtn = h("button", { type: "button", class: "btn ghost sm", text: "Size it", title: "Quantity so that the loss at your stop is at most the max loss",
    onclick: () => {
      const ref = refPx(), sl = parseFloat(slIn.value), ml = parseFloat(mlIn.value);
      if (!(ref > 0 && sl > 0 && ml > 0)) { toast("Enter a stop loss and a max loss first", true); return; }
      const n = Math.floor(ml / (Math.abs(ref - sl) * lot));
      if (n < 1) { toast(`The stop is too far: even 1 ${fo ? "lot" : "share"} loses ${inr(Math.abs(ref - sl) * lot)}`, true); return; }
      st.n = n; qtyIn.value = String(n); paint(); preview();
    } });
  const suggestBtn = h("button", { type: "button", class: "btn ghost sm", text: "Suggest", title: "Stop at the 10% worst case of the replay, target 2× the risk",
    onclick: async () => {
      try {
        const r = await api("/api/timemachine?" + tmQuery(null, null), { noCache: true });
        if (!r.suggest) { toast(r.reason || "No suggestion for this instrument", true); return; }
        slIn.value = r.suggest.stop; tgIn.value = r.suggest.target; paint(); preview();
      } catch (e) { toast(e.message, true); }
    } });
  const planBox = h("div", { class: "tk-plan" });
  const tmBox = h("div", { class: "tk-tm" });
  let tmSeq = 0, tmTmr = null;
  const tmOdds = () => {
    clearTimeout(tmTmr);
    const sl = st.bracket ? parseFloat(slIn.value) || null : null, tg = st.bracket ? parseFloat(tgIn.value) || null : null;
    if (!sl && !tg) { tmBox.replaceChildren(h("p", { class: "tiny muted", text: "⏳ Time Machine: add a stop loss & target to see the odds of this plan." })); return; }
    tmTmr = setTimeout(async () => {
      const my = ++tmSeq;
      tmBox.replaceChildren(h("p", { class: "tiny muted", text: "⏳ Replaying the last 59 sessions…" }));
      try {
        const r = await api("/api/timemachine?" + tmQuery(sl, tg), { noCache: true });
        if (my !== tmSeq) return;
        if (!r.available) { tmBox.replaceChildren(h("p", { class: "tiny muted", text: "⏳ Time Machine: " + (r.reason || "not available") })); return; }
        const hs = r.history || {}, qty = st.n * lot;
        const what = inst.kind === "option" ? "underlying" : "stock";
        tmBox.replaceChildren(
          h("div", { class: "small strong", text: `⏳ Odds till 15:15 (from ${r.from})` }),
          h("div", { class: "tm-bars" },
            h("span", { class: "pill ok", text: `🎯 Target first ${pct(r.target_first, 0)}` }), h("span", { class: "pill bad", text: `🛑 Stop first ${pct(r.stop_first, 0)}` }),
            h("span", { class: "pill", text: `⌛ Neither ${pct(r.neither, 0)}` })),
          h("div", { class: "tiny muted", text: (hs.days ? `Same plan on the last ${hs.days} real days: ${hs.target} target, ${hs.stop} stop, ${hs.neither} neither. ` : "") +
            `Average result ${sinr(r.avg_pnl_per_unit * qty)} before charges, from ${num(r.paths, 0)} replays of the ${what}'s last ${r.sessions} sessions` +
            (r.note ? ` (${r.note})` : "") + ". A risk check, not a prediction." }));
      } catch (e) { if (my === tmSeq) tmBox.replaceChildren(h("p", { class: "tiny muted", text: "⏳ Time Machine: " + e.message })); }
    }, 700);
  };
  const riskView = (k) => {
    if (!k) return [];
    const qty = st.n * lot;
    const flat = st.product === "MIS" ? "flat by 15:20 (auto square-off)" : fo ? `carried till expiry ${fmtDate(inst.expiry)} unless the stop / target fills` : "delivery: stop & target stay until you cancel them";
    return [
      isNum(k.loss_at_stop) || isNum(k.gain_at_target) ? h("div", { class: "row between small" },
        h("span", { class: "down num", text: isNum(k.loss_at_stop) ? `Loss at stop −${inr(k.loss_at_stop, 0)}` : "No stop loss" }),
        h("span", { class: "up num", text: isNum(k.gain_at_target) ? `Gain at target +${inr(k.gain_at_target, 0)}` : "" }),
        h("span", { class: "num", text: isNum(k.rr) ? `Reward : risk ${k.rr} : 1` : "" })) : null,
      h("div", { class: "tiny muted", text: "Exit plan: " + flat + (qty ? ` · qty ${num(qty, 0)}` : "") }),
      ...(k.checks || []).filter((x) => x.name !== "exit").map((x) => h("div", { class: "tiny " + (x.ok ? "muted" : "down"), text: (x.ok ? "✓ " : "⛔ ") + x.msg }))].filter(Boolean);
  };
  const qtyNote = h("span", { class: "tiny muted" });
  const ltpEl = h("span", { class: "num strong" });
  const chgEl = h("span", { class: "tiny num" });
  const prev = h("div", { class: "tk-foot" });
  const submit = h("button", { type: "submit", class: "btn ticket-go" });
  const bracketBox = h("div", null, h("div", { class: "tk-row two" }, slLbl, tgLbl),
    h("div", { class: "tk-row two" }, mlLbl, h("div", { class: "row tk-size" }, sizeBtn, suggestBtn)));
  const bracketChk = h("label", { class: "tk-check" }, h("input", { type: "checkbox", onchange: (e) => { st.bracket = e.target.checked; paint(); preview(); } }), h("span", { text: "Add stop loss & target" }));
  const typeBar = h("div");
  const prodBar = h("div");
  const sideBar = h("div");
  const body = (previewOnly) => ({ kind: inst.kind, side: st.side, symbol: inst.symbol, qty: st.n * lot, product: st.product, neo: inst.neo || null,
    label: inst.label || inst.symbol, lot, expiry: inst.expiry || null, underlying: inst.underlying || null, strike: inst.strike || null,
    price_hint: st.ltp || null, preview: previewOnly, order_type: st.type,
    price: ["LIMIT", "SL"].includes(st.type) ? parseFloat(pxIn.value) || null : null,
    trigger: ["SL", "SL-M"].includes(st.type) ? parseFloat(trIn.value) || null : null,
    sl: st.bracket && ["MARKET", "LIMIT"].includes(st.type) ? parseFloat(slIn.value) || null : null,
    target: st.bracket && ["MARKET", "LIMIT"].includes(st.type) ? parseFloat(tgIn.value) || null : null,
    modify: edit ? edit.id : null });
  const paint = () => {
    const buy = st.side === "BUY";
    dlg.classList.toggle("is-sell", !buy);
    submit.className = "btn ticket-go " + (buy ? "buy" : "sell");
    submit.textContent = (edit ? "Modify " : "") + (buy ? "Buy" : "Sell") + (st.type === "MARKET" ? " at market" : st.type === "LIMIT" ? " at limit" : " · stop loss");
    sideBar.replaceChildren(segBar([["BUY", "Buy"], ["SELL", "Sell"]], st.side, (v) => {
      st.side = v;
      // a stop trigger sits above the price for a buy and below it for a sell: move the suggestion with the side
      if (["SL", "SL-M"].includes(st.type) && st.ltp && !edit) { trIn.value = (v === "BUY" ? st.ltp * 1.005 : st.ltp * 0.995).toFixed(1); if (st.type === "SL") pxIn.value = trIn.value; }
      slIn.value = ""; tgIn.value = "";
      paint(); preview(); }, "Side", "side-seg"));
    prodBar.replaceChildren(segBar(fo ? [["MIS", "Intraday"], ["NRML", "Overnight"]] : [["CNC", "Delivery"], ["MIS", "Intraday"]], st.product, (v) => { st.product = v; preview(); }, "Product", "prod-seg"));
    typeBar.replaceChildren(segBar([["MARKET", "Market"], ["LIMIT", "Limit"], ["SL", "SL"], ["SL-M", "SL-M"]], st.type, (v) => {
      st.type = v;
      if (v !== "MARKET" && !pxIn.value && st.ltp) pxIn.value = st.ltp.toFixed(2);
      if ((v === "SL" || v === "SL-M") && st.ltp && !edit) { trIn.value = (buy ? st.ltp * 1.005 : st.ltp * 0.995).toFixed(1); if (v === "SL") pxIn.value = trIn.value; }
      paint(); preview(); }, "Order type", "type-seg"));
    pxLbl.hidden = !["LIMIT", "SL"].includes(st.type);
    trLbl.hidden = !["SL", "SL-M"].includes(st.type);
    bracketChk.hidden = !["MARKET", "LIMIT"].includes(st.type) || !!edit;
    bracketBox.hidden = bracketChk.hidden || !st.bracket;
    qtyNote.textContent = fo ? `${st.n} × ${lot} = ${num(st.n * lot, 0)} qty` : "";
    typeHelp.textContent = {
      MARKET: "Buys or sells right now at the live price.",
      LIMIT: buy ? "Buys only at this price or lower. Waits until then (today only)." : "Sells only at this price or higher. Waits until then (today only).",
      SL: buy ? "When the price rises to the trigger, a limit buy at your price is placed." : "When the price falls to the trigger, a limit sell at your price is placed.",
      "SL-M": buy ? "When the price rises to the trigger, it buys at the market price." : "When the price falls to the trigger, it sells at the market price.",
    }[st.type];
  };
  const typeHelp = h("p", { class: "tiny muted tk-help" });
  let seq = 0, tmr = null;
  const preview = () => {
    clearTimeout(tmr);
    tmr = setTimeout(async () => {
      const my = ++seq;
      try {
        const r = await api("/api/papertrade/order", { method: "POST", keepCache: true, body: JSON.stringify(body(true)) });
        if (my !== seq) return;
        if (isNum(r.ltp)) { st.ltp = r.ltp; ltpEl.textContent = inr(r.ltp); }
        const short = r.status === "insufficient";
        prev.replaceChildren(
          h("div", { class: "row between" }, h("span", { class: "muted", text: "Margin required" + (fo || st.product === "MIS" ? " (approx.)" : "") }), h("strong", { class: "num " + (short ? "down" : ""), text: inr(r.margin) })),
          h("div", { class: "row between" }, h("span", { class: "muted", text: "Available" }), h("span", { class: "num", text: inr(r.available) })),
          h("div", { class: "row between tk-charges", title: `Brokerage ${inr(r.charges.brokerage)} · STT ${inr(r.charges.stt)} · Exchange ${inr(r.charges.exchange)} · Stamp ${inr(r.charges.stamp)} · GST ${inr(r.charges.gst)}` + (r.charges.dp ? ` · DP ${inr(r.charges.dp)}` : "") },
            h("span", { class: "muted", text: "Charges ⓘ" }), h("span", { class: "num", text: inr(r.charges.total) })),
          short ? h("p", { class: "tiny down", style: { margin: "4px 0 0" }, text: "Not enough paper money for this order." }) : null,
          !r.market_open ? h("p", { class: "tiny muted", style: { margin: "4px 0 0" }, text: st.type === "MARKET" ? "Market closed: fills at the last price." : "Market closed: the order waits for the market to open." }) : null);
        const k = r.risk;
        if (k && k.limits && k.limits.max_loss_trade && !mlIn.value && !mlIn.dataset.touched) mlIn.value = k.limits.max_loss_trade;
        planBox.replaceChildren(...riskView(k));
        const blocked = !!(k && k.status === "BLOCK");
        submit.disabled = short || blocked;
        submit.title = blocked ? "Blocked by your risk limits" : "";
        tmOdds();
      } catch (e) { if (my === seq) { prev.replaceChildren(h("p", { class: "small down", style: { margin: 0 }, text: e.message })); submit.disabled = true; } }
    }, 200);
  };
  // live price in the header, every 2 s while the market is open
  const tickPx = async () => {
    try {
      const q = await api(`/api/papertrade/quote?kind=${inst.kind}&symbol=${encodeURIComponent(inst.symbol)}${inst.neo ? "&neo=" + encodeURIComponent(inst.neo) : ""}`, { noCache: true });
      if (isNum(q.ltp)) { st.ltp = q.ltp; ltpEl.textContent = inr(q.ltp); }
      chgEl.textContent = q.market_open ? "● live" : "market closed";
      chgEl.className = "tiny " + (q.market_open ? "up" : "muted");
    } catch { /* keep last */ }
  };
  const pxTimer = setInterval(() => { if (dlg.isConnected) { if (LIVE.open) tickPx(); } else clearInterval(pxTimer); }, 2000);
  const close = () => { clearInterval(pxTimer); ov.remove(); document.removeEventListener("keydown", onKey); prevFocus && prevFocus.focus && prevFocus.focus(); };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  const place = async (e) => {
    e.preventDefault();
    submit.disabled = true;
    try {
      const r = await api("/api/papertrade/order", { method: "POST", body: JSON.stringify(body(false)) });
      const what = `${st.side === "BUY" ? "Buy" : "Sell"} ${num(r.qty, 0)} ${inst.label || inst.symbol}`;
      toast(r.status === "filled" ? `Paper order filled: ${what} @ ${inr(r.order.price)}` : `Order placed: ${what} · waiting for ${st.type === "LIMIT" ? inr(r.order.price) : "trigger " + inr(r.order.trigger)}`);
      close();
      if (location.hash.startsWith("#/portfolio")) route();
    } catch (err) { toast(err.message, true); submit.disabled = false; }
  };
  [qtyIn, pxIn, trIn, slIn, tgIn].forEach((i) => (i.oninput = () => { if (i === qtyIn) { const v = parseInt(qtyIn.value, 10); st.n = v > 0 ? v : 1; } paint(); preview(); }));
  mlIn.oninput = () => { mlIn.dataset.touched = "1"; };
  const sub = fo ? `Lot ${num(lot, 0)}` + (inst.expiry ? " · expiry " + fmtDate(inst.expiry) : "") : "NSE: " + inst.symbol;
  ltpEl.textContent = st.ltp ? inr(st.ltp) : "–";
  chgEl.textContent = LIVE.open ? "● live" : "market closed";
  chgEl.className = "tiny " + (LIVE.open ? "up" : "muted");
  const dlg = h("form", { class: "glass modal ticket", role: "dialog", "aria-modal": "true", "aria-label": "Paper order", onsubmit: place },
    h("div", { class: "row between tk-head" },
      h("div", { class: "row", style: { minWidth: 0 } }, fo ? null : avatar(inst.symbol),
        h("div", { style: { minWidth: 0 } }, h("h2", { class: "idx-title clamp", text: fo ? inst.label || inst.symbol : shortName(inst.symbol) }),
          h("div", { class: "row tk-px" }, h("span", { class: "tiny muted", text: sub + " · " }), ltpEl, chgEl))),
      h("button", { type: "button", class: "icon-btn", "aria-label": "Close", text: "✕", onclick: close })),
    sideBar, prodBar,
    h("div", { class: "tk-row two" }, h("div", { class: "tk-qty" }, qtyLbl, qtyNote), h("div", null, pxLbl, trLbl)),
    h("div", null, h("div", { class: "tk-label", text: "Order type" }), typeBar, typeHelp),
    bracketChk, bracketBox,
    prev, planBox, tmBox, submit,
    h("p", { class: "tiny muted", style: { margin: 0, textAlign: "center" }, text: "Paper trade · no real order is ever placed" }));
  const ov = h("div", { class: "modal-backdrop", onclick: (e) => { if (e.target === ov) close(); } }, dlg);
  document.body.append(ov);
  document.addEventListener("keydown", onKey);
  paint(); preview(); tickPx();
  qtyIn.focus(); qtyIn.select();
}

async function pagePortfolio(main) {
  main.append(h("h1", { class: "page-title", text: "Paper portfolio" }));
  const box = h("div", null, loading());
  const riskWrap = h("div");
  main.append(box, riskWrap);
  let riskStatus = null;
  const buildRisk = (rk) => {
    const lim = rk.limits || {};
    const inp = (v, ph, label) => h("input", { type: "number", min: "0", step: "1", inputmode: "numeric", value: isNum(v) ? String(v) : "", placeholder: ph, "aria-label": label });
    const a = inp(lim.max_loss_trade, "no limit", "Max loss per trade"), b = inp(lim.daily_loss, "no limit", "Daily loss limit"), m = inp(lim.max_trades, "no limit", "Max trades per day");
    riskStatus = h("div", { class: "row between wrap small" });
    const save = h("button", { type: "button", class: "btn primary sm", text: "Save limits", onclick: async () => {
      const v = (i) => (i.value === "" ? null : parseFloat(i.value));
      try { await api("/api/papertrade/limits", { method: "POST", body: JSON.stringify({ max_loss_trade: v(a), daily_loss: v(b), max_trades: v(m) }) }); toast("Risk limits saved"); }
      catch (e) { toast(e.message, true); }
    } });
    riskWrap.replaceChildren(section("Your risk limits", null, h("div", { class: "glass card" },
      h("p", { class: "tiny muted", style: { marginTop: 0 }, text: "Checked on every new Buy / Sell; an order over a limit is blocked. Exits are always allowed. Empty = no limit." }),
      h("div", { class: "form risk-form" }, h("label", null, "Max loss per trade (₹)", a), h("label", null, "Daily loss limit (₹)", b), h("label", null, "Max trades per day", m)),
      h("div", { class: "row between wrap", style: { marginTop: "10px" } }, riskStatus, save))));
  };
  const paintRisk = (rk) => {
    if (!rk) return;
    if (!riskStatus) buildRisk(rk);
    const lim = rk.limits || {};
    riskStatus.replaceChildren(
      h("span", { class: "num " + cls(rk.day_pnl), text: `Today ${sinr(rk.day_pnl)}` + (lim.daily_loss ? ` (limit −${inr(lim.daily_loss, 0)})` : "") }),
      h("span", { class: "muted", text: ` · ${rk.trades_today || 0}${lim.max_trades ? " of " + lim.max_trades : ""} trades today` }));
  };
  const draw = async () => {
    let d;
    try { d = await api("/api/papertrade", { noCache: true }); } catch (e) { box.replaceChildren(card(h("p", { class: "muted", text: e.message }))); return; }
    paintRisk(d.risk);
    const legsOf = (p) => d.pending.filter((x) => (x.tag === "sl" || x.tag === "target") && x.symbol === p.symbol && (x.neo || null) === (p.neo || null));
    const planTxt = (p) => {
      const L = legsOf(p), s = L.find((x) => x.tag === "sl"), t = L.find((x) => x.tag === "target");
      const parts = [s ? `🛑 ${inr(s.trigger)}` : null, t ? `🎯 ${inr(t.price)}` : null, p.product === "MIS" ? "flat by 15:20" : null].filter(Boolean);
      return parts.length ? " · " + parts.join(" · ") : "";
    };
    const instOf = (p) => ({ kind: p.kind, symbol: p.symbol, neo: p.neo, label: p.label, lot: p.lot, expiry: p.expiry, underlying: p.underlying, strike: p.strike, price: p.ltp, product: p.product });
    const kv = (k, v, c = "") => h("div", null, h("div", { class: "k", text: k }), h("div", { class: "v num " + c, text: v }));
    // the AI's own automatic paper trades live on F&O · Paper; point to them from here
    const auto = await api("/api/paper-live").catch(() => null);
    const autoOpen = auto ? (auto.trades || []).filter((t) => t.status === "open").length : 0;
    const autoBox = autoOpen ? h("a", { class: "glass card auto-link", href: "#/papertrade" }, h("span", { class: "set-ic", text: "🤖", "aria-hidden": "true" }),
      h("span", null, h("span", { class: "strong", text: `The AI has ${autoOpen} automatic paper trade${autoOpen > 1 ? "s" : ""} open today` }),
        h("span", { class: "tiny muted", text: "Its own picks (radar + best NIFTY option), kept separate from your trades. Tap to see them live." })), h("span", { class: "go", text: "›" })) : null;
    const TYPE = { MARKET: "Market", LIMIT: "Limit", SL: "SL", "SL-M": "SL-M" };
    const pendRow = (o) => {
      const what = o.tag === "sl" ? "Stop loss" : o.tag === "target" ? "Target" : TYPE[o.order_type];
      const at = o.order_type === "LIMIT" ? inr(o.price) : o.order_type === "SL" ? `trigger ${inr(o.trigger)} → ${inr(o.price)}` : `trigger ${inr(o.trigger)}`;
      const cancelBtn = h("button", { type: "button", class: "btn ghost sm", text: "Cancel", onclick: async () => {
        try { await api("/api/papertrade/cancel", { method: "POST", body: JSON.stringify({ id: o.id }) }); toast("Order cancelled"); draw(); } catch (e) { toast(e.message, true); } } });
      const modBtn = o.tag === "entry" ? h("button", { type: "button", class: "btn ghost sm", text: "Modify", onclick: () => orderTicket(instOf(o), o.side, o.qty, o) }) : null;
      return h("div", { class: "pf-row" },
        o.kind === "equity" ? avatar(o.symbol) : h("span", { class: "avatar idx", text: o.kind === "option" ? "OP" : "FU" }),
        h("div", { class: "pf-name" }, h("div", { class: "strong clamp", text: o.kind === "equity" ? shortName(o.symbol) : o.label }),
          h("div", { class: "tiny muted", text: `${o.side === "BUY" ? "Buy" : "Sell"} ${num(o.qty, 0)} · ${what} ${at}` + (o.triggered ? " · triggered" : "") + (o.validity === "GTC" ? " · till cancelled" : " · today") })),
        h("span", { class: "pill " + (o.side === "BUY" ? "ok" : "bad"), text: "Open" }),
        h("span", { class: "row" }, modBtn, cancelBtn));
    };
    const posRow = (p) => {
      const name = p.kind === "equity" ? shortName(p.symbol) : p.label;
      const exit = h("button", { type: "button", class: "btn ghost sm", text: "Exit", onclick: () => orderTicket({ ...instOf(p) }, p.qty > 0 ? "SELL" : "BUY", Math.abs(p.qty)) });
      return h("div", { class: "pf-row" },
        p.kind === "equity" ? avatar(p.symbol) : h("span", { class: "avatar idx", text: p.kind === "option" ? "OP" : "FU" }),
        h("a", { class: "pf-name", href: p.kind === "equity" ? "#/stock/" + p.symbol : "#/fno/" + (p.underlying || "NIFTY") },
          h("div", { class: "strong clamp", text: name }),
          h("div", { class: "tiny muted", text: `${p.qty > 0 ? "Long" : "Short"} ${num(Math.abs(p.qty), 0)} @ ${inr(p.avg)} · ${p.product === "MIS" ? "Intraday" : p.kind === "equity" ? "Delivery" : "Carry"}` + planTxt(p) })),
        h("div", { class: "pf-px" }, h("div", { class: "num strong " + cls(p.pnl), text: sinr(p.pnl) }),
          h("div", { class: "tiny num muted", text: `LTP ${inr(p.ltp)}` + (p.stale ? " (last)" : "") + (isNum(p.pnl_pct) ? " · " + spct(p.pnl_pct) : "") })),
        h("span", { class: "row" }, tradeBtns(instOf(p), true), exit));
    };
    box.replaceChildren(
      h("div", { class: "glass card" },
        h("div", { class: "row between wrap" },
          h("div", null, h("div", { class: "small muted", text: "Total value" }), h("div", { class: "price-big num", text: inr(d.equity) }),
            h("div", { class: "num " + cls(d.total_pnl), text: `${sinr(d.total_pnl)} (${spct(d.total_pnl / d.capital)}) overall` })),
          h("span", { class: "pill " + (d.market_open ? "ok" : ""), text: d.market_open ? "● Live prices" : "Market closed" })),
        h("div", { class: "stats" }, kv("Invested", inr(d.invested)), kv("Current", inr(d.current)), kv("Unrealised P&L", inr(d.unrealised), cls(d.unrealised)),
          kv("Booked P&L", inr(d.realised), cls(d.realised)), kv("Charges paid", inr(d.charges)), kv("Available", inr(d.available)))),
      autoBox,
      d.pending.length ? section(`Open orders (${d.pending.length})`, null, h("div", { class: "glass mv-list" }, ...d.pending.map(pendRow))) : null,
      section(`Positions (${d.positions.length})`, null, h("div", { class: "glass mv-list" }, ...(d.positions.length ? d.positions.map(posRow)
        : [h("div", { class: "empty" }, h("div", { class: "big", text: "🛒" }), h("h3", { text: "No open positions" }), h("p", { class: "muted small", text: "Tap Buy or Sell on any stock, option or setup." }))]))),
      d.closed.length ? section("Closed", null, card(table([{ label: "Instrument", key: "label", render: (v, r) => r.kind === "equity" ? shortName(r.symbol) : v },
        { label: "Type", key: "product", fmt: (v) => v === "MIS" ? "Intraday" : v === "CNC" ? "Delivery" : "Carry" },
        { label: "P&L after charges", key: "pnl", render: (v) => h("span", { class: "num " + cls(v), text: inr(v) }) }], d.closed))) : null,
      section("Orders", null, card(table([{ label: "Time", key: "ts", fmt: (v) => new Date(v).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false }) },
        { label: "Side", key: "side", render: (v) => h("span", { class: "pill " + (v === "BUY" ? "ok" : "bad"), text: v === "BUY" ? "Buy" : "Sell" }) },
        { label: "Instrument", key: "label", render: (v, r) => (r.kind === "equity" ? r.symbol : v) + (r.auto ? ` · ${r.auto}` : "") + (r.order_type && r.order_type !== "MARKET" ? ` · ${r.order_type}` : "") },
        { label: "Qty", key: "qty", fmt: (v) => num(v, 0) }, { label: "Price", key: "price", fmt: inr },
        { label: "Charges", key: "charges", fmt: (c) => inr(c.total) }], d.orders, { empty: "No orders yet" }))),
      d.history.length ? section("Cancelled & expired", null, card(table([{ label: "Time", key: "closed_at", fmt: (v) => new Date(v).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false }) },
        { label: "Order", key: "label", render: (v, r) => `${r.side === "BUY" ? "Buy" : "Sell"} ${num(r.qty, 0)} ${r.kind === "equity" ? r.symbol : v} · ${r.tag === "sl" ? "stop loss" : r.tag === "target" ? "target" : r.order_type}` },
        { label: "Status", key: "status" }], d.history.slice(0, 30)))) : null,
      h("div", { class: "row", style: { justifyContent: "center", marginTop: "8px" } },
        h("button", { type: "button", class: "btn ghost", text: "Reset portfolio", onclick: async () => {
          const v = prompt("Start again with how much virtual money (₹)? All paper orders will be deleted.", String(d.capital));
          if (v === null) return;
          try { await api("/api/papertrade/reset", { method: "POST", body: JSON.stringify({ capital: parseFloat(v.replace(/[^0-9.]/g, "")) || 1000000 }) }); toast("Portfolio reset"); draw(); }
          catch (e) { toast(e.message, true); }
        } })));
  };
  await draw();
  if (LIVE.open) every(5000, draw);
}

/* ====================================================== price alerts (Groww-style "Create alert") */
const AL_KEY = "mm-alerts";
const alGet = () => { try { return JSON.parse(localStorage.getItem(AL_KEY) || "[]"); } catch { return []; } };
const alSet = (a) => localStorage.setItem(AL_KEY, JSON.stringify(a.slice(0, 100)));
function alertDialog(sym, ltp) {
  const prevFocus = document.activeElement;
  const price = h("input", { type: "number", step: "0.05", min: "0", value: isNum(ltp) ? ltp.toFixed(2) : "", "aria-label": "Alert price", required: true });
  const dir = h("select", { "aria-label": "Condition" }, h("option", { value: "above", text: "Price goes above" }), h("option", { value: "below", text: "Price goes below" }));
  const close = () => { ov.remove(); prevFocus && prevFocus.focus && prevFocus.focus(); };
  const save = (e) => {
    e.preventDefault();
    const p = parseFloat(price.value);
    if (!(p > 0)) return;
    alSet([...alGet(), { id: Date.now().toString(36), symbol: sym, dir: dir.value, price: p, created: new Date().toISOString(), hit: null }]);
    if ("Notification" in window && Notification.permission === "default") Notification.requestPermission();
    toast(`Alert set: ${sym} ${dir.value} ${inr(p)}`);
    close();
    if (location.hash.startsWith("#/alerts")) route();
  };
  const form = h("form", { class: "glass modal alert-modal", role: "dialog", "aria-modal": "true", "aria-label": "Create price alert", onsubmit: save },
    h("div", { class: "row between" }, h("h2", { class: "idx-title", text: "Create alert · " + shortName(sym) }), h("button", { type: "button", class: "icon-btn", "aria-label": "Close", text: "✕", onclick: close })),
    h("p", { class: "small muted", text: "Current price " + inr(ltp) + ". Checked while this dashboard is open (every 5 s in market hours)." }),
    h("div", { class: "form", style: { gridTemplateColumns: "1fr 1fr" } }, h("label", null, "Condition", dir), h("label", null, "Price (₹)", price)),
    h("div", { class: "btn-row", style: { marginTop: "16px" } }, h("button", { type: "button", class: "btn ghost", text: "Cancel", onclick: close }), h("button", { type: "submit", class: "btn primary", text: "Create alert" })));
  const ov = h("div", { class: "modal-backdrop", onclick: (e) => { if (e.target === ov) close(); }, onkeydown: (e) => { if (e.key === "Escape") close(); } }, form);
  document.body.append(ov);
  price.focus();
}
async function checkAlerts() {
  const active = alGet().filter((a) => !a.hit);
  if (!active.length || !LIVE.on) return;
  const syms = [...new Set(active.map((a) => a.symbol))].slice(0, 50);
  const q = await wlQuotes(syms);
  let changed = false;
  const all = alGet();
  for (const a of all) {
    const p = (q[a.symbol] || {}).ltp;
    if (a.hit || !isNum(p)) continue;
    if ((a.dir === "above" && p >= a.price) || (a.dir === "below" && p <= a.price)) {
      a.hit = { at: new Date().toISOString(), price: p };
      changed = true;
      const msg = `${shortName(a.symbol)} is ${a.dir} ${inr(a.price)} (now ${inr(p)})`;
      toast("🔔 " + msg);
      if ("Notification" in window && Notification.permission === "granted") new Notification("LetsTrade alert", { body: msg });
    }
  }
  if (changed) alSet(all);
}
const EV_KEY = "mm-seen-events";
let evLast = 0;
async function checkPaperEvents() {
  if (LIVE.on === false || Date.now() - evLast < (LIVE.open ? 15000 : 120000)) return;
  evLast = Date.now();
  const w = wlGet().slice(0, 20);
  let r;
  try { r = await api("/api/papertrade/events" + (w.length ? "?watch=" + encodeURIComponent(w.join(",")) : ""), { noCache: true }); } catch { return; }
  let seen;
  try { seen = new Set(JSON.parse(localStorage.getItem(EV_KEY) || "[]")); } catch { seen = new Set(); }
  for (const e of r.events || []) {
    if (seen.has(e.id)) continue;
    seen.add(e.id);
    const age = Date.now() - Date.parse(e.ts);
    if (age > (e.kind === "news" ? 3 * 3600e3 : 15 * 60e3)) continue; // old: mark seen, no pop-up
    toast(e.text, e.kind === "stop");
    if ("Notification" in window && Notification.permission === "granted") new Notification("LetsTrade", { body: e.text });
  }
  localStorage.setItem(EV_KEY, JSON.stringify([...seen].slice(-400)));
}
function alertLoop() { Promise.allSettled([checkAlerts(), checkPaperEvents()]).finally(() => setTimeout(alertLoop, LIVE.open ? 5000 : 60000)); }
async function pageAlerts(main) {
  main.append(subnav("alerts"), h("h1", { class: "page-title", text: "Price alerts" }),
    h("p", { class: "page-sub", text: "Saved in this browser · checked only while the dashboard is open · the app never places orders" }));
  const list = alGet();
  if (!list.length) { main.append(card(h("div", { class: "empty" }, h("div", { class: "big", text: "🔔" }), h("h3", { text: "No alerts yet" }),
    h("p", { class: "muted", text: "Open any stock and tap “🔔 Create alert”." })))); return; }
  main.append(card(table([
    { label: "Company", key: "symbol", render: (v) => h("a", { class: "row co-cell", href: "#/stock/" + v }, avatar(v), h("span", null, h("strong", { class: "co-name", text: shortName(v) }), h("span", { class: "tiny muted", text: v }))) },
    { label: "Condition", key: "dir", render: (v, r) => h("span", { text: (v === "above" ? "Above " : "Below ") + inr(r.price) }) },
    { label: "Status", key: "hit", render: (v) => v ? h("span", { class: "pill ok", text: "Triggered " + new Date(v.at).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) + " at " + inr(v.price) }) : h("span", { class: "pill warn", text: "Active" }) },
    { label: "", key: "id", render: (v) => h("button", { type: "button", class: "btn ghost", text: "Delete", onclick: () => { alSet(alGet().filter((a) => a.id !== v)); route(); } }) },
  ], list)));
}

/* ====================================================== watchlist (stored in this browser) */
const WL_KEY = "mm-watchlist";
const wlGet = () => { try { return JSON.parse(localStorage.getItem(WL_KEY) || "[]").filter((s) => /^[A-Z0-9&_.\-]{1,30}$/.test(s)); } catch { return []; } };
const wlHas = (s) => wlGet().includes(s);
const wlToggle = (s) => { const w = wlGet(); const i = w.indexOf(s); if (i >= 0) w.splice(i, 1); else w.unshift(s); localStorage.setItem(WL_KEY, JSON.stringify(w.slice(0, 50))); return i < 0; };
function starBtn(sym) {
  const b = h("button", { type: "button", class: "star-btn", "aria-pressed": String(wlHas(sym)), "aria-label": "Add to watchlist", title: "Watchlist",
    onclick: () => { const on = wlToggle(sym); b.setAttribute("aria-pressed", String(on)); b.textContent = on ? "★ Watchlisted" : "☆ Watchlist"; toast(on ? "Added to watchlist" : "Removed from watchlist"); } });
  b.textContent = wlHas(sym) ? "★ Watchlisted" : "☆ Watchlist";
  return b;
}
async function wlQuotes(syms) {
  if (!syms.length || LIVE.on === false) return {};
  try { return (await api("/api/live/quotes?symbols=" + encodeURIComponent(syms.join(",")))).quotes || {}; } catch { return {}; }
}
function wlRows(syms, quotes, all) {
  const bySym = Object.fromEntries((all || []).map((x) => [x.symbol, x]));
  return syms.map((s) => {
    const q = quotes[s] || {}, r = bySym[s] || {};
    return moverRow({ symbol: s, price: q.ltp ?? r.price, change: q.change_pct ?? r.change, spark: r.spark }, s);
  });
}
function watchPanel(all) {
  const body = h("div", { class: "screen-list" });
  const syms = wlGet().slice(0, 6);
  if (!syms.length) body.append(h("p", { class: "small muted", style: { margin: 0 }, text: "Tap ☆ Watchlist on any stock page to track it here." }));
  else wlQuotes(syms).then((q) => body.replaceChildren(...wlRows(syms, q, all)));
  return h("div", { class: "glass card wl-panel" }, h("div", { class: "row between" }, h("h2", { class: "side-h", text: "Watchlist" }), h("a", { class: "link small", href: "#/watchlist", text: "All →" })), body);
}
async function pageWatchlist(main) {
  main.append(subnav("watchlist"), h("h1", { class: "page-title", text: "Watchlist" }));
  const syms = wlGet();
  if (!syms.length) { main.append(card(h("div", { class: "empty" }, h("div", { class: "big", text: "☆" }), h("h3", { text: "Your watchlist is empty" }),
    h("p", { class: "muted", text: "Search a company and tap ☆ Watchlist on its page." })))); return; }
  const list = h("div", { class: "glass mv-list" });
  main.append(h("p", { class: "page-sub", text: `${syms.length} stocks · prices from Kotak Neo · saved in this browser only` }), list);
  const all = await stocks().catch(() => []);
  const draw = async () => list.replaceChildren(...wlRows(syms, await wlQuotes(syms), all));
  await draw();
  if (LIVE.open) every(5000, draw);
}

/* ================================================================ explore */
async function pageExplore(main) {
  const home = await api("/api/home");
  if (!home.ready) return noStateBanner(main);
  const st = STATE.status || {};
  if (st.synthetic) main.append(h("div", { class: "banner warn", role: "note" }, h("strong", { text: "Demo mode." }),
    h("span", { text: " Prices are synthetic test data, not real NSE stocks. Point configs at NSE bhavcopy or Dhan data to use real prices." })));

  // left: movers + market mood + AI picks + all stocks · right: quick screens (drive the movers list)
  const all0 = await stocks();
  const movers = moversBlock(all0, `Close ${fmtDate(home.as_of)} · ${st.symbols || ""} stocks`);
  const colL = h("div"), colR = h("div", { class: "sticky side-col" }, screensPanel(all0, movers));
  main.append(h("div", { class: "split explore-split" }, colL, colR));
  main = colL;
  main.append(movers.el);

  const m = home.market || {};
  const regimeTxt = { up_calm: "Uptrend · calm", up_volatile: "Uptrend · volatile", down_calm: "Downtrend · calm", down_volatile: "Downtrend · volatile", unknown: "Warming up" };
  const box = h("div", { class: "chart-box" });
  const stat2 = (k, v, sub, sign) => h("div", { class: "mood-stat" }, h("div", { class: "k", text: k }), h("div", { class: "v num", text: v }), h("div", { class: "tiny " + cls(sign), text: sub }));
  main.append(section("Market mood", h("a", { href: "#/index/NIFTY200", text: "Live chart →" }), card(
    h("div", { class: "mood-row" },
      stat2("Nifty 200 (equal-weight)", num(m.index_level), spct(m.change_1d) + " today", m.change_1d),
      stat2("1 year", spct(m.change_1y), spct(m.change_1m) + " in 1 month", m.change_1y),
      stat2("Stocks above 200-DMA", pct(m.breadth, 0), m.breadth >= 0.5 ? "most in uptrends" : "most below trend", m.breadth - 0.5),
      stat2("Regime", regimeTxt[m.regime] || m.regime || "–", "volatility " + pct(m.volatility, 1), String(m.regime || "").startsWith("up") ? 1 : -1)),
    box)));
  chart(box, { points: (m.series || []).map((p) => ({ x: Date.parse(p.date), v: p.value })), height: 220, label: "Market index over the last year",
    href: LIVE.on === false ? null : "#/index/NIFTY200",
    lines: [{ key: "v", color: (m.change_1y || 0) >= 0 ? "var(--up)" : "var(--down)", area: true }], tip: (p) => [new Date(p.x).toDateString(), num(p.v)] });

  // today's setups
  const sc = home.scan || {};
  const setupsWrap = h("div");
  const gateOpen = sc.gate_open !== false && isNum(sc.threshold);
  main.append(section("AI picks for the next session", h("a", { href: "#/setups", text: "All setups →" }), setupsWrap));
  if (sc.signals && sc.signals.length) setupsWrap.append(h("div", { class: "grid g-2" }, sc.signals.map((x) => setupCard(x))));
  else setupsWrap.append(card(h("div", { class: "ai-status" },
    h("div", { class: "big", text: gateOpen ? "🛡️" : "⏸️" }),
    h("div", null,
      h("h3", { text: gateOpen ? "No buy setups after " + fmtDate(sc.decision_date) + "'s close" : "No-trade mode: the AI isn't suggesting any buys" }),
      h("p", { class: "muted small", text: gateOpen
        ? `The AI checked ${sc.candidates ?? "all"} stocks. None scored above the buy line (${Math.round(sc.threshold * 100)}/100). Staying out is a valid answer.`
        : "In testing on years it never saw, the AI's picks didn't beat simply holding every stock, so it has switched itself off rather than give you weak tips. It will switch back on automatically if a retrained model passes." }),
      howLink()))));
  if (sc.watch && sc.watch.length) {
    setupsWrap.append(h("div", { class: "row between", style: { margin: "18px 0 10px" } }, h("h3", { class: "small muted", style: { margin: 0 }, text: "ON WATCH · patterns showed up, but not buys" })),
      h("div", { class: "grid g-3" }, sc.watch.slice(0, 6).map((x) => setupCard(x, true))));
  }

  // all stocks (knowledge / model / track record live in AI Lab, so they are not repeated here)
  const all = await stocks();
  main.append(section("All stocks", null, card(table([
    { label: "Company", key: "symbol", render: (v) => h("span", { class: "row co-cell" }, avatar(v), h("span", null, h("strong", { class: "co-name", text: shortName(v) }), h("span", { class: "tiny muted co-sym", text: v }))) },
    { label: "Price", key: "price", fmt: (v) => inr(v) },
    { label: "1D", key: "change", fmt: spct, sign: true },
    { label: "1Y", key: "change_1y", fmt: spct, sign: true },
    { label: "RSI", key: "rsi", fmt: (v) => num(v, 0) },
    { label: "60D trend", key: "spark", render: (v) => sparkline(v) },
    { label: "Today", key: "setup", render: (v, r) => v === "signal" ? h("span", { class: "pill ok", text: "Setup " + pct(r.probability, 0) }) : v === "watch" ? h("span", { class: "pill warn", text: "Watch" }) : h("span", { class: "muted", text: "–" }) },
  ], all, { onRow: (r) => go("#/stock/" + r.symbol) }))));
}

function indexCard(label, value, sub, sign) {
  return h("div", { class: "glass index-card" }, h("div", { class: "label", text: label }), h("div", { class: "value num", text: value }),
    h("div", { class: "delta " + cls(sign), text: sub }));
}
function stockCard(r) {
  return h("a", { class: "glass stock-card", href: "#/stock/" + r.symbol },
    h("div", { class: "row" }, avatar(r.symbol), h("div", { style: { minWidth: 0 } }, h("div", { class: "name clamp", text: shortName(r.symbol) }), h("div", { class: "tiny muted", text: r.symbol + " · " + inrShort(r.turnover) + " traded" }))),
    h("div", null, h("div", { class: "price num", text: inr(r.price) }), h("div", { class: "small num " + cls(r.change), text: spct(r.change) })));
}
function paperHeadline(p) {
  const rs = p?.replay_signals || {};
  if (!rs.scored) return h("p", { class: "small muted", text: "No scored predictions yet. Run the replay or wait for live predictions to expire." });
  return h("div", { class: "stack" },
    h("div", { class: "row between" }, h("span", { class: "small muted", text: "Walk-forward signals scored" }), h("strong", { class: "num", text: rs.scored })),
    h("div", { class: "row between" }, h("span", { class: "small muted", text: "Hit rate" }), h("strong", { class: "num", text: pct(rs.hit_rate, 1) })),
    h("div", { class: "row between" }, h("span", { class: "small muted", text: "Avg net per trade" }), h("strong", { class: "num " + cls(rs.mean_net), text: spct(rs.mean_net) })),
    h("div", { class: "row between" }, h("span", { class: "small muted", text: "Paper portfolio CAGR" }), h("strong", { class: "num " + cls(p.replay_cagr), text: spct(p.replay_cagr) })));
}

function setupCard(x, compact = false) {
  const watch = x.kind === "watch";
  const ex = x.explanation || {};
  const body = [
    h("div", { class: "row between setup-top" },
      h("a", { class: "row setup-name", href: "#/stock/" + x.symbol }, avatar(x.symbol), h("div", { style: { minWidth: 0 } }, h("strong", { class: "clamp", text: shortName(x.symbol) }), h("div", { class: "tiny muted", text: x.symbol + " · " + inr(x.last_close) + " · " + (x.regime || "").replace("_", " ") }))),
      h("div", { class: "score-tag " + (watch ? "watch" : "buy"), title: "AI confidence (0-100)" }, h("strong", { text: Math.round((x.probability || 0) * 100) }), h("span", { text: watch ? "watch" : "buy" }))),
  ];
  if (!compact) {
    body.push(h("div", { class: "plan" },
      planCell("Entry (next open)", "≈ " + inr(x.last_close)), planCell("Stop", inr(x.stop)), planCell("Target", inr(x.target)), planCell("Qty · risk", `${x.qty} · ${inr(x.risk_rupees, 0)}`)));
  }
  body.push(h("div", { class: "chips" }, (ex.fired || []).slice(0, compact ? 2 : 5).map((f) => h("span", { class: "chip " + (f.verdict || ""), text: f.name }))));
  if (watch && ex.abstain_reasons?.length) body.push(h("p", { class: "tiny muted", style: { margin: 0 }, text: ex.abstain_reasons[0] }));
  if (!compact && !watch) body.push(h("p", { class: "small muted", style: { margin: 0 }, text: ex.summary }));
  body.push(h("div", { class: "setup-trade" }, tradeBtns({ kind: "equity", symbol: x.symbol, price: x.last_close })));
  return h("div", { class: "glass setup-card" }, ...body);
}
const planCell = (k, v) => h("div", null, h("div", { class: "k", text: k }), h("div", { class: "v num", text: v }));

/* ================================================================== stock */
const STOCK_PREFS = { range: "1D", kind: "line", e20: false, e50: true, e200: true };
// News monitor: NSE filings (official) + headlines, tagged (results, order win, deal...). Information only.
function newsList(n) {
  const when = (t) => new Date(t).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false });
  const item = (x) => h("div", { class: "news-item" + (x.routine ? " routine" : "") },
    h("div", { class: "row between wrap" }, h("span", { class: "tiny muted", text: `${x.source} · ${when(x.ts)}` }),
      h("span", { class: "row wrap", style: { gap: "4px" } }, ...(x.tags || []).map((t) => h("span", { class: "pill news-tag", text: t })))),
    x.link ? h("a", { class: "strong small", href: x.link, target: "_blank", rel: "noopener noreferrer", text: x.title }) : h("div", { class: "strong small", text: x.title }),
    x.text && x.text !== x.title ? h("div", { class: "tiny muted clamp", text: x.text }) : null);
  const ann = (n.announcements || []).filter((x) => !x.routine).slice(0, 6), hl = (n.headlines || []).slice(0, 8);
  if (!ann.length && !hl.length) return h("p", { class: "muted small", style: { margin: 0 }, text: (n.errors || []).join(" · ") || "No news in the last week." });
  return h("div", { class: "news-list" },
    ann.length ? h("div", { class: "small muted strong", text: "NSE filings" }) : null, ...ann.map(item),
    hl.length ? h("div", { class: "small muted strong", style: { marginTop: "8px" }, text: "Headlines" }) : null, ...hl.map(item),
    h("p", { class: "tiny muted", style: { margin: "8px 0 0" }, text: "Filings from NSE, headlines from Google News. Tags are keyword matches, not advice." }));
}
async function pageStock(main, symbol) {
  if (LIVE.on === null) await liveIndices();
  const liveR = ["1D", "1W"].includes(STOCK_PREFS.range) && LIVE.on !== false;
  if (!liveR && ["1D", "1W"].includes(STOCK_PREFS.range)) STOCK_PREFS.range = "1Y";
  const d = await api(`/api/stocks/${encodeURIComponent(symbol)}?range=${liveR ? "1M" : STOCK_PREFS.range}`);
  const evP = api(`/api/stocks/${encodeURIComponent(symbol)}/events`).then((r) => r.events || []).catch(() => []);
  const left = h("div");
  const right = h("div", { class: "sticky" });
  main.append(h("div", { class: "split" }, left, right));

  const up = (d.range_change ?? 0) >= 0;
  const priceEl = h("div", { class: "price-big num", text: inr(d.price) });
  const chgEl = h("div", { class: "num " + cls(d.change), text: `${spct(d.change)} today` }, h("span", { class: "muted small", text: liveR ? " · last close" : ` · ${spct(d.range_change)} over ${d.range}` }));
  const asOf = h("span", { text: "As of " + fmtDate(d.as_of) });
  left.append(card(
    h("div", { class: "stock-head" }, avatar(d.symbol, true), h("div", { style: { flex: 1, minWidth: 0 } }, h("h1", { text: shortName(d.symbol) }), h("div", { class: "row small muted wrap" }, h("span", { class: "pill", text: "NSE: " + d.symbol }), (COMPANIES[d.symbol] || {}).industry ? h("span", { text: COMPANIES[d.symbol].industry }) : null, asOf)), h("div", { class: "row wrap stock-actions" }, tradeBtns({ get price() { return parseFloat(priceEl.textContent.replace(/[^0-9.]/g, "")) || d.price; }, kind: "equity", symbol: d.symbol }), h("a", { class: "star-btn", href: "#/options/" + d.symbol, text: "🧠 Options" }), h("button", { type: "button", class: "star-btn", text: "🔔 Create alert", onclick: () => alertDialog(d.symbol, parseFloat(priceEl.textContent.replace(/[^0-9.]/g, "")) || d.price) }), starBtn(d.symbol))),
    priceEl, chgEl,
    (() => {
      // Chart block: range / candle / EMA changes redraw only the chart (no page reload).
      const box = h("div", { class: "chart-box" });
      const controls = h("div", { class: "chart-controls" });
      const ranges = [...(LIVE.on === false ? [] : ["1D", "1W"]), "1M", "3M", "6M", "1Y", "3Y", "5Y", "ALL"];
      const hist = { [d.range]: d };
      let liveSt = null, seq = 0;
      const isLive = () => ["1D", "1W"].includes(STOCK_PREFS.range) && LIVE.on !== false;
      const openExp = () => openChart({ kind: "stock", key: d.symbol, title: shortName(d.symbol), sub: "NSE: " + d.symbol,
        range: isLive() ? STOCK_PREFS.range : ["1M", "6M", "1Y", "3Y", "5Y"].includes(STOCK_PREFS.range) ? STOCK_PREFS.range : "1Y" });
      const flip = (fn) => () => { fn(); render(); };
      const drawControls = () => {
        const r = STOCK_PREFS.range;
        controls.replaceChildren(tabs(ranges.map((x) => [x, x]), r, (x) => { STOCK_PREFS.range = x; render(); }, "Chart range"),
          isLive() ? h("div", { class: "row wrap" },
            h("select", { class: "iv-select", "aria-label": "Candle interval", onchange: (e) => { CHART_PREFS.iv[r] = e.target.value; render(); } },
              ...(IV_FOR[r] || []).map((v) => h("option", { value: v, selected: v === (CHART_PREFS.iv[r] || IV_FOR[r][0]) ? true : null, text: IV_LABEL[v] }))),
            toggleBtn("kind", CHART_PREFS.candles, "Candles", flip(() => { CHART_PREFS.candles = !CHART_PREFS.candles; })),
            expandBtn(openExp))
            : h("div", { class: "toggles" },
              toggleBtn("kind", STOCK_PREFS.kind === "candle", "Candles", flip(() => { STOCK_PREFS.kind = STOCK_PREFS.kind === "candle" ? "line" : "candle"; })),
              toggleBtn("e20", STOCK_PREFS.e20, "EMA 20", flip(() => { STOCK_PREFS.e20 = !STOCK_PREFS.e20; })),
              toggleBtn("e50", STOCK_PREFS.e50, "EMA 50", flip(() => { STOCK_PREFS.e50 = !STOCK_PREFS.e50; })),
              toggleBtn("e200", STOCK_PREFS.e200, "EMA 200", flip(() => { STOCK_PREFS.e200 = !STOCK_PREFS.e200; })),
              LIVE.on === false ? null : expandBtn(openExp)));
      };
      const scrub = scrubHead(priceEl, chgEl, { when: (p) => isLive() && STOCK_PREFS.range === "1D" ? tm(p.x) : isLive() ? dm(p.x) + ", " + tm(p.x) : fmtDate(p.date) });
      const drawLive = async (my, quiet = false) => {
        try {
          const iv = CHART_PREFS.iv[STOCK_PREFS.range] || (IV_FOR[STOCK_PREFS.range] || [])[0];
          if (!quiet) box.classList.add("busy");
          const L = await api(`/api/live/stock/${encodeURIComponent(d.symbol)}?range=${STOCK_PREFS.range}&interval=${iv}`);
          if (my !== seq) return;
          let lastLtp = null;
          const showQ = (q, t) => {
            if (!isNum(q.ltp) || scrub.active()) return;
            setLive(priceEl, inr(q.ltp), lastLtp === null ? 0 : Math.sign(q.ltp - lastLtp));
            lastLtp = q.ltp;
            chgEl.className = "num " + cls(q.change);
            chgEl.replaceChildren(h("span", { text: chg(q) + " today" }), h("span", { class: "muted small", text: L.market_open ? " · live" : " · market closed" }));
            asOf.textContent = L.market_open ? "Live · updated " + new Date(t ? Date.parse(t.server_time) : Date.now()).toLocaleTimeString("en-IN", { hour12: false, timeZone: "Asia/Kolkata" }) : "Last session " + fmtDate(L.candles.session);
          };
          showQ(L.quote || {});
          liveSt = drawLiveChart(box, L, STOCK_PREFS.range, `${d.symbol} live ${STOCK_PREFS.range} chart`, { minimal: true, height: INLINE_H(), onScrub: scrub });
          startTicks("page", "stock", d.symbol, () => liveSt, showQ);
        } catch (e) { if (my === seq) { liveSt = null; box.replaceChildren(h("p", { class: "muted", text: "Live chart unavailable: " + e.message })); } }
        if (my === seq) box.classList.remove("busy");
      };
      const drawHist = async (my) => {
        let H = hist[STOCK_PREFS.range];
        if (!H) {
          box.classList.add("busy");
          try { H = hist[STOCK_PREFS.range] = await api(`/api/stocks/${encodeURIComponent(d.symbol)}?range=${STOCK_PREFS.range}`); }
          catch (e) { if (my === seq) { box.classList.remove("busy"); box.replaceChildren(h("p", { class: "muted", text: e.message })); } return; }
        }
        if (my !== seq) return;
        box.classList.remove("busy");
        const upH = (H.range_change ?? 0) >= 0;
        const lines = [];
        if (STOCK_PREFS.kind === "line") lines.push({ key: "close", color: upH ? "var(--up)" : "var(--down)", area: true, width: 2 });
        if (STOCK_PREFS.e20) lines.push({ key: "ema_20", color: "#5367ff", width: 1.3 });
        if (STOCK_PREFS.e50) lines.push({ key: "ema_50", color: "#e8a33d", width: 1.3 });
        if (STOCK_PREFS.e200) lines.push({ key: "ema_200", color: "#b05bd6", width: 1.3 });
        if (!lines.length) lines.push({ key: "close", color: "transparent", width: 0 });
        const evs = await evP;
        if (my !== seq) return;
        chgEl.replaceChildren(h("span", { text: `${spct(d.change)} today` }), h("span", { class: "muted small", text: ` · ${spct(H.range_change)} over ${H.range}` }));
        chgEl.className = "num " + cls(d.change);
        chart(box, { points: H.bars.map((b) => ({ ...b, x: Date.parse(b.date) })), key: "h" + H.range, lines, candles: STOCK_PREFS.kind === "candle", yFmt: (v) => num(v, 0),
          label: `${d.symbol} price chart`, lastTag: "close", lastColor: STOCK_PREFS.kind === "line" ? (upH ? "var(--up)" : "var(--down)") : null,
          minimal: true, height: INLINE_H(), tagFmt: (x) => new Date(x).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" }),
          onScrub: (p) => scrub(p, H.bars.length ? H.bars[0].close : null),
          markers: evs.map((e) => ({ x: Date.parse(e.date), label: e.title.startsWith("Price adj") ? "Adj." : e.title.startsWith("Dividend") ? "D" : "Split/bonus" })),
          tip: (p) => [fmtDate(p.date), `Close ${inr(p.close)}`, `O ${num(p.open)} H ${num(p.high)} L ${num(p.low)}`] });
      };
      function render() {
        const my = ++seq;
        drawControls();
        stopTicks("page"); clearInterval(pageTimer);
        if (isLive()) { drawLive(my); if (LIVE.open) every(60000, () => drawLive(my, true)); }
        else drawHist(my);
      }
      setTimeout(render);
      return [box, controls];
    })()));

  const st = d.stats || {};
  left.append(section("Performance", null, card(
    rangeBar("Today's low", "Today's high", st.low, st.high, d.price),
    rangeBar("52W low", "52W high", st.low_52w, st.high_52w, d.price),
    h("div", { class: "stats" },
      stat("Open", inr(st.open)), stat("Prev. close", inr(st.prev_close)), stat("Volume", num(st.volume, 0)),
      stat("Avg traded value (20D)", inrShort(st.avg_turnover_20)), stat("RSI (14)", num(st.rsi_14, 1)), stat("ATR % of price", pct(st.atr_pct)),
      stat("ADX", num(st.adx, 1)), stat("Volume vs 20D avg", num(st.vol_ratio_20) + "×"), stat("From 52W high", spct(st.dist_52w_high)),
      stat("1M return", spct(st.ret_1m)), stat("3M return", spct(st.ret_3m)), stat("1Y return", spct(st.ret_1y)),
      stat("Delivery %", pct(st.delivery_pct, 1)), stat("Market regime", (st.regime || "–").replace("_", " ")), stat("Data", "Split/bonus adjusted")))));

  const newsBox = h("div", null, h("p", { class: "muted small", style: { margin: 0 }, text: "Loading news…" }));
  left.append(section("News & filings", null, card(newsBox)));
  api(`/api/news/${encodeURIComponent(symbol)}`).then((n) => newsBox.replaceChildren(newsList(n))).catch((e) => newsBox.replaceChildren(h("p", { class: "muted small", text: e.message })));

  left.append(section("Techniques firing today", null, card(
    d.fired_today.length ? h("div", { class: "chips" }, d.fired_today.map((f) => h("a", { class: "chip " + (f.verdict || ""), href: "#/knowledge/" + f.id, text: `${f.name} · ${VERDICT_LABEL[f.verdict] || "untested"}` })))
      : h("p", { class: "muted small", style: { margin: 0 }, text: "No technique from the Knowledge Library fired on the last session (or the stock was filtered as illiquid)." }))));

  if (d.setup?.explanation) {
    const ex = d.setup.explanation;
    left.append(section("Why the app thinks this", null, card(
      h("p", { style: { marginTop: 0 }, text: ex.summary }),
      h("div", { class: "grid g-2" },
        h("div", null, h("h3", { class: "small muted", text: "RISKS" }), h("ul", { class: "reasons" }, ex.risks.map((r) => h("li", { text: r })))),
        h("div", null, h("h3", { class: "small muted", text: "INVALIDATION" }), h("ul", { class: "reasons" }, ex.invalidation.map((r) => h("li", { text: r }))))),
      table([{ label: "Technique", key: "name" }, { label: "Verdict", key: "verdict", render: verdictPill },
        { label: "In-sample avg", key: "is_mean_net", fmt: spct, sign: true }, { label: "Out-of-sample avg", key: "oos_mean_net", fmt: spct, sign: true },
        { label: "OOS trades", key: "oos_events" }], ex.fired))));
  }

  left.append(section("Past predictions for " + d.symbol, null, card(predTable(d.predictions, false))));

  // Events: splits / bonuses / other adjustments
  const evBox = h("div", null, loading());
  left.append(section("Corporate events", null, card(evBox)));
  evP.then((evs) => evBox.replaceChildren(evs.length ? h("div", { class: "ev-list" }, evs.map((e) =>
    h("div", { class: "ev-row" }, h("div", { class: "ev-date" }, h("strong", { text: fmtDate(e.date) })),
      h("div", null, h("div", { class: "strong", text: e.title }), h("div", { class: "small muted", text: e.detail }),
        h("div", { class: "tiny muted", text: e.source + (e.detected ? " · check the exact ratio on nseindia.com" : "") })))))
    : h("p", { class: "muted small", style: { margin: 0 }, text: "No splits, bonuses or other price adjustments since 2015." }),
    h("p", { class: "tiny muted", style: { margin: "12px 0 0" }, text: "Dividends and results dates aren't in the free NSE price files, so they aren't listed here." })));

  // Groww-style tabs: Overview (performance) · Technicals (techniques, why) · Predictions (ledger)
  const secs = [...left.querySelectorAll(":scope > section")];
  const tabOf = (sec) => { const t = sec.querySelector("h2")?.textContent || ""; return /Techniques|Why the app/.test(t) ? "tech" : /Past predictions/.test(t) ? "pred" : /Corporate events/.test(t) ? "events" : "overview"; };
  secs.forEach((sec) => (sec.dataset.tab = tabOf(sec)));
  const bar = h("nav", { class: "subnav stock-tabs", "aria-label": "Stock sections" });
  const show = (k) => {
    STOCK_PREFS.tab = k;
    secs.forEach((sec) => (sec.hidden = sec.dataset.tab !== k));
    bar.replaceChildren(...[["overview", "Overview"], ["tech", "Technicals"], ["events", "Events"], ["pred", "Predictions"]].map(([v, t]) =>
      h("a", { href: "#", "aria-current": v === k ? "page" : null, text: t, onclick: (e) => { e.preventDefault(); show(v); } })));
  };
  if (secs.length) { left.insertBefore(bar, secs[0]); show(STOCK_PREFS.tab || "overview"); }

  right.append(setupPanel(d));
}
const toggleBtn = (k, on, text, fn) => h("button", { type: "button", class: "toggle " + k, "aria-pressed": String(!!on), text, onclick: fn });
const stat = (k, v) => h("div", null, h("div", { class: "k", text: k }), h("div", { class: "v num", text: v }));
function rangeBar(l1, l2, lo, hi, cur) {
  const p = isNum(lo) && isNum(hi) && hi > lo ? Math.min(100, Math.max(0, ((cur - lo) / (hi - lo)) * 100)) : 50;
  return h("div", { class: "range-bar" }, h("div", { class: "lbls" }, h("span", { text: l1 }), h("span", { text: l2 })),
    h("div", { class: "track", role: "img", "aria-label": `Current price at ${p.toFixed(0)}% of the range` }, h("span", { class: "marker", style: { left: p + "%" } })),
    h("div", { class: "vals num" }, h("span", { text: inr(lo) }), h("span", { text: inr(hi) })));
}

/* Plain-language confidence meter: score 0-100 with the app's "buy line" marked. */
function confidenceMeter(p, line) {
  const v = Math.round((p || 0) * 100), l = isNum(line) ? Math.round(line * 100) : null;
  const pass = l !== null && v >= l;
  return h("div", { class: "conf" },
    h("div", { class: "row between" }, h("span", { class: "small muted", text: "AI confidence" }), h("strong", { class: "num " + (pass ? "up" : ""), text: v + " / 100" })),
    h("div", { class: "conf-track", role: "img", "aria-label": `Confidence ${v} out of 100` + (l !== null ? `, buy line ${l}` : "") },
      h("span", { class: "conf-fill" + (pass ? " pass" : ""), style: { width: v + "%" } }),
      l !== null ? h("span", { class: "conf-line", style: { left: l + "%" }, title: "Buy line" }) : null),
    h("div", { class: "row between tiny muted" }, h("span", { text: "0" }), l !== null ? h("span", { text: "Buy line " + l }) : h("span", { text: "No buy line today" }), h("span", { text: "100" })));
}
const howLink = () => h("a", { class: "link small", href: "#/how", text: "How does this work?" });

/* Score in plain words: "43% chance · About normal", with the normal chance and the buy line marked on the bar.
   p = calibrated chance (0-1), base = normal chance for any stock/moment, line = buy line (null = none). */
function scoreWord(p, base, line) {
  if (isNum(line) && p >= line) return ["great", "Above buy line"];
  if (!isNum(base)) return p >= 0.6 ? ["good", "Good"] : p >= 0.45 ? ["normal", "Average"] : ["bad", "Weak"];
  const d = (p - base) * 100;
  return d >= 8 ? ["great", "Much better than normal"] : d >= 3 ? ["good", "Better than normal"] : d > -3 ? ["normal", "About normal"] : ["bad", "Worse than normal"];
}
function scoreMeter(p, { base = null, line = null, what = "chance of profit" } = {}) {
  const v = Math.round((p || 0) * 100), b = isNum(base) ? Math.round(base * 100) : null, l = isNum(line) ? Math.round(line * 100) : null;
  const [k, word] = scoreWord(p || 0, base, line);
  const cap = b !== null ? `Normal is ${b}%. ` + (l !== null ? `Buy line ${l}%.` : "No buy line (practice mode).") : l !== null ? `Buy line ${l}%.` : "";
  return h("div", { class: "score", title: `${v}% ${what}. ${cap}` },
    h("div", { class: "score-top" }, h("span", { class: "score-num " + (k === "bad" ? "down" : k === "normal" ? "" : "up") }, String(v), h("small", { text: "% " + what })),
      h("span", { class: "score-word " + k, text: word })),
    h("div", { class: "score-track", role: "img", "aria-label": `${v}% ${what}, ${word}. ${cap}` },
      b !== null ? h("span", { class: "score-tick", style: { left: b + "%" }, title: "Normal chance " + b + "%" }) : null,
      l !== null ? h("span", { class: "score-tick buy", style: { left: l + "%" }, title: "Buy line " + l + "%" }) : null,
      h("span", { class: "score-dot", style: { left: Math.min(98, Math.max(2, v)) + "%" } })),
    h("div", { class: "score-legend" }, h("span", { text: "0%" }), cap ? h("span", { text: (b !== null ? "| = normal " + b + "%" : "") + (l !== null ? "  ▮ = buy line " + l + "%" : "") }) : null, h("span", { text: "100%" })));
}

function setupPanel(d) {
  const x = d.setup;
  const panel = h("div", { class: "glass card" });
  panel.append(h("div", { class: "row between" }, h("h2", { style: { margin: 0, fontSize: "18px" }, text: "AI view" }), h("span", { class: "pill", text: "Scan " + fmtDate(d.scan_date) })));
  if (d.in_universe === false) {
    panel.append(h("div", { class: "empty compact" }, h("div", { class: "big", text: "🔍" }), h("h3", { text: "Not scanned by the AI" }),
      h("p", { class: "small muted", text: "The AI checks the Nifty 200 each evening. Charts and prices here are real; there is just no AI opinion for this company." })),
      h("a", { class: "btn ghost block", href: "#/journal?symbol=" + d.symbol, text: "Log a trade manually" }), h("div", { style: { marginTop: "10px", textAlign: "center" } }, howLink()));
    return panel;
  }
  if (!x) {
    panel.append(h("div", { class: "empty compact" }, h("div", { class: "big", text: "😴" }), h("h3", { text: "Nothing interesting today" }),
      h("p", { class: "small muted", text: "None of the tested trading patterns appeared on this stock in the last session, so the AI has no opinion." })),
      h("a", { class: "btn ghost block", href: "#/journal?symbol=" + d.symbol, text: "Log a trade manually" }), h("div", { style: { marginTop: "10px", textAlign: "center" } }, howLink()));
    return panel;
  }
  const watch = x.kind === "watch";
  const linkedPred = (d.predictions || []).find((p) => p.decision_date === d.scan_date && p.mode === "live");
  panel.append(h("div", { class: "verdict-box " + (watch ? "watch" : "buy") },
    h("div", { class: "verdict-t", text: watch ? "👀 Watch only, not a buy" : "✅ Possible buy setup" }),
    h("div", { class: "small", text: watch
      ? (isNum(x.threshold) ? "Some patterns showed up, but the AI isn't confident enough to suggest buying." : "Some patterns showed up, but the AI is in 'no-trade' mode: in testing, its picks didn't beat the market, so it suggests nothing.")
      : `In past tests, setups like this ended in profit about ${pct(x.probability, 0)} of the time (after costs).` })),
    scoreMeter(x.probability, { line: x.threshold, what: "chance of profit" }));
  if (!watch) panel.append(h("div", { class: "plan", style: { gridTemplateColumns: "1fr 1fr" } },
    planCell("Buy around", inr(x.last_close)), planCell("Stop-loss (exit if below)", inr(x.stop)),
    planCell("Target", inr(x.target)), planCell("Quantity", x.qty),
    planCell("Money needed", inr(x.position_value, 0)), planCell("Max loss if stopped", inr(x.risk_rupees, 0)),
    planCell("Hold for up to", x.horizon_days + " days"), planCell("Costs (both ways)", pct(x.est_round_trip_cost_pct))));
  if (watch && x.explanation?.abstain_reasons?.length) panel.append(h("details", { class: "why" }, h("summary", { text: "Why not a buy?" }),
    h("ul", { class: "reasons" }, x.explanation.abstain_reasons.map((r) => h("li", { text: r })))));
  if (linkedPred && !watch) {
    const decided = linkedPred.decision;
    panel.append(h("hr", { class: "sep" }));
    if (decided) panel.append(h("p", { class: "small", text: `You marked this as ${decided}.` }));
    const decide = async (action) => {
      const reason = action === "skipped" ? (prompt("Why are you skipping it? (optional)") || "") : "";
      try { await api("/api/decisions", { method: "POST", body: JSON.stringify({ prediction_id: linkedPred.id, action, reason }) }); toast("Saved: " + action); route(); }
      catch (e) { toast(e.message, true); }
    };
    panel.append(h("div", { class: "btn-row" },
      h("button", { type: "button", class: "btn primary", onclick: () => decide("taken"), text: "I'll take it" }),
      h("button", { type: "button", class: "btn ghost", onclick: () => decide("skipped"), text: "Skip" })));
    panel.append(h("a", { class: "btn ghost block", style: { marginTop: "10px" }, href: `#/journal?symbol=${d.symbol}&pred=${linkedPred.id}&price=${x.last_close}&qty=${x.qty}`, text: "Log my actual fill" }));
  }
  panel.append(h("p", { class: "tiny muted", style: { margin: "12px 0 0" } }, h("span", { text: "Not advice. You place every order yourself. " }), howLink()));
  return panel;
}

function predTable(rows, withSymbol = true, opts = {}) {
  const cols = [
    { label: "Date", key: "decision_date", fmt: fmtDate },
    withSymbol ? { label: "Stock", key: "symbol", render: (v) => h("a", { class: "row", href: "#/stock/" + v }, avatar(v), h("strong", { text: v })) } : null,
    { label: "Type", key: "kind", render: (v, r) => h("span", { class: "pill " + (v === "signal" ? "ok" : ""), text: (v === "signal" ? "Signal" : "Watch") + (r.mode === "replay" ? " · replay" : "") }) },
    { label: "Probability", key: "probability", fmt: (v) => pct(v, 0) },
    { label: "Close", key: "last_close", fmt: (v) => inr(v) },
    { label: "Stop", key: "stop", fmt: (v) => inr(v) },
    { label: "Outcome", key: "net_return", fmt: (v) => (isNum(v) ? spct(v) : "pending"), sign: true },
    { label: "Exit", key: "exit_reason", fmt: (v) => v || "–" },
    { label: "Decision", key: "decision", fmt: (v) => v || "–" },
  ].filter(Boolean);
  return table(cols, rows, { tall: true, empty: "No predictions recorded yet", ...opts });
}

/* ================================================================= setups */
const SETUP_PREFS = { mode: "replay", kind: "signal" };
async function pageSetups(main) {
  const [scan, paper] = await Promise.all([api("/api/scan"), api("/api/paper")]);
  main.append(subnav("setups"));
  main.append(h("h1", { class: "page-title", text: "Setups & track record" }),
    h("p", { class: "page-sub", text: "Every prediction is stored immutably and scored when its horizon ends - including the bad ones." }));
  if (!scan.decision_date) return noStateBanner(main);
  main.append(section(`Evening scan · ${fmtDate(scan.decision_date)}`, h("span", { class: "pill " + (scan.gate_open ? "ok" : "warn"), text: scan.gate_open ? `Gate open at ${pct(scan.threshold, 0)}` : "Gate closed" }),
    scan.signals.length ? h("div", { class: "grid g-2" }, scan.signals.map((x) => setupCard(x)))
      : card(h("p", { class: "muted", style: { margin: 0 }, text: `No signals today. ${scan.candidates} candidates were checked; see the watchlist below for why each was rejected.` })),
    scan.watch.length ? h("div", { style: { marginTop: "16px" } }, card(table([
      { label: "Stock", key: "symbol", render: (v) => h("a", { class: "row", href: "#/stock/" + v }, avatar(v), h("strong", { text: v })) },
      { label: "Probability", key: "probability", fmt: (v) => pct(v, 0) },
      { label: "Techniques", get: (r) => r.explanation.fired.map((f) => f.name).join(", "), render: (v) => h("span", { class: "small", text: v, style: { display: "block", whiteSpace: "normal", minWidth: "220px", textAlign: "left" } }) },
      { label: "Why not a signal", get: (r) => r.explanation.abstain_reasons.join("; "), render: (v) => h("span", { class: "small muted", text: v, style: { display: "block", whiteSpace: "normal", minWidth: "200px", textAlign: "left" } }) },
    ], scan.watch))) : null));

  // paper portfolio
  const block = paper[SETUP_PREFS.mode] || {};
  const head = h("div", { class: "row wrap", style: { gap: "12px" } },
    tabs([["replay", "Walk-forward replay"], ["live", "Live (forward)"]], SETUP_PREFS.mode, (v) => { SETUP_PREFS.mode = v; route(); }, "Track record mode"),
    tabs([["signal", "Signals"], ["watch", "Watchlist"]], SETUP_PREFS.kind, (v) => { SETUP_PREFS.kind = v; route(); }, "Prediction type"));
  main.append(section("Track record", null, head));
  const sig = block.signals || {}, w = block.watch || {};
  main.append(h("div", { class: "grid g-4", style: { marginBottom: "18px" } },
    indexCard("Signals scored", `${sig.scored ?? 0} / ${sig.n ?? 0}`, "hit rate " + pct(sig.hit_rate, 1), sig.mean_net),
    indexCard("Avg net per signal", spct(sig.mean_net), "after Dhan costs + slippage", sig.mean_net),
    indexCard("Watchlist avg (rejected)", spct(w.mean_net), "hit rate " + pct(w.hit_rate, 1), w.mean_net),
    indexCard("Brier score", num(block.brier, 4), "lower is better (0.25 = coin flip)", isNum(block.brier) ? 0.25 - block.brier : null)));
  const port = block.portfolio;
  if (port) {
    const box = h("div", { class: "chart-box" });
    const m = port.metrics || {};
    main.append(section("Paper portfolio following every signal", null, card(
      h("div", { class: "row wrap small", style: { gap: "18px" } },
        h("span", null, "CAGR ", h("strong", { class: cls(m.cagr), text: spct(m.cagr) })), h("span", null, "Max drawdown ", h("strong", { class: "down", text: pct(m.max_drawdown, 1) })),
        h("span", null, "Sharpe ", h("strong", { text: num(m.sharpe) })), h("span", null, "Trades ", h("strong", { text: port.trades?.trades ?? 0 })),
        h("span", null, h("span", { class: "swatch", style: { display: "inline-block", width: "12px", height: "3px", background: "var(--brand)" } }), " Portfolio  ",
          h("span", { class: "swatch", style: { display: "inline-block", width: "12px", height: "3px", background: "#e8a33d" } }), " Benchmark")),
      box)));
    chart(box, { points: port.equity.map((p) => ({ x: Date.parse(p.date), e: p.equity, b: p.benchmark })), height: 280, yFmt: (v) => "₹" + Math.round(v / 1000) + "k", label: "Paper portfolio equity",
      lines: [{ key: "b", color: "#e8a33d", width: 1.4 }, { key: "e", color: "var(--brand)", area: true }], tip: (p) => [new Date(p.x).toDateString(), "Portfolio " + inr(p.e, 0), "Benchmark " + inr(p.b, 0)] });
  }
  if (block.calibration?.length) {
    main.append(section("Are the probabilities honest?", null, card(h("div", { class: "grid g-2" },
      reliabilityChart(block.calibration, "Calibration of recorded predictions"),
      h("div", { class: "small" }, h("p", { text: "Each dot groups predictions with similar probabilities. If the app is honest, dots sit on the dashed diagonal: predictions of 60% should win about 60% of the time." }),
        h("p", { class: "muted", text: "Bigger dots = more predictions. Points far below the line mean the app was over-confident." }))))));
  }
  const preds = await api(`/api/predictions?mode=${SETUP_PREFS.mode}&kind=${SETUP_PREFS.kind}&limit=400`);
  main.append(section("Prediction ledger", h("span", { class: "small muted", text: `${preds.length} shown` }), card(predTable(preds))));
}

/* ============================================================== option chain + AI chance of profit */
async function pageOptions(main, key) {
  key = (key || "NIFTY").toUpperCase();
  const st = { expiry: null };
  const head = h("div"), box = h("div", null, loading()), info = h("div");
  main.append(h("div", { class: "row between wrap" },
      h("div", null, h("h1", { class: "page-title", text: `${COMPANIES[key] ? shortName(key) : key} option chain + AI` }),
        h("p", { class: "page-sub", style: { margin: 0 }, text: "Under every option price: the AI's chance that buying it now is in profit at 15:15, after charges." })),
      h("form", { class: "row", onsubmit: (e) => { e.preventDefault(); const v = e.target.q.value.trim().toUpperCase(); if (v) go("#/options/" + encodeURIComponent(v)); } },
        h("input", { name: "q", class: "opt-search", placeholder: "NIFTY, BANKNIFTY, RELIANCE…", "aria-label": "Underlying", value: key }),
        h("button", { class: "btn primary", type: "submit", text: "Show" }))),
    h("div", { class: "chips", style: { margin: "10px 0" } }, ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "SBIN", "TCS"]
      .map((k) => h("a", { class: "chip" + (k === key ? " validated" : ""), href: "#/options/" + k, text: k }))),
    info, card(head, box));
  const load = async () => {
    let d;
    try { d = await api(`/api/options/${encodeURIComponent(key)}${st.expiry ? "?expiry=" + st.expiry : ""}`, { noCache: true }); }
    catch (e) { box.replaceChildren(h("p", { class: "muted", text: e.message })); return; }
    const c = d.chain, ai = d.ai, ex = d.exam || {};
    st.expiry = c.expiry;
    head.replaceChildren(
      h("div", { class: "row between wrap" },
        h("div", { class: "small muted", text: c.source === "live" ? "● Live from Kotak Neo" : `Market closed · NSE end-of-day file for ${fmtDate(c.as_of)}` }),
        h("div", { class: "exp-row" }, (c.expiries || []).slice(0, 8).map((e) => h("button", { type: "button", class: "exp-chip", "aria-pressed": String(e === c.expiry),
          text: new Date(e + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" }), onclick: () => { st.expiry = e; load(); } })))),
      ...(d.note ? [h("p", { class: "tiny muted", text: d.note })] : []));
    const cal = (ex.calibration_test || {}).ai_better;
    const pill = (k, t) => h("span", { class: "ai-chance " + k, text: t });
    info.replaceChildren(h("div", { class: "glass card ai-status block" + (ai.available ? " ok" : "") },
      ai.available
        ? h("p", { class: "small", style: { margin: 0 }, text: `AI direction score for ${key}: ${isNum(ai.score) ? Math.round(ai.score * 100) + "/100" : "not scored yet (using normal chances)"} · ${ai.minutes_left} min to 15:15 · typical move by then ±${pct(ai.expected_move_1sd, 2)}. Hover a % for breakeven, IV and the average result per lot.` })
        : h("p", { class: "small", style: { margin: 0 }, text: "🕘 " + ai.reason + " Right now you see the plain option chain." }),
      h("div", { class: "howto" },
        h("div", null, h("b", null, "How to read ", pill("good", "55% ▲")), "Under each price: the chance that buying this option now shows a profit at 15:15, after charges and time decay."),
        h("div", null, h("b", null, pill("good", "≥ 50%"), " ", pill("mid", "35–50%"), " ", pill("low", "< 35%")), "Green = profit more likely than not. Most options are orange/red: buying options loses on most days."),
        h("div", null, h("b", { text: "▲ / ▼" }), "Better / worse than the plain maths chance without the AI's view of where the price is heading."),
        h("div", null, h("b", { text: "Click a price" }), "Opens that option's own chart (live in market hours).")),
      h("p", { class: "tiny muted", style: { margin: "8px 0 0" }, text: `How honest is it? On unseen months the AI's move estimates were ${cal === true ? "slightly better than" : cal === false ? "NOT better than" : "not yet checked against"} plain maths` +
        (isNum(ex.auc_test) ? ` (direction skill ${(ex.auc_test * 100).toFixed(1)}/100, 50 = coin toss)` : "") +
        ". Assumes IV stays the same till 15:15; includes brokerage, STT, exchange fees, GST and 0.3% slippage per side. A guide, not advice." })));
    const keep = box.querySelector(".chain-wrap")?.scrollTop;
    box.replaceChildren(optionChain(c));
    const toSpot = (tries = 0) => {
      const s = box.querySelector(".spot-row"), w = box.querySelector(".chain-wrap");
      if (!w) return;
      if (!w.isConnected || !w.clientHeight) { if (tries < 40) setTimeout(() => toSpot(tries + 1), 50); return; }
      w.scrollTop = isNum(keep) ? keep : s ? Math.max(0, s.offsetTop - w.clientHeight / 2) : 0;
    };
    toSpot();
  };
  await load();
  if (LIVE.open) every(15000, load);
}

/* ============================================================== F&O intraday radar */
const planName = (k) => {
  if (!k) return "";
  const i = k.indexOf("_"), side = k.slice(0, i), ex = k.slice(i + 1);
  const exit = ex === "close" ? "hold to 15:15" : ex.replace(/^s(\d)(\d)_t(\d)(\d)$/, (_, a, b, c, e) => `stop ${a}.${b}% · target ${c}.${e}%`);
  return (side === "long" ? "Buy" : "Sell") + " · " + exit;
};
function strategyExam(s) {
  const g = s.gate || {}, ch = s.chosen ? s.variants[s.chosen] : null, ba = s.before_after || {};
  const rows = Object.entries(s.variants).map(([k, v]) => ({ k, ...v }));
  const money = (st) => st && st.trades ? spct(st.mean_net, 3) : "–";
  const tbl = table([
    { label: "Trade plan", key: "k", fmt: (k) => planName(k) + (k === s.chosen ? "  ← picked" : "") },
    { label: "Practice months: avg per trade", key: "validation", fmt: money },
    { label: "Trades", key: "validation", fmt: (st) => st?.trades || 0 },
    { label: "Exam months: avg per trade", key: "test", fmt: money },
    { label: "Exam trades", key: "test", fmt: (st) => st?.trades || 0 },
    { label: "Exam win rate", key: "test", fmt: (st) => st?.trades ? pct(st.win_rate, 0) : "–" }], rows);
  const b1 = ba.v1 || {}, b2 = ba.v1_events || {}, tt = ch?.test || {};
  const cmp = table([{ label: "", key: "k" }, { label: "Radar v1", key: "a" }, { label: "+ events calendar", key: "b" }, { label: "+ trade plans (picked)", key: "c" }], [
    { k: "Ranking skill on exam (50 = coin toss)", a: isNum(b1.auc) ? (b1.auc * 100).toFixed(1) : "–", b: isNum(b2.auc) ? (b2.auc * 100).toFixed(1) : "–", c: isNum(ch?.auc_test) ? (ch.auc_test * 100).toFixed(1) : "–" },
    { k: "Top picks win rate", a: pct(b1.hit_rate_top10, 0) + " vs " + pct(b1.hit_rate_all, 0), b: pct(b2.hit_rate_top10, 0) + " vs " + pct(b2.hit_rate_all, 0), c: tt.trades ? pct(tt.win_rate, 0) : "–" },
    { k: "Avg per trade after costs", a: spct(b1.top10_mean_net, 3), b: spct(b2.top10_mean_net, 3), c: tt.trades ? spct(tt.mean_net, 3) : "–" },
    { k: "Costs per round trip", a: pct(b1.costs_round_trip, 3) + " (cash)", b: pct(b2.costs_round_trip, 3) + " (cash)", c: pct(s.costs_round_trip, 3) + " (futures)" },
    { k: "Buy line", a: b1.gate_open ? "ON" : "off", b: b2.gate_open ? "ON" : "off", c: g.open ? "ON" : "off" }]);
  return section("Radar v2: smarter trade plans — before vs after", null, card(
    h("div", { class: "verdict-box " + (g.open ? "buy" : "watch") },
      h("div", { class: "verdict-t", text: g.open ? "✅ A trade plan passed the exam" : "🛑 Still no edge after costs — practice mode stays on" }),
      h("div", { class: "small", text: g.open
        ? `Plan "${planName(s.chosen)}", max ${s.max_per_day} a day: on months it never saw it made ${spct(tt.mean_net, 3)} per trade after futures costs (${tt.trades} trades).`
        : (ch ? `We tried ${rows.length} ways to trade the radar (buy/sell futures, with and without stop-loss/target, max ${s.max_per_day} a day, skipping banned stocks). ` +
            `The best on the practice months was "${planName(s.chosen)}", but on the exam months it made ${spct(tt.mean_net, 3)} per trade (${tt.trades} trades). ` : "No plan made money even on the practice months. ") +
          "So the app still shows scores only as practice, not as trades." })),
    h("p", { class: "small muted", text: "Same exam months for every column. Scores on each row now also show ▲ Buy / ▼ Sell chances for these plans and ⚠ warnings (results day, ex-date, F&O ban, RBI/Budget day)." }),
    cmp,
    h("details", { class: "why" }, h("summary", { text: `All ${rows.length} trade plans tested` }),
      h("p", { class: "tiny muted", text: "A plan is picked only on the practice (validation) months; the exam months then decide. Showing every plan's exam result so nothing is hidden — don't pick the best exam row yourself, that would be cheating with hindsight." }),
      tbl),
    h("p", { class: "tiny muted", text: `Futures costs ${pct(s.costs_round_trip, 3)} per round trip on a ₹${num(s.position / 100000, 0)} lakh position (brokerage, STT, exchange, SEBI, stamp, GST, 0.02% slippage per side). Stop/target: if one 5-min candle touches both, the stop is assumed hit first. Futures priced from the stock's own candles.` })));
}

async function pageRadar(main) {
  main.append(h("h1", { class: "page-title", text: "Intraday radar · F&O stocks" }),
    h("p", { class: "page-sub", text: "For every F&O stock, the AI's % chance that buying now and selling at 15:15 beats intraday charges. It reads price, volume, VWAP, NIFTY and sector moves, yesterday's futures OI, FII/DII positions and India VIX." }));
  let d;
  try { d = await api("/api/fo-radar", { noCache: true }); } catch (e) {
    main.append(card(h("p", { class: "muted", style: { margin: 0 }, text: "Model not trained yet. Run: uv run marketmind fo-model" }))); return;
  }
  const m = d.model, t = m.test || {}, g = m.gate || {}, rad = d.radar;
  const line = g.open ? g.threshold : null;
  const auc = t.auc;
  main.append(h("div", { class: "glass card ai-status block " + (g.open ? "ok" : "") },
    h("h3", { style: { marginTop: 0 }, text: g.open ? "✅ The radar passed its exam" : "🛑 Practice mode: watch the scores, don't trade on them" }),
    h("p", { class: "small", style: { margin: "0 0 6px" }, text: g.open
      ? `On months it never saw, stocks above the buy line beat costs more often than normal.`
      : `On ${fmtDate(m.periods.test[0])} – ${fmtDate(m.periods.test[1])} (months the AI never saw), its top picks beat costs ${pct(t.hit_rate_top10, 0)} of the time vs ${pct(t.hit_rate_all, 0)} normally — better, but after charges they still made about ₹0. So there is no buy line.` }),
    g.open ? h("p", { class: "small", style: { margin: 0 }, text: `Buy line: ${Math.round(line * 100)}%. On the exam, stocks above it averaged ${spct(t.buy_line_picks.mean_net, 3)} per trade after costs (${t.buy_line_picks.trades} trades, won ${pct(t.buy_line_picks.win_rate, 0)}).` }) : null,
    h("div", { class: "howto" },
      h("div", null, h("b", { text: "📊 The %" }), `Chance the stock is up by more than charges (${pct(m.costs_round_trip, 2)}) at 15:15 if you buy at the next 5-min candle.`),
      h("div", null, h("b", { text: `| Normal = ${pct(t.hit_rate_all, 0)}` }), "How often any F&O stock does that on a random day. Above it = AI likes it more than average."),
      h("div", null, h("b", { text: "▮ Buy line" }), g.open ? `Only scores above ${Math.round(line * 100)}% made money on the exam.` : "Hidden now: no level made money on the exam. Treat every score as practice."),
      h("div", null, h("b", { text: "✓ / ✗ Result" }), "Market closed: shows what really happened at 15:15 that day, so you can judge the radar yourself.")),
    h("div", { style: { marginTop: "8px" } }, howLink())));

  // Exam detail: deciles
  const dec = t.deciles || [];
  const decTbl = table([{ label: "Score group", key: "bucket", fmt: (v) => v === 10 ? "10 (highest)" : v === 1 ? "1 (lowest)" : v },
    { label: "Avg score", key: "avg_score", fmt: (v) => Math.round(v * 100) }, { label: "Went up > costs", key: "hit_rate", fmt: (v) => pct(v, 1) },
    { label: "Avg after costs", key: "avg_net", fmt: (v) => spct(v, 3), sign: true }, { label: "Moments", key: "n", fmt: (v) => num(v, 0) }], [...dec].reverse());

  // Live / replay list
  const box = h("div");
  const refresh = h("button", { type: "button", class: "btn", text: LIVE.open ? "↻ Score now" : "↻ Replay last session", onclick: async () => {
    refresh.disabled = true; refresh.textContent = "Scoring… (1–3 min live)";
    try { rad2 = (await api("/api/fo-radar/refresh", { method: "POST" })).radar; draw(); } catch (e) { toast(e.message, true); }
    refresh.disabled = false; refresh.textContent = LIVE.open ? "↻ Score now" : "↻ Replay last session";
  } });
  let rad2 = rad, tsel = null;
  const draw = () => {
    if (!rad2 || !rad2.times) { box.replaceChildren(h("p", { class: "muted", text: (rad2 && rad2.message) || "No scores yet. Click the button to score." })); return; }
    if (!rad2.times.includes(tsel)) tsel = rad2.times[rad2.times.length - 1];
    const rows = rad2.by_time[tsel] || [];
    const vline = g.open ? line : g.validation_threshold;
    const rs = rad2.replay_summary;
    box.replaceChildren(
      h("div", { class: "row between wrap", style: { marginBottom: "10px" } },
        h("div", { class: "small muted", text: (rad2.mode === "live" ? "● Live · " : "Replay of ") + fmtDate(rad2.date) + (rad2.mode === "replay" ? " (market closed: showing what the radar said and what happened)" : "") }),
        tabs(rad2.times.map((x) => [x, x]), tsel, (x) => { tsel = x; draw(); }, "Decision time")),
      rs ? h("p", { class: "small", text: `That day, ${rs.above_validation_line} stock(s) crossed the line${isNum(rs.hit_rate) ? `; ${pct(rs.hit_rate, 0)} of them closed above costs, average ${spct(rs.avg_net, 2)} after costs` : ""}. One day proves nothing — see the exam above.` }) : null,
      h("div", { class: "radar-list" }, rows.slice(0, 40).map((c) => {
        const o = c.outcome;
        return h("div", { class: "glass radar-row" + (vline && c.score >= vline ? " hot" : "") },
          h("div", { class: "radar-name" }, h("a", { class: "row", href: "#/stock/" + c.symbol }, avatar(c.symbol), h("div", null, h("strong", { text: shortName(c.symbol) }),
            h("div", { class: "tiny muted", text: `${c.symbol} · ${inr(c.price)} · ${spct(c.ret_open)} today${c.lot ? " · lot " + c.lot : ""} · ` }, h("a", { href: "#/options/" + c.symbol, text: "options" })))),
            tradeBtns({ kind: "equity", symbol: c.symbol, price: c.price, product: "MIS" }, true)),
          h("div", { class: "radar-meter" }, scoreMeter(c.score, { base: t.hit_rate_all, line: g.open ? line : null, what: "chance" })),
          h("div", { class: "tiny muted radar-why" },
            (c.warn || []).length ? h("div", { class: "warn-row" }, c.warn.map((w) => h("span", { class: "pill warn", text: "⚠ " + w }))) : null,
            h("div", { text: c.reasons.join(" · ") || "–" }),
            rangeLine(c.range),
            c.plans ? h("div", { class: "plan-mini" }, ["long", "short"].filter((s) => c.plans[s]).map((s) => {
              const pl = c.plans[s];
              return h("span", { class: "plan-chip " + (pl.above ? "on" : ""), title: `${s === "long" ? "Buy" : "Sell"} futures plan (${planName(pl.variant)}): ${pct(pl.p, 0)} chance of profit after costs` + (pl.stop ? `, stop ${inr(pl.stop)}, target ${inr(pl.target)}` : "") },
                (s === "long" ? "▲ Buy " : "▼ Sell ") + pct(pl.p, 0));
            })) : null),
          o ? h("div", { class: "radar-res num " + cls(o.net) }, (o.hit ? "✓ " : "✗ ") + spct(o.fwd, 2) + " by 15:15", h("small", { text: o.hit ? "beat costs" : "didn't beat costs" }))
            : h("div", { class: "tiny muted", text: `Plan: entry ≈ ${inr(c.plan.entry)}, stop ${inr(c.plan.stop)} (−${pct(c.plan.risk_pct, 1)}), exit by 15:15` }));
      })),
      h("p", { class: "tiny muted", text: `Showing top 40 of ${rows.length}. Scores predict the stock (cash/futures) price, not option profit: options also lose value with time and IV changes.` }));
  };
  main.append(section("Scores", h("div", { class: "row" }, refresh), card(box)));
  if (d.strategy) main.append(strategyExam(d.strategy));
  draw();
  main.append(section("The exam in detail (unseen period)", null, card(
    h("p", { class: "small muted", style: { marginTop: 0 }, text: "All decision moments split into 10 equal groups by score. If the AI is useful, higher groups should go up more often and earn more." }), decTbl)));
  const imp = (m.importance || []).slice(0, 12);
  if (imp.length) main.append(section("What the AI looks at most", null, card(hbars(imp.map((x) => ({ label: x.feature, value: x.auc_drop })), (v) => num(v * 100, 2)),
    h("p", { class: "tiny muted", text: "How much the exam score drops when that input is scrambled." }))));
  main.append(h("p", { class: "tiny muted", text: `Trained on ${num(m.samples.train, 0)} moments (${fmtDate(m.periods.train[0])}–${fmtDate(m.periods.train[1])}), tuned on ${num(m.samples.validation, 0)}, examined on ${num(m.samples.test, 0)}; ${m.symbols} stocks, ${m.n_features} inputs, costs ${pct(m.costs_round_trip, 2)} per round trip. Simulation, not advice. The app never places orders.` }));
}

/* ============================================================== live paper trading */
const RULES = {
  exam_rule: ["📏 Exam rule", "A stock whose Buy or Sell chance crosses its line, max 3 a day. 1% stop loss, 2% target, no results/ex-date/ban stocks. Since 28 Oct: about ₹5 lakh per trade (equal money)."],
  top8: ["🏆 Top 8 at 10:15", "Up to 8 stocks the AI likes most at 10:15, only if its chance beats normal; 1% stop, 2% target. Since 28 Oct: max 4 buys and 4 sells (no one-way bets) and about ₹5 lakh per trade."],
  overnight: ["🌙 Overnight 5", "At 15:21 buy futures in the 5 F&O stocks with the best average overnight move (15:25 → 9:20) over the last 20 nights; sell at 9:20 next morning. Exam (Aug 2025–Oct 2026): +0.13% a night after charges, 64% of nights up, 12 of 14 months up. Worst night −6%."],
  strangle: ["🛡 NIFTY strangle", "Two sessions before the weekly expiry, at 15:21 sell a NIFTY call and put about 1.5× the expected move away, held to expiry. Options usually price bigger moves than happen. Exam: +₹1,491 per lot a week, 90% of weeks up. Worst week −₹18,300 per lot."],
  intraday_sell: ["🔻 Intraday strangle", "At 10:15 sell a NIFTY and a BANKNIFTY call + put about 1× the expected move away; buy back if the pair costs 40% more, else at 15:15. Uses only real live prices. Past-data test looked very strong, but its model was optimistic, so this live paper record decides."],
  option: ["🧠 Best option", "Once a day at 10:15: the NIFTY option the AI rates most likely to profit, held to 15:15. Since 27 Oct: skipped when even the best option is no better than normal."],
};
// honest range: "80% chance it stays between A and B" (calibrated on unseen months)
function rangeLine(r) {
  if (!r || (!r.hour && !r.close)) return null;
  const part = (k, label) => r[k] && r[k]["80"] ? `${label}: 80% chance ${inr(r[k]["80"][0])}–${inr(r[k]["80"][1])}` : null;
  const txt = [part("hour", "Next 1 h"), part("close", "By 15:15")].filter(Boolean).join(" · ");
  return txt ? h("div", { class: "range-line", title: "Tested on unseen months: the 80% range really held about 80% of the time. It says how far the price may move, not which way.", text: "↕ " + txt }) : null;
}
async function pagePaperLive(main) {
  main.append(h("h1", { class: "page-title", text: "Paper trading · live market" }),
    h("p", { class: "page-sub", text: "Every market day the app 'trades' the radar's own picks on paper with real Kotak prices and real charges, then settles them after 15:20. No orders are ever placed. This is the AI's honest live exam." }));
  let r;
  try { r = await api("/api/paper-live", { noCache: true }); } catch (e) { main.append(card(h("p", { class: "muted", text: e.message }))); return; }
  const br = r.by_rule, all = r.trades || [];
  const rs = (v) => isNum(v) ? (v >= 0 ? "+" : "−") + "₹" + Math.abs(v).toLocaleString("en-IN", { maximumFractionDigits: 0 }) : "–";
  // headline: latest day
  const day = (r.today || []).filter((t) => t.status === "closed");
  const dayRs = day.reduce((a, t) => a + t.rs, 0);
  main.append(h("div", { class: "glass card ai-status block " + (r.live_gate.open ? "ok" : "") },
    h("h3", { id: "pl-head", style: { marginTop: 0 }, text: !all.length ? "🕘 Starts on the next market day at 9:45"
      : day.length ? `${fmtDate(r.last_day)}: ${day.length} paper trades, ${day.filter((t) => t.net > 0).length} won, ${rs(dayRs)} after charges`
      : `${fmtDate(r.last_day)}: trades open, results after 15:20` }),
    h("p", { class: "small", style: { margin: 0 }, text: r.live_gate.open
      ? "✅ The live record agrees with the exam. Buy line can be trusted more."
      : `Practice mode stays on until the 📏 exam-rule trades show a profit after charges over ${r.live_gate.needs_trades}+ live trades (about 2–3 months) AND a fresh exam passes. One good or bad day means nothing.` }),
    h("div", { class: "howto" }, Object.entries(RULES).map(([k, [t, d]]) => h("div", null, h("b", { text: t }), d)))));
  // trades open right now, with live price and profit/loss (refreshes every 5 s in market hours)
  const openNow = all.filter((t) => t.status === "open");
  const livePnl = {};
  let drawn = false, liveDraw = null;
  if (openNow.length) {
    const list = h("div", { class: "glass mv-list" });
    const upd = h("span", { class: "small muted" });
    const drawOpen = async () => {
      if (!list.isConnected && drawn) return;
      drawn = true;
      // one server call values every AI trade (same numbers as Portfolio): total since entry, and today's move
      const pa = await api("/api/portfolio/ai", { noCache: true }).catch(() => null);
      const P = (pa && pa.positions) || {};
      const sgn = (v) => (v >= 0 ? "+" : "−") + inr(Math.abs(v), 0);
      list.replaceChildren(...openNow.map((t) => {
        const lq = P[t.id] || {}, ltp = lq.ltp, pnl = lq.total;
        const entry = t.kind === "isell" ? t.entry : t.price_at_signal, dir = t.side === "short" ? -1 : 1;
        if (isNum(pnl)) livePnl[t.id] = pnl;
        const name = t.kind === "option" ? t.option : shortName(t.symbol);
        return h("a", { class: "pf-row", href: t.kind === "option" || (t.kind === "strangle" || t.kind === "isell") ? "#/options/" + t.symbol : "#/stock/" + t.symbol },
          t.kind === "option" || (t.kind === "strangle" || t.kind === "isell") ? h("span", { class: "avatar idx", text: "OP" }) : avatar(t.symbol),
          h("div", { class: "pf-name" }, h("div", { class: "strong clamp", text: name }),
            h("div", { class: "tiny muted", text: `${RULES[t.rule]?.[0] || t.rule}${t.rank ? " #" + t.rank : ""} · ${t.kind === "option" ? "Bought option" : (t.kind === "strangle" || t.kind === "isell") ? "Sold call + put" : dir > 0 ? "▲ Bought futures" : "▼ Sold futures"} at ${t.time}${t.kind === "overnight" ? " · sells 9:20" : t.kind === "strangle" ? " · held to expiry " + fmtDate(t.expiry) : t.kind === "isell" ? " · buy back by 15:15" : ""} · qty ${num(t.lot, 0)}` })),
          h("div", { class: "pf-px" }, h("div", { class: "num strong " + cls(pnl), text: isNum(pnl) ? sgn(pnl) : "–" }),
            h("div", { class: "tiny num muted", text: `${inr(entry)} → ${isNum(ltp) ? inr(ltp) : "…"}` + (t.hit ? ` · ${t.hit.reason === "target" ? "🎯 target" : "🛑 stop"} hit ${t.hit.time}` : "")
              + (lq.stuck ? " · not settled yet" : lq.carried ? ` · since ${fmtDate(t.date)}` : "") })));
      }));
      if (!pa) { upd.textContent = `${openNow.length} open · live prices unavailable`; return; }
      upd.textContent = `${openNow.length} open · ${sgn(pa.since_start.open)} on open trades, before charges`;
      const head = main.querySelector("#pl-head");
      if (head) { const bk = pa.today.booked_full ?? pa.today.booked, lv = bk + pa.since_start.open; head.textContent = `${fmtDate(pa.day)}: live P&L ${sgn(lv)} (booked ${sgn(bk)} + open ${sgn(pa.since_start.open)})`; head.className = cls(lv); }
      const byRule = {};
      for (const t of openNow) { const v = (P[t.id] || {}).total; if (isNum(v) && !(P[t.id] || {}).stuck) byRule[t.rule] = (byRule[t.rule] || 0) + v; }
      main.querySelectorAll("[data-live-rule]").forEach((el) => { const v = byRule[el.dataset.liveRule]; el.textContent = isNum(v) ? `Open now: ${sgn(v)} before charges` : ""; el.className = "small num " + cls(v); });
      main.querySelectorAll("[data-live-trade]").forEach((el) => { const v = livePnl[el.dataset.liveTrade]; el.textContent = isNum(v) ? `${sgn(v)} live` : "open"; el.className = "num " + cls(v); });
    };
    main.append(section("Open right now", upd, list));
    liveDraw = drawOpen;
  }
  // per-rule scoreboard
  const ex = r.exam || {}, et = ex.test || {};
  main.append(section("Scoreboard since day 1", null, h("div", { class: "grid g-3" }, Object.entries(RULES).map(([k, [t]]) => {
    const s = br[k] || {};
    return h("div", { class: "glass card" },
      h("div", { class: "row between" }, h("strong", { text: t }), h("span", { class: "pill", text: (s.trades || 0) + " trades" })),
      h("div", { class: "score-num num " + cls(s.rs_total), style: { marginTop: "10px" }, text: s.trades ? rs(s.rs_total) : "–" }),
      h("div", { "data-live-rule": k, class: "small num" }),
      h("div", { class: "small muted", text: s.trades ? `Win ${pct(s.win_rate, 0)} · avg ${spct(s.mean_net, 2)} per trade · ${s.days} days · ${pct(s.pct_days_positive, 0)} days green` : "No settled trades yet" }),
      s.equity && s.equity.length > 1 ? h("div", { style: { marginTop: "8px" } }, sparkline(s.equity.map((e) => e.rs), 260, 48)) : null,
      k === "top8" && (s.ranks || []).some((g) => g.trades) ? h("div", { class: "tiny muted", style: { marginTop: "8px" } }, s.ranks.map((g) => h("div", { class: "row between" }, h("span", { text: "Ranks " + g.ranks }), h("span", { class: "num " + cls(g.mean_net), text: g.trades ? `${spct(g.mean_net, 2)} · win ${pct(g.win_rate, 0)} · ${g.trades}` : "–" })))) : null,
      k === "exam_rule" && et.trades ? h("div", { class: "tiny muted", style: { marginTop: "8px" }, text: `Exam predicted: ${spct(et.mean_net, 2)} per trade, win ${pct(et.win_rate, 0)} (${et.trades} trades). Live so far: ${s.trades ? spct(s.mean_net, 2) + ", win " + pct(s.win_rate, 0) : "–"}.` }) : null);
  }))));
  // trades table
  const tbl = table([
    { label: "Day", key: "date", fmt: fmtDate },
    { label: "Rule", key: "rule", render: (v, t) => h("span", { text: (RULES[v]?.[0] || v) + (t.rank ? " #" + t.rank : "") }) },
    { label: "Trade", key: "symbol", render: (v, t) => h("a", { class: "row", href: t.kind === "option" || (t.kind === "strangle" || t.kind === "isell") ? "#/options/" + v : "#/stock/" + v },
      t.kind === "option" || (t.kind === "strangle" || t.kind === "isell") ? null : avatar(v), h("span", null, h("strong", { text: t.kind === "option" || (t.kind === "strangle" || t.kind === "isell") ? t.option : shortName(v) }),
        h("div", { class: "tiny muted", text: (t.kind === "option" ? "Buy option" : (t.kind === "strangle" || t.kind === "isell") ? "Sell call + put" : t.side === "long" ? "▲ Buy futures" : "▼ Sell futures") + ` · ${t.time} · lot ${t.lot}` }))) },
    { label: "AI chance", key: "score", fmt: (v) => isNum(v) ? pct(v, 0) : "–" },
    { label: "Entry → exit", key: "entry", render: (v, t) => h("span", { class: "num", text: t.status === "closed" ? `${num(t.entry)} → ${num(t.exit)}` : t.status === "void" ? "no data" : "open" }) },
    { label: "Why exit", key: "exit_reason", fmt: (v) => v || "–" },
    { label: "Result", key: "rs", render: (v, t) => t.status === "closed" ? h("span", { class: "num " + cls(v) }, h("strong", { text: rs(v) }), h("div", { class: "tiny muted", text: spct(t.net, 2) + " after charges" })) : t.status === "open" ? h("span", { "data-live-trade": t.id, class: "muted", text: "open" }) : h("span", { class: "muted", text: "–" }) },
  ], all, { empty: "No paper trades yet. The first ones are made at 9:45 on the next market day (the dashboard must be running)." });
  main.append(section("All paper trades", null, card(tbl)));
  if (liveDraw) { await liveDraw(); if (LIVE.open) every(5000, liveDraw); }
  main.append(h("p", { class: "tiny muted", text: "Entry = open of the 5-min candle after the signal, like the exam. Futures priced from the stock's own candles; charges: futures intraday 0.076% + slippage, options brokerage/STT/fees/GST + 0.3% slippage per side. If a candle touches both stop and target, the stop counts. Not advice." }));
}

/* ============================================================== intraday lab */
async function pageIntraday(main) {
  main.append(h("h1", { class: "page-title", text: "Intraday lab: do day-trading tricks work?" }),
    h("p", { class: "page-sub", text: "Popular intraday setups tested on real 5-minute candles (Kotak Neo), with Indian intraday charges, next-candle entry and 15:15 square-off." }));
  let r;
  try { r = await api("/api/intraday"); } catch (e) {
    main.append(card(h("p", { class: "muted", style: { margin: 0 }, text: "No results yet. Run: uv run marketmind intraday --download" }))); return;
  }
  const c = r.counts, works = c.validated, maybe = c.promising, no = c.no_edge + c.negative;
  main.append(h("div", { class: "grid g-3", style: { marginBottom: "16px" } },
    ...[["✅", works, "Works", "Made money after costs, also on the recent unseen year"], ["🤔", maybe, "Maybe", "Positive but not proven"], ["❌", no, "Doesn't work", "Lost money after costs or no edge"]]
      .map(([i, n, t, s]) => h("div", { class: "glass k-tile" }, h("div", { class: "k-tile-n", text: i + " " + n }), h("strong", { text: t }), h("span", { class: "small muted", text: s })))));
  const bd = r.costs.per_trade_rs;
  main.append(h("div", { class: "glass card ai-status" }, h("p", { style: { margin: 0 }, text:
    `💡 In plain words: ${works ? works + " setup(s) held up." : "none of these day-trading setups made money after costs."} ` +
    `Tested ${r.symbols.length} most-traded stocks from ${fmtDate(r.first_date)} to ${fmtDate(r.last_date)}; the last year (from ${fmtDate(r.split_date)}) was kept unseen for checking. ` +
    `Every round trip on ₹1 lakh costs about ₹${Math.round(bd.total)} (brokerage ₹${Math.round(bd.brokerage)}, STT ₹${Math.round(bd.stt)}, slippage ₹${Math.round(bd.slippage)}, other ₹${Math.round(bd.total - bd.brokerage - bd.stt - bd.slippage)}), ` +
    `which is ${pct(r.costs.round_trip_pct, 2)}. Many setups are slightly positive BEFORE costs, but charges eat it.` })));
  const list = h("div", { class: "grid g-2" }, r.results.map((x) => {
    const o = x.out_of_sample, i = x.in_sample, g = kGroup(x.verdict);
    return h("div", { class: "glass card k-card" },
      h("div", { class: "row between" }, h("strong", { text: x.name }), h("span", { class: "pill " + g.cls, text: g.icon + " " + g.label })),
      h("p", { class: "small", style: { margin: 0 }, text: x.description }),
      h("p", { class: "small muted", style: { margin: 0 }, text: `Recent unseen year: ${num(o.trades, 0)} trades, won ${pct(o.win_rate, 0)}, average ${spct(o.mean_net, 3)} per trade after costs (≈ ₹${Math.round(o.rs_per_trade)} on ₹1 lakh). Before costs: ${spct(o.mean_gross, 3)}.` }),
      h("p", { class: "small k-why", style: { margin: 0 }, text: x.why }),
      h("details", null, h("summary", { class: "small", text: "Show the statistics" }),
        table([{ label: "", key: "k" }, { label: "Testing years", key: "a" }, { label: "Recent unseen", key: "b" }], [
          ["Trades", num(i.trades, 0), num(o.trades, 0)], ["Win rate", pct(i.win_rate, 1), pct(o.win_rate, 1)],
          ["Avg after costs", spct(i.mean_net, 3), spct(o.mean_net, 3)], ["Avg before costs", spct(i.mean_gross, 3), spct(o.mean_gross, 3)],
          ["vs random entries", spct(i.excess_vs_random, 3), spct(o.excess_vs_random, 3)], ["Profit factor", num(i.profit_factor), num(o.profit_factor)],
          ["t-stat (by date)", num(i.t), num(o.t)], ["FDR q-value", num(i.q, 3), "–"]].map(([k, a, b]) => ({ k, a, b })))));
  }));
  main.append(section("All setups (best recent result first)", null, list),
    h("p", { class: "tiny muted", text: "Simulation only, not advice. Assumes ₹1 lakh per trade, one trade per setup per stock per day, stop-loss checked before target inside a candle. Past results don't guarantee future ones." }));
}

/* ============================================================== knowledge */
const K_PREFS = { group: "all", q: "" };
const kGroup = (v) => v === "validated" ? { key: "works", label: "Works", icon: "✅", cls: "ok" }
  : v === "promising" ? { key: "maybe", label: "Maybe", icon: "🤔", cls: "info" }
  : v === "negative" ? { key: "no", label: "Loses money", icon: "❌", cls: "bad" }
  : v === "no_edge" ? { key: "no", label: "No real edge", icon: "➖", cls: "" }
  : { key: "maybe", label: "Not enough data", icon: "❔", cls: "warn" };
async function pageKnowledge(main, focusId) {
  const k = await api("/api/knowledge");
  main.append(subnav("knowledge"), h("h1", { class: "page-title", text: "Do popular trading tricks really work?" }),
    h("p", { class: "page-sub", text: `We tested ${k.entries_tested || 0} tricks shared online on 10+ years of real NSE prices, after brokerage and taxes. Here's what we found.` }));
  if (!k.results?.length) return noStateBanner(main);
  const grp = Object.fromEntries(["works", "maybe", "no"].map((g) => [g, k.results.filter((r) => kGroup(r.verdict).key === g)]));
  const tile = (key, icon, title, sub, n) => h("button", { type: "button", class: "glass k-tile" + (K_PREFS.group === key ? " on" : ""), "aria-pressed": String(K_PREFS.group === key),
    onclick: () => { K_PREFS.group = K_PREFS.group === key ? "all" : key; route(); } },
    h("div", { class: "k-tile-n", text: icon + " " + n }), h("strong", { text: title }), h("span", { class: "small muted", text: sub }));
  main.append(h("div", { class: "grid g-3", style: { marginBottom: "16px" } },
    tile("works", "✅", "Works", "Made money reliably, even on recent years", grp.works.length),
    tile("maybe", "🤔", "Maybe", "Looked good but not proven yet", grp.maybe.length),
    tile("no", "❌", "Doesn't work", "No edge, or lost money after costs", grp.no.length)),
    h("div", { class: "banner info", role: "note" }, h("span", { text: "💡 How to read this: \"works\" means it kept making money on years the app didn't use for testing. Very few tricks pass; that's normal and honest. " }), howLink()));
  const list = h("div", { class: "grid g-2" });
  const render = () => {
    const q = K_PREFS.q.toLowerCase();
    const rows = k.results.filter((r) => (K_PREFS.group === "all" || kGroup(r.verdict).key === K_PREFS.group) && (!q || (r.name + r.description).toLowerCase().includes(q)))
      .sort((a, b) => (b.out_of_sample?.mean_net ?? -9) - (a.out_of_sample?.mean_net ?? -9));
    list.replaceChildren(...rows.map((r) => kCard(r, r.id === focusId)));
    if (!rows.length) list.append(h("p", { class: "muted", text: "Nothing here." }));
  };
  const qIn = h("input", { type: "search", placeholder: "Search a trick, e.g. RSI, breakout", "aria-label": "Search techniques", value: K_PREFS.q, oninput: (e) => { K_PREFS.q = e.target.value; render(); } });
  main.append(h("div", { class: "filters" }, qIn, K_PREFS.group !== "all" ? h("button", { type: "button", class: "btn ghost", text: "Show all", onclick: () => { K_PREFS.group = "all"; route(); } }) : null), list);
  render();
  if (focusId) setTimeout(() => document.getElementById("k-" + focusId)?.scrollIntoView({ block: "center" }), 50);
}
function kCard(r, open) {
  const is = r.in_sample || {}, oos = r.out_of_sample || {};
  const g = kGroup(r.verdict);
  const m = oos.mean_net, wr = oos.win_rate;
  const plain = !oos.events ? "Not enough recent trades to judge." :
    `Recent years (not used for testing): ${oos.events} trades, won ${pct(wr, 0)} of the time, average ${spct(m)} per trade after costs.`;
  const ex = oos.excess_vs_baseline, isM = is.mean_net;
  const why = r.verdict === "validated" ? "✔ Beat buying on random days in both the testing years and recent years."
    : r.verdict === "promising" ? "Good in the testing years, but the statistics aren't strong enough to trust yet."
    : r.verdict === "negative" ? "✘ Lost money after costs in the testing years."
    : isNum(m) && m > 0 && isNum(isM) && isM <= 0.002 ? `Why no edge: it barely worked in the testing years (${spct(isM)}); the recent gain looks like luck or a rising market.`
    : isNum(m) && m > 0 && isNum(ex) && ex <= 0.002 ? `Why no edge: buying on any random day did about as well (${spct(ex)} difference).`
    : isNum(m) && m > 0 ? "Why no edge: the profit isn't big or consistent enough to rule out luck, given 35 tricks were tested."
    : "Why no edge: it didn't make money reliably.";
  return h("article", { class: "glass k-card", id: "k-" + r.id },
    h("div", { class: "row between" }, h("h3", { text: r.name }), h("span", { class: "pill " + g.cls, text: g.icon + " " + g.label })),
    h("p", { class: "small", style: { margin: 0 }, text: r.description }),
    h("p", { class: "small muted", style: { margin: 0 }, text: plain + ` Hold up to ${r.hold_days} days.` }),
    h("p", { class: "small k-why", style: { margin: 0 }, text: why }),
    h("details", open ? { open: true } : null, h("summary", { text: "Show the statistics" }),
      h("div", { class: "k-meta", style: { marginTop: "10px" } },
        kMeta("Training years avg", spct(is.mean_net), is.mean_net), kMeta("Recent years avg", spct(oos.mean_net), oos.mean_net),
        kMeta("vs random days", spct(oos.excess_vs_baseline), oos.excess_vs_baseline), kMeta("Trades", String(r.events ?? 0))),
      h("div", { class: "stack small", style: { marginTop: "10px" } },
        h("code", { class: "rule", text: r.rule }),
        h("div", null, h("strong", { text: "Verdict: " }), r.reason || ""),
        h("div", { class: "muted", text: "Source: " + r.source }),
        h("div", { class: "grid g-2" },
          h("div", null, h("div", { class: "muted tiny", text: "IN-SAMPLE" }), statsLines(is)),
          h("div", null, h("div", { class: "muted tiny", text: "OUT-OF-SAMPLE" }), statsLines(oos))),
        h("div", null, h("span", { class: "muted", text: "FDR q-value " }), h("strong", { text: isNum(r.q_value) ? r.q_value.toFixed(3) : "–" }),
          h("span", { class: "muted", text: " · Deflated Sharpe " }), h("strong", { text: isNum(r.deflated_sharpe) ? r.deflated_sharpe.toFixed(2) : "–" })),
        r.by_regime ? table([{ label: "Market regime", key: "k" }, { label: "Trades", key: "events" }, { label: "Avg net", key: "mean_net", fmt: spct, sign: true }, { label: "Win rate", key: "win_rate", fmt: (v) => pct(v, 0) }],
          Object.entries(r.by_regime).map(([kk, v]) => ({ k: kk.replace("_", " "), ...v }))) : null)));
}
const kMeta = (k, v, sign) => h("div", null, h("div", { class: "k", text: k }), h("div", { class: "v num " + cls(sign), text: v }));
const statsLines = (x) => h("div", { class: "num" }, `${x.events ?? 0} trades · win ${pct(x.win_rate, 0)} · t ${isNum(x.t) ? x.t.toFixed(2) : "–"} · CI ${x.ci95 ? spct(x.ci95[0]) + " … " + spct(x.ci95[1]) : "–"}`);

/* ===================================================================== AI */
async function pageAI(main) {
  const r = await api("/api/intelligence");
  main.append(h("h1", { class: "page-title", text: "AI · how the intelligence decides" }),
    h("p", { class: "page-sub", text: "The meta-model combines every technique, removes duplicates, calibrates probabilities and only speaks when it is confident." }));
  if (!r.chosen_model) return noStateBanner(main);
  const t = r.test || {}, pm = t.prob || {}, g = t.gate || {}, sel = g.selected || {}, all = g.all_candidates || {};
  main.append(card(h("div", { class: "row between wrap" }, h("h2", { style: { margin: 0, fontSize: "18px" }, text: "Verdict on out-of-sample data" }),
    h("span", { class: "pill info", text: `${r.chosen_model} · ${r.calibration_method} calibration` })),
    h("ul", { class: "verdict-list", style: { marginTop: "10px" } }, (r.verdict || []).map((v) => h("li", { text: v })))));

  const sp = r.splits || {};
  main.append(section("Honest time splits", null, h("div", { class: "grid g-3" },
    indexCard("Train", `${sp.train?.rows ?? 0} setups`, `${fmtDate(sp.train?.from)} → ${fmtDate(sp.train?.to)}`, null),
    indexCard("Validation (calibrate + gate)", `${sp.validation?.rows ?? 0} setups`, `${fmtDate(sp.validation?.from)} → ${fmtDate(sp.validation?.to)}`, null),
    indexCard("Test · out-of-sample", `${sp.test_oos?.rows ?? 0} setups`, `${fmtDate(sp.test_oos?.from)} → ${fmtDate(sp.test_oos?.to)}`, null))));

  main.append(section("Out-of-sample scorecard", null, h("div", { class: "grid g-4" },
    indexCard("Brier score", num(pm.brier, 4), "vs " + num(pm.brier_baseline, 4) + " base rate", isNum(pm.brier) ? pm.brier_baseline - pm.brier : null),
    indexCard("Ranking skill (AUC)", num(pm.auc, 3), "0.5 = coin flip", isNum(pm.auc) ? pm.auc - 0.5 : null),
    indexCard("Gate win rate", pct(sel.precision, 1), "vs " + pct(all.win_rate, 1) + " for all setups", isNum(sel.precision) ? sel.precision - all.win_rate : null),
    indexCard("Gate avg net / trade", spct(sel.mean_net), "vs " + spct(all.mean_net) + " for all", isNum(sel.mean_net) ? sel.mean_net - all.mean_net : null))));

  main.append(h("div", { class: "grid g-2" },
    card(h("h2", { style: { marginTop: 0, fontSize: "17px" }, text: "Calibration (out-of-sample)" }), t.reliability?.length ? reliabilityChart(t.reliability, "Model calibration") : h("p", { class: "muted", text: "No data" })),
    card(h("h2", { style: { marginTop: 0, fontSize: "17px" }, text: "What drives the model" }),
      hbars((r.feature_importance || []).map((f) => ({ label: f.feature.replaceAll("_", " "), value: f.weight }))))));

  const curve = r.gate?.curve_validation || [];
  main.append(section("Confidence gate (chosen on validation data)", null, card(
    h("p", { class: "small muted", style: { marginTop: 0 }, text: isNum(r.gate?.threshold) ? `Signals only when the calibrated probability is ≥ ${pct(r.gate.threshold, 1)} (+${pct(r.gate.down_regime_extra, 0)} in down-trend regimes).` : "Gate closed: no probability level produced reliably better trades than taking every candidate." }),
    table([{ label: "Threshold", key: "threshold", fmt: (v) => pct(v, 1) }, { label: "Coverage", key: "coverage", fmt: (v) => pct(v, 1) }, { label: "Setups", key: "n" },
      { label: "Win rate", key: "win_rate", fmt: (v) => pct(v, 1) }, { label: "Avg net", key: "mean_net", fmt: spct, sign: true }], curve, { tall: true }))));

  const models = Object.entries(r.selection_on_validation || {}).map(([k, v]) => ({ model: k, ...v }));
  main.append(h("div", { class: "grid g-2" },
    card(h("h2", { style: { marginTop: 0, fontSize: "17px" }, text: "Models compared (validation)" }),
      table([{ label: "Model", key: "model", render: (v) => h("strong", { text: v + (v === r.chosen_model ? " ✓" : "") }) }, { label: "Log-loss", key: "log_loss", fmt: (v) => num(v, 4) },
        { label: "Brier", key: "brier", fmt: (v) => num(v, 4) }, { label: "AUC", key: "auc", fmt: (v) => num(v, 3) }], models)),
    card(h("h2", { style: { marginTop: 0, fontSize: "17px" }, text: `Duplicate signals merged (${r.n_clusters} clusters from ${r.knowledge_entries} techniques)` }),
      h("div", { class: "stack small" }, Object.entries(r.clusters || {}).filter(([, v]) => v.length > 1).map(([k, v]) => h("div", null, h("strong", { text: k.replaceAll("_", " ") }), h("span", { class: "muted", text: " ← " + v.slice(1).join(", ").replaceAll("_", " ") }))),
        Object.values(r.clusters || {}).every((v) => v.length === 1) ? h("p", { class: "muted", text: "No near-duplicate techniques found at the current threshold." }) : null))));

  if (t.by_regime && Object.keys(t.by_regime).length) {
    main.append(section("By market regime (out-of-sample)", null, card(table([{ label: "Regime", key: "k" }, { label: "Candidates", key: "candidates" }, { label: "Selected", key: "selected" },
      { label: "Avg net (selected)", key: "mean_net_selected", fmt: spct, sign: true }, { label: "Avg net (all)", key: "mean_net_all", fmt: spct, sign: true }],
      Object.entries(t.by_regime).map(([k, v]) => ({ k: k.replace("_", " "), ...v }))))));
  }
}

/* ================================================================ journal */
async function pageJournal(main, params) {
  const [rows, paper] = await Promise.all([api("/api/journal"), api("/api/paper")]);
  main.append(subnav("journal"));
  main.append(h("h1", { class: "page-title", text: "Trade journal" }),
    h("p", { class: "page-sub", text: "Log what you actually did. The app compares your real results with its own predictions." }));
  const av = paper.app_vs_me || {};
  const me = av.my_summary || {};
  main.append(h("div", { class: "grid g-4", style: { marginBottom: "18px" } },
    indexCard("My closed trades", String(me.trades ?? 0), "hit rate " + pct(me.hit_rate, 0), null),
    indexCard("My realised P&L", inr(me.net_pnl, 0), "after the fees you entered", me.net_pnl),
    indexCard("Signals I took", `${av.taken?.n ?? 0}`, "app outcome avg " + spct(av.taken?.mean_net), av.taken?.mean_net),
    indexCard("Signals I skipped", `${av.skipped?.n ?? 0}`, "would have averaged " + spct(av.skipped?.mean_net), isNum(av.skipped?.mean_net) ? -av.skipped.mean_net : null)));
  if (isNum(av.execution_gap)) main.append(h("div", { class: "banner info" }, h("span", { text: `Execution gap: your linked trades returned ${spct(av.execution_gap)} vs the app's plan on average.` })));

  const f = {};
  const input = (name, label, type, extra = {}) => {
    f[name] = h("input", { type, name, id: "j-" + name, ...extra });
    return h("label", { for: "j-" + name }, label, f[name]);
  };
  const today = new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10); // local date, not UTC
  const all = await stocks().catch(() => []);
  const dl = h("datalist", { id: "sym-list" }, all.map((x) => h("option", { value: x.symbol })));
  f.side = h("select", { id: "j-side", name: "side" }, h("option", { value: "buy", text: "Buy" }), h("option", { value: "sell", text: "Sell" }));
  const form = h("form", { class: "form", onsubmit: async (e) => {
    e.preventDefault();
    const body = { symbol: f.symbol.value.trim().toUpperCase(), side: f.side.value, trade_date: f.trade_date.value, price: parseFloat(f.price.value),
      qty: parseInt(f.qty.value, 10), fees: parseFloat(f.fees.value || "0"), prediction_id: f.pred.value || null, reason: f.reason.value, notes: f.notes.value };
    try { await api("/api/journal", { method: "POST", body: JSON.stringify(body) }); toast("Trade saved"); go("#/journal"); }
    catch (err) { toast(err.message, true); }
  } },
    input("symbol", "Symbol", "text", { required: true, list: "sym-list", value: params.get("symbol") || "", autocomplete: "off" }),
    h("label", { for: "j-side" }, "Side", f.side),
    input("trade_date", "Date", "date", { required: true, value: today }),
    input("price", "Price (₹)", "number", { required: true, step: "0.05", min: "0.05", value: params.get("price") || "" }),
    input("qty", "Quantity", "number", { required: true, step: "1", min: "1", value: params.get("qty") || "" }),
    input("fees", "Charges from contract note (₹)", "number", { step: "0.01", min: "0", value: "0" }),
    input("pred", "Linked prediction id (optional)", "text", { value: params.get("pred") || "" }),
    input("reason", "Why?", "text", { maxlength: 500, placeholder: "e.g. followed the app's setup" }),
    h("label", { class: "full", for: "j-notes" }, "Notes", (f.notes = h("textarea", { id: "j-notes", maxlength: 2000 }))),
    h("div", { class: "full row", style: { justifyContent: "flex-end" } }, h("button", { class: "btn primary", type: "submit", text: "Save trade" })), dl);
  main.append(section("Add a trade", null, card(form)));

  main.append(section("Round trips (matched FIFO)", null, card(table([
    { label: "Stock", key: "symbol", render: (v) => h("a", { class: "row", href: "#/stock/" + v }, avatar(v), h("strong", { text: v })) },
    { label: "Bought", key: "buy_date", fmt: fmtDate }, { label: "Sold", key: "sell_date", fmt: fmtDate }, { label: "Qty", key: "qty" },
    { label: "Buy", key: "buy_price", fmt: (v) => inr(v) }, { label: "Sell", key: "sell_price", fmt: (v) => inr(v) }, { label: "Fees", key: "fees", fmt: (v) => inr(v) },
    { label: "Net P&L", key: "net_pnl", fmt: (v) => inr(v), sign: true }, { label: "Return", key: "net_return", fmt: spct, sign: true }], av.my_round_trips || [], { empty: "No closed trades yet" }))));

  main.append(section("All journal entries", null, card(table([
    { label: "Date", key: "trade_date", fmt: fmtDate }, { label: "Stock", key: "symbol" }, { label: "Side", key: "side", render: (v) => h("span", { class: "pill " + (v === "buy" ? "ok" : "bad"), text: v }) },
    { label: "Price", key: "price", fmt: (v) => inr(v) }, { label: "Qty", key: "qty" }, { label: "Fees", key: "fees", fmt: (v) => inr(v) }, { label: "Reason", key: "reason", fmt: (v) => v || "–" },
    { label: "", key: "id", render: (id) => h("button", { type: "button", class: "btn ghost", style: { padding: "4px 10px" }, "aria-label": "Delete entry " + id, text: "Delete",
      onclick: async (e) => { e.stopPropagation(); if (!confirm("Delete this journal entry?")) return; try { await api("/api/journal/" + id, { method: "DELETE" }); toast("Deleted"); route(); } catch (err) { toast(err.message, true); } } }) },
  ], rows, { empty: "Your journal is empty" }))));
}

/* ============================================================== backtests */
async function pageBacktests(main) {
  const runs = await api("/api/runs");
  main.append(h("h1", { class: "page-title", text: "Backtests" }), h("p", { class: "page-sub", text: "Portfolio simulations with realistic Indian costs, next-day fills, circuit limits and a locked holdout." }));
  if (!runs.length) { main.append(card(h("p", { class: "muted", text: "No runs yet. Run: uv run marketmind backtest -c configs/sample.yaml" }))); return; }
  const sel = h("select", { "aria-label": "Select run" }, runs.map((r) => h("option", { value: r.id, text: `${r.name} · ${r.generated_at} · OOS CAGR ${pct(r.oos_cagr)}` })));
  const view = h("div");
  main.append(h("div", { class: "filters" }, sel), view);
  const load = async () => {
    view.replaceChildren(loading());
    const run = await api("/api/runs/" + encodeURIComponent(sel.value));
    const sm = run.summary, oos = sm.segments?.out_of_sample || {};
    const box = h("div", { class: "chart-box" });
    view.replaceChildren(
      card(h("h2", { style: { marginTop: 0, fontSize: "17px" }, text: "Verdict" }), h("ul", { class: "verdict-list" }, (sm.verdict || []).map((v) => h("li", { text: v })))),
      h("div", { class: "grid g-4", style: { margin: "18px 0" } },
        indexCard("OOS CAGR", spct(oos.equity?.cagr), "benchmark " + spct(oos.vs_benchmark?.benchmark?.cagr), oos.vs_benchmark?.excess_cagr),
        indexCard("OOS Sharpe", num(oos.equity?.sharpe), "max DD " + pct(oos.equity?.max_drawdown, 1), null),
        indexCard("OOS trades", String(oos.trades?.trades ?? 0), "win rate " + pct(oos.trades?.win_rate, 1), null),
        indexCard("Avg net / trade", spct(oos.trades?.expectancy_pct), "costs " + inrShort(oos.trades?.total_costs), oos.trades?.expectancy_pct)),
      section("Equity vs benchmark (net of costs)", null, card(box)),
      section("Results by segment", null, card(table([{ label: "Segment", key: "k" }, { label: "CAGR", get: (r) => r.equity?.cagr, fmt: spct, sign: true },
        { label: "Bench CAGR", get: (r) => r.vs_benchmark?.benchmark?.cagr, fmt: spct }, { label: "Sharpe", get: (r) => r.equity?.sharpe, fmt: num },
        { label: "Max DD", get: (r) => r.equity?.max_drawdown, fmt: (v) => pct(v, 1) }, { label: "Trades", get: (r) => r.trades?.trades ?? 0 },
        { label: "Win rate", get: (r) => r.trades?.win_rate, fmt: (v) => pct(v, 1) }, { label: "Avg/trade", get: (r) => r.trades?.expectancy_pct, fmt: spct, sign: true }],
        Object.entries(sm.segments || {}).map(([k, v]) => ({ k, ...v }))))),
      section("Trades", null, card(table([{ label: "Stock", key: "symbol" }, { label: "Entry", key: "entry_date" }, { label: "Entry ₹", key: "entry_price", fmt: num },
        { label: "Qty", key: "qty" }, { label: "Exit", key: "exit_date", fmt: (v) => v || "open" }, { label: "Exit ₹", key: "exit_price", fmt: num }, { label: "Reason", key: "exit_reason" },
        { label: "Costs ₹", key: "total_cost", fmt: num }, { label: "Net P&L ₹", key: "net_pnl", fmt: num, sign: true }], run.trades, { tall: true }))));
    chart(box, { points: run.equity.map((p) => ({ x: Date.parse(p.trading_date), e: p.equity, b: p.benchmark })), height: 300, yFmt: (v) => "₹" + Math.round(v / 1000) + "k",
      markers: [{ x: Date.parse(sm.config?.split?.in_sample_end), label: "out-of-sample →" }], label: "Backtest equity curve",
      lines: [{ key: "b", color: "#e8a33d", width: 1.3 }, { key: "e", color: "var(--brand)", area: true }], tip: (p) => [new Date(p.x).toDateString(), "Strategy " + inr(p.e, 0), "Benchmark " + inr(p.b, 0)] });
  };
  sel.addEventListener("change", load);
  await load();
}

/* =============================================================== progress */
async function pageProgress(main) {
  const p = await api("/api/progress");
  const W = { done: 1, in_progress: 0.5, todo: 0 };
  const ms = p.milestones || [];
  const score = (m) => (m.tasks?.length ? m.tasks.reduce((a, t) => a + (W[t.status] ?? 0), 0) / m.tasks.length : W[m.status] ?? 0);
  const overall = ms.length ? ms.reduce((a, m) => a + score(m), 0) / ms.length : 0;
  main.append(h("h1", { class: "page-title", text: "Project progress" }),
    card(h("div", { class: "row between" }, h("strong", { text: `${Math.round(overall * 100)}% complete` }), h("span", { class: "muted small", text: `${ms.filter((m) => m.status === "done").length}/${ms.length} milestones done` })),
      h("div", { class: "bar", style: { marginTop: "10px" }, role: "progressbar", "aria-valuenow": Math.round(overall * 100), "aria-valuemin": 0, "aria-valuemax": 100 }, h("span", { style: { width: overall * 100 + "%" } }))));
  const label = { done: ["Done", "ok"], in_progress: ["In progress", "warn"], todo: ["To do", ""] };
  const list = h("div", { style: { marginTop: "18px" } });
  for (const m of ms) {
    const ul = m.tasks?.length ? h("ul", null, m.tasks.map((t) => h("li", { class: t.status, text: t.name }))) : null;
    const btn = h("button", { type: "button", class: "ms-head", "aria-expanded": "true" }, h("span", { class: "ms-id", text: m.id }), h("span", { style: { flex: 1 }, text: m.name }),
      h("span", { class: "pill " + (label[m.status]?.[1] ?? ""), text: label[m.status]?.[0] ?? m.status }));
    if (ul) btn.addEventListener("click", () => { ul.hidden = !ul.hidden; btn.setAttribute("aria-expanded", String(!ul.hidden)); });
    list.append(h("div", { class: "glass ms" }, btn, ul));
  }
  main.append(list);
}

/* ============================================================ live market */
const LIVE = { on: null, indices: null, open: false, at: 0 };
let pageTimer = null;
const every = (ms, fn) => { clearInterval(pageTimer); pageTimer = setInterval(() => { if (!document.hidden) fn(); }, ms); };
const tm = (ms) => new Date(ms).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" });
const dm = (ms) => new Date(ms).toLocaleDateString("en-IN", { day: "numeric", month: "short", timeZone: "Asia/Kolkata" });
const chg = (q) => (isNum(q.change) ? (q.change > 0 ? "+" : "") + num(q.change) : "–") + " (" + (isNum(q.change_pct) ? Math.abs(q.change_pct * 100).toFixed(2) + "%" : "–") + ")";

async function liveIndices(force = false) {
  if (LIVE.on === false) return null;
  if (!force && LIVE.indices && Date.now() - LIVE.at < 2500) return LIVE.indices;
  try {
    const r = await api("/api/live/indices");
    LIVE.on = true; LIVE.indices = r.indices; LIVE.open = r.market_open; LIVE.at = Date.now();
  } catch (e) {
    if (LIVE.indices === null) { LIVE.on = /NEO_CONSUMER_KEY|Live data is off/.test(e.message) ? false : null; LIVE.error = e.message; }
  }
  return LIVE.indices;
}

let TICKER_SIG = "";
function renderTicker() {
  const el = $("#ticker");
  if (!LIVE.indices || !LIVE.indices.length) { el.hidden = true; TICKER_SIG = ""; return; }
  el.hidden = false;
  // same indices as last time: patch the numbers in place, so the gliding strip never restarts or jumps
  const sig = LIVE.indices.map((q) => q.key).join(",") + "|" + LIVE.open;
  if (sig === TICKER_SIG && el.firstChild) {
    for (const q of LIVE.indices) {
      for (const a of el.querySelectorAll(`.tick[data-k="${q.key}"]`)) {
        const v = a.querySelector(".t-val"), c = a.querySelector(".t-chg"), old = parseFloat(v.dataset.v);
        setLive(v, num(q.ltp), isNum(old) && isNum(q.ltp) ? Math.sign(q.ltp - old) : 0);
        v.dataset.v = q.ltp;
        c.textContent = chg(q); c.className = "t-chg num " + cls(q.change);
      }
    }
    return;
  }
  TICKER_SIG = sig;
  // no scroll bar: if the indices don't fit, they glide past on their own (a copy follows for a seamless loop)
  const ticks = (copy) => LIVE.indices.map((q) => h("a", { class: "tick", "data-k": q.key, href: (q.has_options ? "#/fno/" : "#/index/") + q.key, tabindex: copy ? -1 : null, "aria-hidden": copy ? "true" : null },
    h("span", { class: "t-name", text: q.name }), h("span", { class: "t-val num", text: num(q.ltp), "data-v": q.ltp }),
    h("span", { class: "t-chg num " + cls(q.change), text: chg(q) })));
  const track = h("div", { class: "ticker-track" }, h("div", { class: "ticker-set" }, ...ticks(false)));
  el.replaceChildren(h("div", { class: "ticker-inner" },
    h("span", { class: "mkt-dot " + (LIVE.open ? "open" : ""), title: LIVE.open ? "Market open" : "Market closed", text: LIVE.open ? "LIVE" : "CLOSED" }), track));
  requestAnimationFrame(() => {
    const set = track.firstChild;
    if (set && set.scrollWidth > track.clientWidth + 4) {
      track.append(h("div", { class: "ticker-set", "aria-hidden": "true" }, ...ticks(true)));
      track.classList.add("marquee");
      track.style.setProperty("--tk-dur", Math.round(set.scrollWidth / 40) + "s");
    }
  });
}
async function tickerLoop() {
  await liveIndices(true);
  renderTicker();
  setTimeout(tickerLoop, LIVE.on === false ? 120000 : LIVE.open ? 4000 : 60000);
}

function liveIndexCard(q, active) {
  return h("a", { class: "glass idx-card" + (active ? " active" : ""), href: (q.has_options ? "#/fno/" : "#/index/") + q.key, "aria-current": active ? "true" : null },
    h("div", { class: "label", text: q.name }),
    h("div", { class: "value num", text: num(q.ltp) }),
    h("div", { class: "delta num " + cls(q.change), text: chg(q) }));
}

function liveOffBanner(msg) {
  return card(h("div", { class: "empty" }, h("div", { class: "big", text: "🔌" }),
    h("h3", { text: "Live market data is off" }),
    h("p", { class: "muted", text: msg || "Add NEO_CONSUMER_KEY (Kotak Neo Trade API token) to .env and restart the dashboard." })));
}

/* Shared Groww-style live chart controls: range tabs + candle-size select + line/candle toggle */
const CHART_PREFS = { iv: {}, candles: false };
function liveControls(range, ranges, onRange, redraw) {
  const ivs = IV_FOR[range] || [];
  if (!ivs.includes(CHART_PREFS.iv[range])) CHART_PREFS.iv[range] = ivs[0];
  return h("div", { class: "row wrap", style: { gap: "10px" } },
    tabs(ranges.map((r) => [r, r]), range, onRange, "Chart range"),
    h("select", { class: "iv-select", "aria-label": "Candle interval", onchange: (e) => { CHART_PREFS.iv[range] = e.target.value; redraw(); } },
      ...ivs.map((v) => h("option", { value: v, selected: v === CHART_PREFS.iv[range] ? true : null, text: IV_LABEL[v] }))),
    toggleBtn("kind", CHART_PREFS.candles, "Candles", () => { CHART_PREFS.candles = !CHART_PREFS.candles; redraw(); }));
}
const liveXFmt = (range, interval) => range === "1D" ? tm
  : !["D", "W"].includes(interval) ? (x, px) => (px && dm(px) === dm(x) ? tm(x) : dm(x))
  : range === "1M" ? dm : (x) => new Date(x).toLocaleDateString("en-IN", { month: "short", year: "2-digit" });
const liveTagFmt = (interval) => ["D", "W"].includes(interval)
  ? (x) => new Date(x).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "2-digit", timeZone: "Asia/Kolkata" })
  : (x) => dm(x) + ", " + tm(x);
/** Draws (or updates in place) a live chart. Returns {handle, points, interval} for live ticks. */
function drawLiveChart(box, d, range, label, { height = 320, candles = CHART_PREFS.candles, zoom = false, minimal = false, fill = false, onScrub = null } = {}) {
  const q = d.quote || {};
  const prev = range === "1D" ? q.prev_close : null;
  const pts = d.candles.points.map((p) => ({ x: p.t, v: p.close, open: p.open, high: p.high, low: p.low, close: p.close, prev }));
  const up = range === "1D" && isNum(q.change) ? q.change >= 0 : pts.length && pts[pts.length - 1].v >= pts[0].v;
  const interval = d.candles.interval;
  const intraday = !["D", "W"].includes(interval);
  const color = up ? "var(--up)" : "var(--down)";
  const lines = candles ? [] : [{ key: "v", color, area: true }];
  if (isNum(prev)) lines.push({ key: "prev", color: "var(--muted)", width: 1, dash: "3 4" });
  if (!lines.length) lines.push({ key: "close", color: "transparent", width: 0 });
  const base = isNum(prev) ? prev : pts.length ? pts[0].open ?? pts[0].v : null;
  const handle = chart(box, { points: pts, key: range + interval, height, candles, label, zoom, minimal, fill, lastTag: "close", lastColor: candles ? null : color,
    liveDot: !!d.market_open && range === "1D",
    xFmt: liveXFmt(range, interval), tagFmt: liveTagFmt(interval), lines,
    onScrub: onScrub ? (p) => onScrub(p, base) : null,
    tip: (p) => [(intraday ? dm(p.x) + " " + tm(p.x) : new Date(p.x).toDateString()), `O ${num(p.open)}  H ${num(p.high)}  L ${num(p.low)}  C ${num(p.close)}`] });
  return { handle, points: pts, interval };
}
/* Groww-style scrubbing: while a finger / mouse is on the chart, the big price shows that point's value
   and its change from the start of the range; letting go puts the live numbers back. */
function scrubHead(priceRef, chgRef, { fmt = inr, key = "close", when = null } = {}) {
  let saved = null, pe = null, ce = null;
  const el = (r) => (typeof r === "function" ? r() : r);
  const fn = (p, base) => {
    if (!p) { if (saved && pe && ce) { pe.textContent = saved.p; ce.className = saved.c; ce.replaceChildren(...saved.k); } saved = null; return; }
    if (!saved) { pe = el(priceRef); ce = el(chgRef); if (!pe || !ce) return; saved = { p: pe.textContent, c: ce.className, k: [...ce.childNodes] }; }
    const priceEl = pe, chgEl = ce;
    const v = p[key] ?? p.v;
    if (!isNum(v)) return;
    priceEl.textContent = fmt(v);
    const ch = isNum(base) && base ? v - base : null;
    chgEl.className = (saved.c.replace(/\b(up|down)\b/g, "").trim() + " " + cls(ch)).trim();
    chgEl.replaceChildren(h("span", { text: isNum(ch) ? `${ch > 0 ? "+" : ch < 0 ? "−" : ""}${num(Math.abs(ch))} (${Math.abs((ch / base) * 100).toFixed(2)}%)` : "" }),
      h("span", { class: "muted small", text: " · " + (when ? when(p) : new Date(p.x).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" })) }));
  };
  fn.active = () => !!saved;
  return fn;
}
/* number that flashes green/red when it changes (live ticks) */
function setLive(el, text, dir) {
  if (el.textContent === text) return;
  el.textContent = text;
  if (!dir) return;
  el.classList.remove("flash-up", "flash-down");
  void el.offsetWidth;
  el.classList.add(dir > 0 ? "flash-up" : "flash-down");
}

/* Live ticks: every 2 s while the market is open, the last candle follows the latest price (Groww-style).
   Slots: "page" (cleared on navigation) and "modal" (cleared when the expanded chart closes). */
const TICKS = { page: null, modal: null };
const IV_MS = { "1min": 6e4, "3min": 18e4, "5min": 3e5, "10min": 6e5, "15min": 9e5, "30min": 18e5, "60min": 36e5 };
const stopTicks = (slot) => { clearInterval(TICKS[slot]); TICKS[slot] = null; };
function startTicks(slot, kind, key, getChart, onQuote) {
  stopTicks(slot);
  if (!LIVE.open) return;
  let busy = false;
  TICKS[slot] = setInterval(async () => {
    const st = getChart();
    if (!st || !st.handle.wrap.isConnected) { stopTicks(slot); return; }
    if (document.hidden || busy) return;
    busy = true;
    try {
      const t = await api(`/api/live/tick?kind=${kind}&key=${encodeURIComponent(key)}`);
      const q = t.quote;
      if (q && isNum(q.ltp)) { applyTick(st, q.ltp, Date.parse(t.server_time) || Date.now()); onQuote && onQuote(q, t); }
      if (!t.market_open) { LIVE.open = false; stopTicks(slot); }
    } catch { /* keep last picture; next tick retries */ } finally { busy = false; }
  }, 2000);
}
function applyTick(st, ltp, now) {
  const pts = st.points;
  if (!pts.length) return;
  const last = pts[pts.length - 1];
  const ms = IV_MS[st.interval];
  if (ms && now >= last.x + ms) {
    pts.push({ ...last, x: last.x + Math.floor((now - last.x) / ms) * ms, open: ltp, high: ltp, low: ltp, close: ltp, v: ltp });
  } else if (ms || dm(last.x) === dm(now)) {
    last.close = ltp; last.v = ltp;
    last.high = Math.max(last.high ?? ltp, ltp); last.low = Math.min(last.low ?? ltp, ltp);
  } else return;
  st.handle.redraw();
}
const updatedEl = () => h("span", { class: "updated small muted", "aria-live": "off" });
const markUpdated = (el, t) => { if (el) el.textContent = "Updated " + new Date(t ? Date.parse(t.server_time) : Date.now()).toLocaleTimeString("en-IN", { hour12: false, timeZone: "Asia/Kolkata" }); };

/* =================================================================== F&O */
const FNO = { range: "1D", expiry: {}, strikes: 20 };
async function pageFno(main, key) {
  key = (key || "NIFTY").toUpperCase();
  const idx = await liveIndices(true);
  if (!idx) { main.append(h("h1", { class: "page-title", text: "F&O" }), liveOffBanner(LIVE.error)); return; }
  const q0 = idx.find((x) => x.key === key) || idx[0];
  key = q0.key;
  const derivs = q0.has_options ? idx.filter((x) => x.has_options) : idx;
  main.append(h("div", { class: "idx-row" }, derivs.map((q) => liveIndexCard(q, q.key === key))));

  // header + chart
  const upd = updatedEl();
  const head = h("div");
  const box = h("div", { class: "chart-box" });
  const rangeTabs = h("div");
  main.append(card(head, box, h("div", { class: "chart-controls" }, rangeTabs,
    h("div", { class: "row" }, upd, h("span", { class: "small muted", text: "Kotak Neo · read-only" }),
      expandBtn(() => openChart({ kind: "index", key, title: q0.name, sub: "Index", range: FNO.range }))))));
  const drawHead = (q, session) => { if (fnoScrub.active()) return; head.replaceChildren(
    h("div", { class: "row between wrap" },
      h("div", { class: "row" }, h("span", { class: "avatar lg idx", text: q.name.split(" ").map((w) => w[0]).join("").slice(0, 2) }),
        h("div", null, h("h1", { class: "idx-title", text: q.name }), h("div", { class: "small muted", text: (q.key === "SENSEX" || q.key === "BANKEX" ? "BSE" : "NSE") + " · Index" }))),
      h("span", { class: "pill " + (LIVE.open ? "ok" : ""), text: LIVE.open ? "● Live" : "Market closed" + (session ? " · " + fmtDate(session) : "") })),
    h("div", { class: "price-big num", text: num(q.ltp) }),
    h("div", { class: "delta-big num " + cls(q.change), text: chg(q) + " " + (FNO.range === "1D" ? "today" : "") }),
    h("div", { class: "ohlc-row small" }, ...[["Open", q.open], ["High", q.high], ["Low", q.low], ["Prev. close", q.prev_close]]
      .map(([k, v]) => h("div", null, h("span", { class: "muted", text: k + " " }), h("strong", { class: "num", text: num(v) }))))); };
  const fnoScrub = scrubHead(() => head.querySelector(".price-big"), () => head.querySelector(".delta-big"), { fmt: num, when: (p) => FNO.range === "1D" ? tm(p.x) : dm(p.x) + ", " + tm(p.x) });
  drawHead(q0);

  let live = null;
  const loadChart = async (quiet = false) => {
    if (!quiet) rangeTabs.replaceChildren(liveControls(FNO.range, ["1D", "1W", "1M", "6M", "1Y", "3Y", "5Y"], (r) => { FNO.range = r; loadChart(); }, () => loadChart()));
    try {
      const iv = CHART_PREFS.iv[FNO.range];
      const d = await api(`/api/live/index/${key}?range=${FNO.range}&interval=${iv}`);
      drawHead(d.quote, d.candles.session);
      live = drawLiveChart(box, d, FNO.range, `${d.quote.name} ${FNO.range} chart`, { minimal: true, height: INLINE_H(), onScrub: fnoScrub });
      markUpdated(upd);
      startTicks("page", "index", key, () => live, (q, t) => { drawHead({ ...q, name: q0.name, key }); markUpdated(upd, t); });
    } catch (e) { live = null; box.replaceChildren(h("p", { class: "muted", text: e.message })); }
  };
  await loadChart();
  const refreshCandles = () => loadChart(true); // full candle refresh once a minute; ticks do the rest

  // option chain
  if (!q0.has_options) {
    main.append(card(h("p", { class: "muted small", style: { margin: 0 }, text: `${q0.name} has no listed options, so there is no option chain.` })));
    if (LIVE.open) every(60000, refreshCandles);
    return;
  }
  const chainBox = h("div");
  const expBox = h("div", { class: "exp-row" });
  const chainUpd = updatedEl();
  main.append(section("Option chain", h("span", { class: "row small muted" }, chainUpd, h("span", { text: LIVE.open ? "· refreshes every 5 s · no orders from this app" : "· no orders from this app" })), card(expBox, chainBox)));
  let exps = [];
  try { exps = (await api(`/api/live/expiries/${key}`)).expiries || []; } catch { /* use the NSE file's expiries below */ }
  if (!exps.length) {
    try { exps = (await api(`/api/options/${key}`, { noCache: true })).chain.expiries || []; }
    catch (e) { chainBox.append(h("p", { class: "muted", text: /SENSEX|BANKEX/.test(key) ? `${q0.name} is a BSE index: its option chain is only available live in market hours (9:15–15:30).` : e.message })); return; }
  }
  if (!FNO.expiry[key] || !exps.includes(FNO.expiry[key])) FNO.expiry[key] = exps[0];
  const drawExp = () => expBox.replaceChildren(...exps.slice(0, 8).map((e) => h("button", { type: "button", class: "exp-chip", "aria-pressed": String(e === FNO.expiry[key]),
    text: new Date(e + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" }), onclick: () => { FNO.expiry[key] = e; drawExp(); loadChain(); } })));
  drawExp();
  let first = true;
  const scrollToSpot = (el, tries = 0) => {
    if (!first) return;
    if (!el.isConnected) { if (tries < 40) setTimeout(() => scrollToSpot(el, tries + 1), 50); return; }
    first = false;
    const s = el.querySelector(".spot-row"), w = el.querySelector(".chain-wrap");
    if (s && w) w.scrollTop = Math.max(0, s.offsetTop - w.clientHeight / 2);
  };
  const loadChain = async () => {
    const want = FNO.expiry[key], mk = key + "|" + want;
    // switching expiry: draw the last copy we have at once, then refresh it
    if (CHAIN_MEM[mk] && chainBox._mk !== mk) drawChain(CHAIN_MEM[mk], mk);
    else if (chainBox._mk !== mk) chainBox.classList.add("chain-busy");
    try {
      const r = await api(`/api/options/${key}?expiry=${want}`, { noCache: true });
      CHAIN_MEM[mk] = r;
      if (FNO.expiry[key] !== want) return;  // the user picked another expiry meanwhile
      drawChain(r, mk);
    } catch (e) { if (FNO.expiry[key] === want) { chainBox.classList.remove("chain-busy"); chainBox.replaceChildren(h("p", { class: "muted", text: /SENSEX|BANKEX/.test(key) ? `${q0.name} is a BSE index: its option chain is only available live in market hours (9:15–15:30).` : "Option chain unavailable: " + e.message })); } }
  };
  const drawChain = (r, mk) => {
    chainBox.classList.remove("chain-busy");
    {
      const c = r.chain;
      // same layout as on screen? then only swap the cells that changed (no full rebuild = no freeze on phones)
      const atmI = c.strikes.findIndex((s) => isNum(c.spot) && s.strike >= c.spot);
      const r80 = c.range && c.range["80"];
      const sig = [c.source, c.expiry, c.strikes.map((s) => s.strike).join(","), atmI, r80 ? c.strikes.filter((s) => s.strike >= r80[0] && s.strike <= r80[1]).length + ":" + atmI : "",
        !!(c.spike && c.spike.available), !!(c.spike && c.spike.forecast), !!(c.future && c.future.neo), CHAIN_ALL].join("|");
      const oldRoot = chainBox.querySelector(":scope > div");
      if (c.source !== "eod" && oldRoot && chainBox._sig === sig && oldRoot.querySelector(".chain-wrap")) {
        patchChain(oldRoot, c);
        chainBox._mk = mk;
        markUpdated(chainUpd);
        return;
      }
      chainBox._sig = sig;
      chainBox._mk = mk;
      const oldWrap = chainBox.querySelector(".chain-wrap"), keep = oldWrap ? oldWrap.scrollTop : null;
      chainBox.replaceChildren(
        ...(c.source === "eod" ? [h("p", { class: "tiny muted", style: { margin: "0 0 8px" }, text: `Market closed: showing NSE's end-of-day chain for ${fmtDate(c.as_of)}.` })] : []),
        optionChain(c));
      if (keep !== null && chainBox.querySelector(".chain-wrap")) chainBox.querySelector(".chain-wrap").scrollTop = keep;
      markUpdated(chainUpd);
      scrollToSpot(chainBox);
    }
  };
  await loadChain();
  let n5 = 0;
  if (LIVE.open) every(5000, () => { loadChain(); if (++n5 % 12 === 0) refreshCandles(); });
}

// next 5-30 min forecast cone (80% / 50% bands), tested: the 80% band held ~79% of the time on unseen months
function coneChart(f, name) {
  const W = 340, H = 150, P = 6;
  const past = f.past || [], cone = f.cone || [];
  if (past.length < 2 || !cone.length) return null;
  const n = past.length + cone.length;
  const ys = [...past.map((p) => p.c), ...cone.flatMap((k) => [k.p10, k.p90])];
  const lo = Math.min(...ys), hi = Math.max(...ys), span = hi - lo || 1;
  const X = (i) => P + (i / (n - 1)) * (W - 2 * P), Y = (v) => P + (1 - (v - lo) / span) * (H - 2 * P);
  const i0 = past.length - 1;
  const band = (a, b) => [[i0, f.spot], ...cone.map((k, j) => [i0 + 1 + j, k[a]])].map(([i, v]) => `${X(i)},${Y(v)}`).join(" ") + " " +
    [...cone.map((k, j) => [i0 + 1 + j, k[b]]).reverse(), [i0, f.spot]].map(([i, v]) => `${X(i)},${Y(v)}`).join(" ");
  const line = past.map((p, i) => `${X(i)},${Y(p.c)}`).join(" ");
  const svg = `<svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" preserveAspectRatio="none" aria-hidden="true">
    <polygon points="${band("p10", "p90")}" fill="var(--accent, #3b82f6)" opacity=".14"/>
    <polygon points="${band("p25", "p75")}" fill="var(--accent, #3b82f6)" opacity=".22"/>
    <polyline points="${line}" fill="none" stroke="currentColor" stroke-width="1.6"/>
    <line x1="${X(i0)}" x2="${X(i0)}" y1="${P}" y2="${H - P}" stroke="currentColor" stroke-dasharray="3 3" opacity=".35"/></svg>`;
  const end = cone[cone.length - 1], mid = cone[2];
  return h("div", { class: "glass card cone-card" },
    h("div", { class: "row between" }, h("strong", { class: "small", text: `${name || ""} next 30 min` }), h("span", { class: "tiny muted", text: `now ${num(f.spot)}` })),
    Object.assign(h("div", { class: "cone-svg" }), { innerHTML: svg }), // numbers only (no user text) in this SVG
    h("div", { class: "small num", text: `By ${mid.t}: 80% chance ${num(mid.p10, 0)}–${num(mid.p90, 0)} · By ${end.t}: 80% chance ${num(end.p10, 0)}–${num(end.p90, 0)}` }),
    h("div", { class: "tiny muted", text: `Confidence: the 80% band held ${pct(f.coverage80, 0)} of the time on unseen months. ${f.direction}` }));
}
let CHAIN_ALL = false;
const CHAIN_MEM = {};  // "NIFTY|2026-11-09" -> last chain reply, so switching expiry draws at once
/* Live update of a chain already on screen: only text, classes and bar widths change (no new elements), so phones
   don't freeze every 5 s. Called only when the layout (expiry, strikes, spot row, shaded range) is the same. */
function patchChain(root, c) {
  const cells = {};
  root.querySelectorAll("td[data-k]").forEach((td) => { cells[td.dataset.k] = td; });
  const maxOi = Math.max(1, ...c.strikes.flatMap((s) => [(s.ce || {}).oi || 0, (s.pe || {}).oi || 0]));
  const qty = (x) => { if (!isNum(x)) return "–"; const a = Math.abs(x); return a >= 1e7 ? (x / 1e7).toFixed(2) + "Cr" : a >= 1e5 ? (x / 1e5).toFixed(2) + "L" : a >= 1e3 ? (x / 1e3).toFixed(1) + "K" : num(x, 0); };
  const txt = (el, t, k) => { if (!el) return; if (el.textContent !== t) el.textContent = t; if (k !== undefined && el.className !== k) el.className = k; };
  for (const s of c.strikes) {
    for (const side of ["ce", "pe"]) {
      const leg = s[side] || {};
      const td = cells[s.strike + side];
      if (td) {
        const px = td.querySelector(".num.strong");
        const before = px ? parseFloat(px.textContent.replace(/,/g, "")) : NaN;
        if (px) setLive(px, num(leg.ltp), isNum(before) && isNum(leg.ltp) ? Math.sign(leg.ltp - before) : 0);
        txt(td.querySelector(".tiny.num"), isNum(leg.change_pct) ? spct(leg.change_pct) : "", "tiny num " + cls(leg.change));
        const a = leg.ai, ai = td.querySelector(".ai-chance");
        if (a && ai) txt(ai, `${Math.round(a.p * 100)}%` + (Math.abs(a.p - a.p_normal) >= 0.005 ? (a.p > a.p_normal ? " ▲" : " ▼") : ""), "ai-chance " + (a.p >= 0.5 ? "good" : a.p >= 0.35 ? "mid" : "low"));
        const fc = td.querySelector(".fc-line");
        if (fc && leg.fc && leg.fc["30"]) txt(fc, `30m ${num(leg.fc["30"][0], leg.fc["30"][0] < 10 ? 1 : 0)}–${num(leg.fc["30"][1], leg.fc["30"][1] < 10 ? 1 : 0)}`);
      }
      const oc = cells["oi" + s.strike + side];
      if (oc) {
        const bar = oc.querySelector(".oi-bar"), w = Math.round(((leg.oi || 0) / maxOi) * 100) + "%";
        if (bar && bar.style.width !== w) bar.style.width = w;
        const t = oc.querySelector(".oi-txt");
        if (t) {
          txt(t.firstElementChild, qty(leg.oi));
          const d = leg.oi_change, dEl = t.children[1];
          if (dEl && d) txt(dEl, " (" + (d > 0 ? "+" : "") + qty(d) + ")", "tiny " + cls(d));
        }
      }
    }
  }
  const st = root.querySelector(".chain-stats");
  if (st) {
    const vals = [num(c.spot), c.future ? num(c.future.ltp) : "–", isNum(c.pcr) ? c.pcr.toFixed(2) : "–", num(c.max_pain, 0)];
    [...st.querySelectorAll(".v")].slice(0, 4).forEach((el, i) => txt(el, vals[i]));
  }
  const pill = root.querySelector(".spot-pill");
  if (pill) txt(pill, `${c.underlying || ""} ${num(c.spot)}`);
}
function optionChain(c) {
  const spot = c.spot;
  const maxOi = Math.max(1, ...c.strikes.flatMap((s) => [(s.ce || {}).oi || 0, (s.pe || {}).oi || 0]));
  const stats = h("div", { class: "chain-stats" }, ...[
    ["Spot", num(spot)], ["Future", c.future ? num(c.future.ltp) : "–"], ["PCR (OI)", isNum(c.pcr) ? c.pcr.toFixed(2) : "–"],
    ["Max pain", num(c.max_pain, 0)], ["Lot size", num(c.lot_size, 0)], ["Expiry", fmtDate(c.expiry)],
    ...(c.range && c.range["80"] ? [["80% range by 15:15", `${num(c.range["80"][0], 0)}–${num(c.range["80"][1], 0)}`]] : [])]
    .map(([k, v]) => h("div", null, h("div", { class: "k", text: k }), h("div", { class: "v num", text: v }))));
  const qty = (x) => { if (!isNum(x)) return "–"; const a = Math.abs(x); return a >= 1e7 ? (x / 1e7).toFixed(2) + "Cr" : a >= 1e5 ? (x / 1e5).toFixed(2) + "L" : a >= 1e3 ? (x / 1e3).toFixed(1) + "K" : num(x, 0); };
  const oiCell = (leg, side, strike) => {
    const oi = (leg || {}).oi, d = (leg || {}).oi_change;
    return h("td", { class: "oi " + side, dataset: { k: "oi" + strike + side } }, h("span", { class: "oi-bar " + side, style: { width: Math.round(((oi || 0) / maxOi) * 100) + "%" } }),
      h("span", { class: "oi-txt num" }, h("span", { text: qty(oi) }),
        d ? h("span", { class: "tiny " + cls(d), text: " (" + (d > 0 ? "+" : "") + qty(d) + ")" }) : null));
  };
  const ltpCell = (leg, strike, side) => {
    const a = (leg || {}).ai;
    const td = h("td", { class: "ltp", dataset: { k: strike + side } }, h("div", { class: "num strong", text: num((leg || {}).ltp) }),
      h("div", { class: "tiny num " + cls((leg || {}).change), text: isNum((leg || {}).change_pct) ? spct(leg.change_pct) : "" }),
      a ? h("div", { class: "ai-chance " + (a.p >= 0.5 ? "good" : a.p >= 0.35 ? "mid" : "low"),
        title: `Chance this buy is in profit at 15:15 after charges: ${pct(a.p, 0)} (normal ${pct(a.p_normal, 0)}). ` +
          (isNum(a.breakeven) ? `Needs the underlying to move ${spct(a.breakeven, 2)}. ` : "Can't break even today. ") + `IV ${pct(a.iv, 1)}. Avg result per lot ${inr(a.exp_lot, 0)}.`,
        text: `${Math.round(a.p * 100)}%` + (Math.abs(a.p - a.p_normal) >= 0.005 ? (a.p > a.p_normal ? " ▲" : " ▼") : "") }) : null,
      leg && leg.fc && leg.fc["30"] ? h("div", { class: "fc-line num", title: `80% range of this premium: in 15 min ₹${num(leg.fc["15"][0])}–${num(leg.fc["15"][1])}, in 30 min ₹${num(leg.fc["30"][0])}–${num(leg.fc["30"][1])}. Checked on recorded live prices: held 83–88% of the time. How far it may move, not which way.`,
        text: `30m ${num(leg.fc["30"][0], leg.fc["30"][0] < 10 ? 1 : 0)}–${num(leg.fc["30"][1], leg.fc["30"][1] < 10 ? 1 : 0)}` }) : null);
    if (leg && leg.neo) {
      const inst = { kind: "option", symbol: leg.symbol, neo: leg.neo, label: leg.symbol, lot: c.lot_size, expiry: c.expiry, strike, underlying: c.underlying || c.key, price: leg.ltp };
      const b = h("button", { type: "button", class: "ltp-btn", "aria-label": `Open chart for ${leg.symbol}`, title: "Open chart",
        onclick: () => openChart({ kind: "contract", key: leg.neo, title: leg.symbol, sub: `Lot ${num(c.lot_size, 0)} · expiry ${fmtDate(c.expiry)}`, ranges: ["1D", "1W", "1M"], trade: inst,
          quote: { ltp: leg.ltp, change: leg.change, change_pct: leg.change_pct, oi: leg.oi } }) },
        ...td.childNodes);
      td.replaceChildren(b, h("span", { class: "chain-trade" }, tradeBtns(inst, true)));
    }
    return td;
  };
  const rows = [];
  let spotDone = false;
  // show the 10 strikes on each side of the price; the rest behind one button (no scroll box)
  const atm = Math.max(0, c.strikes.findIndex((s) => isNum(spot) && s.strike >= spot));
  const NEAR = 10;
  let si = -1;
  for (const s of c.strikes) {
    si++;
    if (!spotDone && isNum(spot) && s.strike >= spot) {
      rows.push(h("tr", { class: "spot-row" }, h("td", { colspan: 5 }, h("span", { class: "spot-pill num", text: `${c.underlying || ""} ${num(spot)}` }))));
      spotDone = true;
    }
    const inRng = c.range && c.range["80"] && s.strike >= c.range["80"][0] && s.strike <= c.range["80"][1];
    rows.push(h("tr", { class: [Math.abs(si - atm) > NEAR ? "far" : "", inRng ? "in-range" : ""].join(" ").trim() || null },
      oiCell(s.ce, "ce", s.strike), Object.assign(ltpCell(s.ce, s.strike, "ce"), { className: "ltp" + (s.strike < spot ? " itm" : "") }),
      h("td", { class: "strike num", text: num(s.strike, 0) }),
      Object.assign(ltpCell(s.pe, s.strike, "pe"), { className: "ltp" + (s.strike > spot ? " itm" : "") }), oiCell(s.pe, "pe", s.strike)));
  }
  const tbl = h("table", { class: "chain" },
    h("thead", null, h("tr", null, h("th", { colspan: 2, class: "side", text: "CALLS" }), h("th", { text: "" }), h("th", { colspan: 2, class: "side", text: "PUTS" })),
      h("tr", null, h("th", { text: "OI (chg)" }), h("th", { text: "LTP" }), h("th", { class: "strike", text: "Strike" }), h("th", { text: "LTP" }), h("th", { text: "OI (chg)" }))),
    h("tbody", null, ...rows));
  const sp = c.spike && c.spike.available ? c.spike : null;
  const spTxt = (s, name) => s ? h("span", { class: "spike-pill" + (s.x >= 2.5 ? " hot" : ""), text: `${name} ${pct(s.p, 0)}` + (s.x ? ` (normal ${pct(s.normal, 0)})` : "") }) : null;
  return h("div", null, stats,
    sp && sp.forecast ? coneChart(sp.forecast, c.underlying) : null,
    sp ? h("div", { class: "spike-row", title: "Chance that the ATM option jumps +20% within 20 minutes. Tested on unseen months: it spots busy moments well (top scores spiked 37–51% of the time vs 3–13% normally), but BUYING on it lost money, because spikes come with big swings both ways. Information only." },
      h("span", { class: "small strong", text: `⚡ Spike chance, next 20 min (as of ${sp.as_of})` }), spTxt(sp.call, "ATM call +20%"), spTxt(sp.put, "ATM put +20%"),
      h("span", { class: "tiny muted", text: "Not a buy signal" })) : null,
    c.range && c.range["80"] ? h("p", { class: "tiny muted", style: { margin: "0 0 8px" }, text: `Shaded strikes: 80% chance ${c.underlying || "the price"} is between ${num(c.range["80"][0], 0)} and ${num(c.range["80"][1], 0)} at 15:15 (held about 80% of the time on unseen months). Shows how far it may move, not which way.` }) : null,
    c.future && c.future.neo ? h("div", { class: "row small", style: { margin: "0 0 10px", gap: "10px" } }, h("span", { class: "muted", text: `Future ${c.future.symbol || ""} ${num(c.future.ltp)}` }),
      tradeBtns({ kind: "future", symbol: c.future.symbol || (c.underlying + " FUT"), neo: c.future.neo, label: c.future.symbol || c.underlying + " FUT", lot: c.lot_size, underlying: c.underlying, price: c.future.ltp }, true)) : null,
    h("div", { class: "chain-wrap" + (CHAIN_ALL ? " all" : "") }, tbl),
    rows.some((r) => r.classList.contains("far")) ? h("button", { type: "button", class: "btn ghost chain-more", text: CHAIN_ALL ? "Show strikes near the price" : `Show all ${c.strikes.length} strikes`,
      onclick: (e) => { const w = e.currentTarget.previousSibling; CHAIN_ALL = w.classList.toggle("all"); e.currentTarget.textContent = CHAIN_ALL ? "Show strikes near the price" : `Show all ${c.strikes.length} strikes`; } }) : null);
}

/* ======================================================= expanded chart */
const EXPAND_ICON = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/></svg>';
function expandBtn(onclick) {
  const b = h("button", { type: "button", class: "toggle expand-btn", "aria-label": "Expand chart", title: "Expand chart", onclick });
  b.innerHTML = EXPAND_ICON + "<span>Expand</span>";
  return b;
}
/** Live loaders by kind: returns {quote, candles} from the API. */
const LIVE_SRC = {
  index: (k, r, iv) => api(`/api/live/index/${encodeURIComponent(k)}?range=${r}${iv ? "&interval=" + iv : ""}`),
  stock: (k, r, iv) => api(`/api/live/stock/${encodeURIComponent(k)}?range=${r}${iv ? "&interval=" + iv : ""}`),
  contract: (k, r, iv) => api(`/api/live/contract?neo=${encodeURIComponent(k)}&range=${r}${iv ? "&interval=" + iv : ""}`),
};
/* Candle sizes Kotak supports, and which ones make sense for each range (Groww-style picker) */
const IV_LABEL = { "1min": "1m", "3min": "3m", "5min": "5m", "10min": "10m", "15min": "15m", "30min": "30m", "60min": "1h", D: "1D", W: "1W" };
const IV_FOR = { "1D": ["1min", "3min", "5min", "15min", "30min", "60min"], "1W": ["5min", "15min", "30min", "60min"],
  "1M": ["30min", "60min", "D"], "6M": ["D", "W"], "1Y": ["D", "W"], "3Y": ["W"], "5Y": ["W"] };
let modalTimer = null;
function openChart({ kind, key, title, sub, range = "1D", ranges = ["1D", "1W", "1M", "6M", "1Y", "3Y", "5Y"], trade = null, quote = null }) {
  const prevFocus = document.activeElement;
  let cur = range, candles = CHART_PREFS.candles, iv = null, live = null, seq = 0, lastQ = null;
  if (!trade && kind === "stock") trade = { kind: "equity", symbol: key };
  if (trade) trade = { ...trade, get price() { return lastQ && isNum(lastQ.ltp) ? lastQ.ltp : this._p; }, _p: trade.price };
  const head = h("div", { class: "modal-head" });
  const box = h("div", { class: "chart-box tall-chart" });
  const ctl = h("div", { class: "chart-controls" });
  const upd = updatedEl();
  const close = () => {
    clearInterval(modalTimer); stopTicks("modal");
    overlay.classList.add("closing");
    setTimeout(() => overlay.remove(), 200);
    document.removeEventListener("keydown", onKey);
    document.body.classList.remove("no-scroll");
    prevFocus && prevFocus.focus && prevFocus.focus();
  };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  const closeBtn = h("button", { type: "button", class: "icon-btn", "aria-label": "Close", text: "✕", onclick: close });
  const dlg = h("div", { class: "glass modal", role: "dialog", "aria-modal": "true", "aria-label": title + " chart" },
    h("div", { class: "row between modal-top" }, h("div", { class: "modal-title" }, h("h2", { class: "idx-title", text: title }), sub ? h("div", { class: "small muted", text: sub }) : null),
      h("div", { class: "row modal-acts" }, trade ? tradeBtns(trade) : null, closeBtn)),
    head, box, ctl,
    h("div", { class: "row between wrap tiny muted zoom-help" }, h("span", { text: "Drag on the chart to see prices · pinch or scroll to zoom · double-tap to reset" }), upd));
  const overlay = h("div", { class: "modal-backdrop chart-full", onclick: (e) => { if (e.target === overlay) close(); } }, dlg);
  document.body.append(overlay);
  document.body.classList.add("no-scroll");
  document.addEventListener("keydown", onKey);
  closeBtn.focus();
  let lastShown = null;
  const drawHead = (q, open) => {
    lastQ = q;
    if (scrub.active()) return;
    const pe = head.querySelector(".price-big");
    if (pe && isNum(q.ltp)) { // tick: update the numbers in place (flash), keep layout still
      setLive(pe, num(q.ltp), lastShown === null ? 0 : Math.sign(q.ltp - lastShown));
      lastShown = q.ltp;
      const de = head.querySelector(".delta-big");
      de.className = "delta-big num " + cls(q.change);
      de.textContent = chg(q) + (open ? " · live" : " · market closed");
      return;
    }
    lastShown = isNum(q.ltp) ? q.ltp : null;
    head.replaceChildren(h("div", { class: "price-big num", text: num(q.ltp) }),
      h("div", { class: "delta-big num " + cls(q.change), text: chg(q) + (open ? " · live" : " · market closed") }),
      h("div", { class: "ohlc-row small" }, ...[["Open", q.open], ["High", q.high], ["Low", q.low], ["Prev. close", q.prev_close], ...(isNum(q.oi) && q.oi ? [["OI", q.oi]] : [])]
        .map(([k, v]) => h("div", null, h("span", { class: "muted", text: k + " " }), h("strong", { class: "num", text: k === "OI" ? num(v, 0) : num(v) })))));
  };
  const scrub = scrubHead(() => head.querySelector(".price-big"), () => head.querySelector(".delta-big"), { fmt: num, when: (p) => cur === "1D" ? tm(p.x) : ["D", "W"].includes(iv) ? fmtDate(new Date(p.x).toISOString().slice(0, 10)) : dm(p.x) + ", " + tm(p.x) });
  const drawCtl = () => {
    const ivs = IV_FOR[cur] || [];
    if (!ivs.includes(iv)) iv = ivs[0];
    const ivSel = h("select", { "aria-label": "Candle interval", class: "iv-select", onchange: (e) => { iv = e.target.value; load(); } },
      ...ivs.map((v) => h("option", { value: v, selected: v === iv ? true : null, text: IV_LABEL[v] + " candles" })));
    ctl.replaceChildren(tabs(ranges.map((r) => [r, r]), cur, (r) => { cur = r; drawCtl(); load(); }, "Chart range"),
      h("div", { class: "toggles" }, ivSel, toggleBtn("kind", candles, "Candles", (e) => { candles = !candles; e.currentTarget.setAttribute("aria-pressed", String(candles)); load(true); })));
  };
  // quiet = re-use the last data (toggle) or refresh without the loading dim
  let lastD = null;
  const load = async (reuse = false, quiet = false) => {
    const my = ++seq;
    try {
      if (!reuse || !lastD) {
        if (!quiet) box.classList.add("busy");
        lastD = await LIVE_SRC[kind](key, cur, iv);
      }
      if (my !== seq) return;
      const d = lastD;
      if (!reuse && !quiet) { lastShown = null; head.replaceChildren(); }
      drawHead(d.quote || {}, d.market_open);
      live = drawLiveChart(box, d, cur, title + " " + cur, { height: 360, fill: true, candles, zoom: true, onScrub: scrub });
      markUpdated(upd);
      startTicks("modal", kind, key, () => live, (q, t) => { drawHead({ ...d.quote, ...q }, t.market_open); markUpdated(upd, t); });
    } catch (e) { if (my === seq) box.replaceChildren(h("p", { class: "muted", text: e.message })); }
    if (my === seq) box.classList.remove("busy");
  };
  drawCtl();
  if (quote && isNum(quote.ltp)) drawHead(quote, LIVE.open);  // price at once (from the chain); candles follow
  load();
  clearInterval(modalTimer);
  if (LIVE.open) modalTimer = setInterval(() => { if (!document.hidden) load(false, true); }, 60000);
}

/* =================================================================== how it works */
function pageHow(main) {
  const step = (n, t, p) => h("div", { class: "glass card how-step" }, h("div", { class: "how-n", text: n }), h("div", null, h("h3", { text: t }), h("p", { class: "muted", text: p })));
  main.append(h("h1", { class: "page-title", text: "How LetsTrade works" }),
    h("p", { class: "page-sub", text: "In 1 minute, no jargon." }),
    h("div", { class: "stack" },
      step("1", "It collects popular trading tricks", "Things people share online, like \"buy when the price breaks a 20-day high on big volume\". There are 35 of them in the Knowledge section."),
      step("2", "It tests each one on 10+ years of real NSE prices", "Including brokerage, taxes and slippage. Most tricks that sound good lose money after costs, and the app tells you that honestly."),
      step("3", "Every evening it looks at the Nifty 200", "If some tested patterns show up on a stock, the AI gives it a score: a % chance like \"in the past, setups like this ended in profit X times out of 100\"."),
      step("4", "The buy line", "A stock is shown as a possible buy only when its score is above the buy line. The line is set from past tests so that stocks above it actually did better than average. Below the line = \"watch only\"."),
      step("5", "No-trade mode", "If, in testing on data the AI never saw, its picks didn't beat simply buying everything, it switches the buy line off and suggests nothing. That's the situation today: it found no reliable edge, so it stays out. Staying out is a valid answer."),
      step("6", "You decide", "The app never places orders. You see the plan (buy price, stop-loss, target, quantity), then decide in your own broker app. It keeps a record of every suggestion so you can check if it was right.")),
    h("div", { class: "glass card", style: { marginTop: "18px" } }, h("h3", { style: { marginTop: 0 }, text: "Reading a score" }),
      h("div", { class: "grid g-2" },
        h("div", null, h("p", { class: "small", style: { marginTop: 0 }, text: "Example 1: above the buy line" }), scoreMeter(0.58, { base: 0.45, line: 0.53 })),
        h("div", null, h("p", { class: "small", style: { marginTop: 0 }, text: "Example 2: practice mode (no buy line)" }), scoreMeter(0.43, { base: 0.40 }))),
      h("div", { class: "howto" },
        h("div", null, h("b", { text: "The big %" }), "Out of 100 past cases that looked like this, how many ended in profit after all charges. It is checked, not guessed: 60% means it really happened about 60 times in 100."),
        h("div", null, h("b", { text: "| Normal" }), "The chance for a random stock or moment. The score only matters if it is clearly above normal."),
        h("div", null, h("b", { text: "▮ Buy line" }), "Set from past tests. Only scores past it made money after costs. No buy line = the AI found no edge, so nothing is a buy."),
        h("div", null, h("b", { text: "Option chain %" }), "Under each option price: the chance that buying it now shows a profit at 15:15 after charges and time decay. ▲/▼ = better/worse than without the AI."))));
}

/* =================================================================== more */
function pageMore(main) {
  main.append(h("h1", { class: "page-title", text: "More" }), h("div", { class: "grid g-2" },
    [["#/papertrade", "🧾", "Paper trading (live)", "The AI's picks traded on paper every day, results each evening"], ["#/how", "💡", "How it works", "The AI and its % scores, in simple words"], ["#/radar", "📡", "Intraday radar", "AI % chance for every F&O stock"], ["#/intraday", "⏱️", "Intraday lab", "Do day-trading setups work after costs?"], ["#/knowledge", "📚", "Knowledge", "Every technique, tested"], ["#/ai", "🧠", "AI model", "How predictions are made and checked"], ["#/backtests", "📈", "Backtests", "Portfolio simulations"],
      ["#/progress", "🛠️", "Project progress", "Milestones and tasks"], ["#/setups", "🎯", "Track record", "Every prediction, scored"]]
      .map(([href, icon, t, sub]) => h("a", { class: "glass stock-card", href }, h("div", { class: "big", style: { fontSize: "28px" }, text: icon }), h("strong", { text: t }), h("span", { class: "small muted", text: sub })))));
}

/* ================================================================== IPO */
const IPO_TABS = [["open", "Open now"], ["upcoming", "Upcoming"], ["allotment", "Allotment / listing soon"], ["listed", "Recently listed"]];
async function pageIpo(main, params) {
  main.append(h("h1", { class: "page-title", text: "IPOs" }));
  let d;
  try { d = await api("/api/ipo"); } catch (e) { main.append(card(h("p", { class: "muted", text: e.message }))); return; }
  const items = d.items || [];
  const fmtD = (s) => s ? new Date(s + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" }) : "–";
  const st = { tab: params?.get?.("tab") || (items.some((i) => i.status === "open") ? "open" : "upcoming") };

  // ---------- allotment checker (one place for every IPO)
  const pan = h("input", { class: "pan-in", placeholder: "PAN (e.g. ABCDE1234F)", maxlength: 10, autocomplete: "off", "aria-label": "PAN", spellcheck: "false",
    oninput: (e) => { e.target.value = e.target.value.toUpperCase().replace(/[^A-Z0-9]/g, ""); } });
  const pick = h("select", { "aria-label": "IPO" }, ...items.filter((i) => i.symbol && ["allotment", "listed", "open"].includes(i.status))
    .map((i) => h("option", { value: i.symbol + "|" + (i.series || "EQ"), text: i.name })));
  const out = h("div", { class: "allot-out" });
  const check = async () => {
    const p = pan.value.trim();
    if (!/^[A-Z]{5}[0-9]{4}[A-Z]$/.test(p)) { toast("Enter a valid 10-character PAN", true); pan.focus(); return; }
    const [sym, ser] = pick.value.split("|");
    out.replaceChildren(h("p", { class: "small muted", text: "Finding the registrar…" }));
    let det;
    try { det = await api(`/api/ipo/${sym}?series=${ser}`); } catch (e) { out.replaceChildren(h("p", { class: "small muted", text: e.message })); return; }
    // copying can hang or be refused inside phone apps: never wait for it
    const copied = await Promise.race([navigator.clipboard ? navigator.clipboard.writeText(p).then(() => true, () => false) : Promise.resolve(false), new Promise((r) => setTimeout(() => r(false), 800))]);
    out.replaceChildren(h("p", { class: "small", text: copied ? "PAN copied. Paste it on the official page:" : `Your PAN: ${p}. Enter it on the official page:` }),
      h("div", { class: "row wrap" }, det.allotment.map((a, i) => h("a", { class: "btn " + (i === 0 ? "primary" : "ghost"), href: a.url, target: "_blank", rel: "noopener noreferrer", text: a.label + " ↗" }))));
  };
  main.append(h("div", { class: "glass card allot" },
    h("h2", { class: "side-h", style: { margin: 0 }, text: "🎯 Allotment checker" }),
    h("form", { class: "allot-form", onsubmit: (e) => { e.preventDefault(); check(); } }, pick, pan, h("button", { class: "btn primary", type: "submit", text: "Check allotment" })),
    out));

  // ---------- list
  const list = h("div");
  const bar = h("nav", { class: "subnav", "aria-label": "IPO status" });
  const draw = () => {
    bar.replaceChildren(...IPO_TABS.map(([k, t]) => h("a", { href: "#", "aria-current": k === st.tab ? "page" : null, onclick: (e) => { e.preventDefault(); st.tab = k; draw(); } },
      t + " ", h("span", { class: "count", text: String(items.filter((i) => i.status === k).length) }))));
    const rows = items.filter((i) => i.status === st.tab).sort((a, b) => (st.tab === "listed" ? (b.listing || "").localeCompare(a.listing || "") : (a.open || "").localeCompare(b.open || "")));
    list.replaceChildren(rows.length ? h("div", { class: "ipo-grid" }, rows.map(ipoCard)) : card(h("p", { class: "muted", style: { margin: 0 }, text: "Nothing here right now." })));
  };
  const ipoCard = (i) => {
    const g = isNum(i.gmp), gp = i.gmp_pct;
    const more = h("div", { class: "ipo-more" });
    let loaded = false;
    const det = h("details", { class: "ipo-det", ontoggle: async (e) => {
      if (!e.target.open || loaded || !i.symbol) return;
      loaded = true; more.replaceChildren(h("p", { class: "tiny muted", text: "Loading details…" }));
      try {
        const x = await api(`/api/ipo/${i.symbol}?series=${i.series || "EQ"}`);
        const minAmt = x.lot && i.price_hi ? x.lot * i.price_hi : null;
        const tot = (x.subscription || []).find((s) => /total/i.test(s.category || "") && isNum(s.times));
        more.replaceChildren(h("div", { class: "ipo-facts compact" },
          ...[["Lot", x.lot ? x.lot + " shares" : "–"], ["Min. invest", minAmt ? inr(minAmt, 0) : "–"], ["Subscribed", tot && tot.times > 0 ? num(tot.times, 2) + "×" : "–"]]
            .map(([k, v]) => h("div", null, h("div", { class: "k", text: k }), h("div", { class: "v num", text: v })))));
      } catch (err) { more.replaceChildren(h("p", { class: "tiny muted", text: err.message })); }
    } }, h("summary", { text: "Lot & subscription" }), more);
    return h("div", { class: "glass ipo-card" },
      h("div", { class: "row between" },
        h("div", { class: "row", style: { minWidth: 0 } }, i.symbol && COMPANIES[i.symbol]?.logo ? avatar(i.symbol) : h("span", { class: "avatar logo", text: (i.name || "?").replace(/[^A-Za-z ]/g, "").split(" ").filter(Boolean).slice(0, 2).map((w) => w[0]).join("") }),
          h("div", { style: { minWidth: 0 } }, h("strong", { class: "clamp", text: (i.name || "").replace(/\s+Limited$/i, "") }),
            h("div", { class: "tiny muted", text: [i.symbol, i.board].filter(Boolean).join(" · ") }))),
        g ? h("div", { class: "gmp " + (i.gmp > 0 ? "up" : i.gmp < 0 ? "down" : "flat"), title: "Grey market premium (unofficial)" },
          h("div", { class: "gmp-k", text: "GMP" }), h("div", { class: "gmp-v num", text: (i.gmp >= 0 ? "+" : "−") + "₹" + Math.abs(i.gmp) }),
          isNum(gp) ? h("div", { class: "gmp-p num", text: spct(gp, 1) }) : null) : h("div", { class: "gmp flat" }, h("div", { class: "gmp-k", text: "GMP" }), h("div", { class: "gmp-v", text: "–" }))),
      h("div", { class: "ipo-facts compact" },
        ...[["Price", i.price_band ? i.price_band.replace(/Rs\.?\s*/g, "₹") : (i.price_hi ? "₹" + i.price_hi : "–")],
          i.status === "listed" ? ["Listed", fmtD(i.listing)] : ["Dates", i.open ? `${fmtD(i.open)} – ${fmtD(i.close)}` : (i.dates || "–")],
          ["Est. listing", isNum(i.est_listing) ? "₹" + num(i.est_listing, 0) : "–"]].map(([k, v]) => h("div", null, h("div", { class: "k", text: k }), h("div", { class: "v num", text: v })))),
      ipoProfit(i),
      i.status === "listed" && isNum(i.listed_open_pct) ? h("div", { class: "ipo-profit" },
        h("div", { class: "ipo-profit-k", text: "Listing day result" }),
        h("div", { class: "ipo-profit-v num " + (i.listed_open_pct >= 0 ? "up" : "down"), text: `Opened ${spct(i.listed_open_pct, 1)} · closed ${spct(i.listed_close_pct, 1)}` }),
        h("div", { class: "tiny muted", text: "vs issue price, from the NSE file" })) : null,
      i.symbol ? det : null);
  };
  const ipoProfit = (i) => {
    const p = i.profit;
    if (!p || !isNum(p.per_share)) return null;
    const cls = p.per_share > 0 ? "up" : p.per_share < 0 ? "down" : "";
    const sign = (x) => (x >= 0 ? "+" : "−") + "₹" + num(Math.abs(x), 0);
    const kids = [h("div", { class: "ipo-profit-k", text: isNum(p.per_lot) ? "Expected listing profit · 1 lot" : "Expected listing profit · per share" })];
    if (isNum(p.per_lot)) {
      kids.push(h("div", { class: "ipo-profit-v num " + cls, text: `${sign(p.per_lot)}  (${spct(p.pct_net, 1)})` }),
        h("div", { class: "tiny muted", text: `${p.lot} shares · invest ₹${num(p.invest, 0)} · after ₹${num(p.charges, 0)} selling charges` }));
      if (isNum(p.per_lot_lo) && isNum(p.per_lot_hi))
        kids.push(h("div", { class: "tiny", text: `Usual range from past GMP misses: ${sign(p.per_lot_lo)} to ${sign(p.per_lot_hi)}` }));
    } else {
      kids.push(h("div", { class: "ipo-profit-v num " + cls, text: `${sign(p.per_share)} per share  (${spct(p.pct, 1)})` }));
    }
    kids.push(h("div", { class: "tiny muted", text: "Only if you get shares and sell at the listing open. GMP is an unofficial guess." }));
    return h("div", { class: "ipo-profit" }, ...kids);
  };
  const tr = d.gmp_track || {}, rc = d.recent || {};
  const facts = [];
  if (rc.n) facts.push(`Last ${rc.n} NSE listings: ${rc.above_issue} opened above the issue price, ${rc.below_issue} below; median open ${spct(rc.median_open, 1)}.`);
  facts.push(tr.n >= 5
    ? `GMP check, ${tr.n} IPOs: the listing open missed GMP by a median ${num(Math.abs(tr.median_abs_miss) * 100, 1)} pts; GMP was too high ${tr.gmp_too_high} times.`
    : `GMP check: the app logs GMP every evening and compares it with the real listing. ${tr.n || 0} of the 5 listings it needs are logged so far.`);
  main.append(h("div", { class: "glass card ipo-sum" }, h("div", { class: "ipo-profit-k", text: "How listings went" }), ...facts.map((t) => h("p", { class: "small", text: t }))));
  main.append(bar, list);
  draw();
}

/* ================================================================== router */
const ROUTES = { "": ["markets", pageExplore], setups: ["lab", pageSetups], knowledge: ["lab", pageKnowledge], ai: ["lab", pageAI],
  journal: ["journal", pageJournal], backtests: ["settings", pageBacktests], progress: ["settings", pageProgress], more: ["lab", pageSetups], how: ["settings", pageHow], settings: ["settings", pageSettings], portfolio: ["markets", pagePortfolio], intraday: ["lab", pageIntraday], radar: ["fno", pageRadar], papertrade: ["fno", pagePaperLive], ipo: ["ipo", pageIpo] };
const go = (hash) => { if (location.hash === hash) route(); else location.hash = hash; };
let routeSeq = 0, lastPath = null;
const skeleton = () => h("div", { class: "skeleton", "aria-busy": "true", "aria-label": "Loading" },
  h("div", { class: "sk sk-title" }), h("div", { class: "sk-row" }, h("div", { class: "sk sk-card" }), h("div", { class: "sk sk-card" }), h("div", { class: "sk sk-card" })),
  h("div", { class: "sk sk-block" }), h("div", { class: "sk sk-line" }), h("div", { class: "sk sk-line short" }));
async function route() {
  const seq = ++routeSeq;
  // a page change (link, back button) closes any open popup so it never stays on top of the next page
  document.querySelectorAll(".modal-backdrop").forEach((m) => m.remove());
  document.body.classList.remove("no-scroll");
  clearInterval(modalTimer); stopTicks("modal");
  const raw = location.hash.replace(/^#\/?/, "");
  const [path, query] = raw.split("?");
  const parts = path.split("/").filter(Boolean);
  const params = new URLSearchParams(query || "");
  const main = $("#main");
  const wrap = h("div");
  // keep the old page (dimmed) for a moment instead of flashing "Loading…"; most pages render from cache in < 150 ms
  main.classList.add("navigating");
  const slow = setTimeout(() => { if (seq === routeSeq) { main.classList.remove("navigating"); main.replaceChildren(skeleton()); } }, 160);
  let navKey;
  clearInterval(pageTimer);
  stopTicks("page");
  try {
    if (parts[0] === "stock" && parts[1]) {
      navKey = "markets";
      await pageStock(wrap, decodeURIComponent(parts[1]).toUpperCase());
    } else if (parts[0] === "alerts") {
      navKey = "markets";
      await pageAlerts(wrap);
    } else if (parts[0] === "watchlist") {
      navKey = "markets";
      await pageWatchlist(wrap);
    } else if (parts[0] === "options") {
      navKey = "fno";
      await pageOptions(wrap, parts[1] && decodeURIComponent(parts[1]));
    } else if (parts[0] === "fno" || parts[0] === "index") {
      navKey = "fno";
      await pageFno(wrap, parts[1] && decodeURIComponent(parts[1]));
    } else {
      const [key, fn] = ROUTES[parts[0] || ""] || ROUTES[""];
      navKey = key;
      await fn(wrap, parts[0] === "knowledge" ? parts[1] : params);
    }
  } catch (e) {
    wrap.replaceChildren(card(h("h2", { text: "Something went wrong" }), h("p", { class: "muted", text: e.message })));
  }
  if (seq !== routeSeq) return;
  clearTimeout(slow);
  main.classList.remove("navigating");
  const subKey = parts[0] === "index" ? "fno" : parts[0] === "more" ? "setups" : (parts[0] || "explore");
  if (parts[0] !== "stock") wrap.prepend(...[secnav(navKey, subKey)].filter(Boolean));
  main.replaceChildren(wrap);
  if (path !== lastPath) { window.scrollTo(0, 0); lastPath = path; }
  document.querySelectorAll("[data-route]").forEach((a) => a.removeAttribute("aria-current"));
  document.querySelectorAll(`[data-route="${navKey}"]`).forEach((a) => a.setAttribute("aria-current", "page"));
  document.title = "LetsTrade · " + (parts[0] === "stock" ? parts[1] : { markets: "Markets", fno: "F&O", ipo: "IPO", lab: "AI Lab", journal: "Journal", settings: "Settings" }[navKey] || navKey);
}

/* ================================================================== search */
function initSearch() {
  const input = $("#search-input"), list = $("#search-list");
  let active = -1, items = [];
  const close = () => { list.hidden = true; input.setAttribute("aria-expanded", "false"); active = -1; };
  const open = async () => {
    const q = input.value.trim().toUpperCase();
    if (!q) return close();
    const all = await stocks().catch(() => []);
    const uni = all.filter((x) => x.symbol.includes(q) || coName(x.symbol).toUpperCase().includes(q));
    const inUni = new Set(all.map((x) => x.symbol));
    const rest = Object.entries(COMPANIES).filter(([s, c]) => !inUni.has(s) && (s.includes(q) || (c.name || "").toUpperCase().includes(q)))
      .sort(([a], [b]) => (a.startsWith(q) ? 0 : 1) - (b.startsWith(q) ? 0 : 1) || a.localeCompare(b)).map(([s]) => ({ symbol: s, other: true }));
    items = [...uni, ...rest].slice(0, 10);
    list.replaceChildren(...items.map((x, i) => h("li", { role: "option", id: "opt-" + i }, h("button", { type: "button", tabindex: -1, onmousedown: (e) => e.preventDefault(), onclick: () => pick(x) },
      avatar(x.symbol), h("span", { style: { flex: 1, minWidth: 0 } }, h("strong", { class: "clamp", text: shortName(x.symbol) }), h("span", { class: "tiny muted", text: " " + x.symbol })),
      x.other ? h("span", { class: "tiny muted", text: "NSE" }) : h("span", { class: "small num " + cls(x.change), text: inr(x.price) + " " + spct(x.change) })))));
    if (!items.length) list.replaceChildren(h("li", { class: "muted small", style: { padding: "8px 10px" }, text: "No match" }));
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
  };
  const pick = (x) => { input.value = ""; close(); go("#/stock/" + x.symbol); };
  input.addEventListener("input", open);
  input.addEventListener("blur", () => setTimeout(close, 120));
  input.addEventListener("keydown", (e) => {
    if (list.hidden || !items.length) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      active = (active + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
      list.querySelectorAll("button").forEach((b, i) => b.classList.toggle("active", i === active));
      input.setAttribute("aria-activedescendant", "opt-" + active);
    } else if (e.key === "Enter") { e.preventDefault(); pick(items[Math.max(0, active)]); }
    else if (e.key === "Escape") close();
  });
}

/* ==================================================================== settings */
function setTheme(t) {
  if (t === "system") { localStorage.removeItem("mm-theme"); t = matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"; }
  else localStorage.setItem("mm-theme", t);
  const root = document.documentElement;
  if (root.dataset.theme !== t) {
    root.classList.add("theme-anim");
    clearTimeout(setTheme.t);
    setTheme.t = setTimeout(() => root.classList.remove("theme-anim"), 400);
  }
  root.dataset.theme = t;
  const m = document.querySelector('meta[name="theme-color"]');
  if (m) m.setAttribute("content", t === "dark" ? "#000000" : "#f4f2ee");
}
async function pageSettings(main) {
  const seg = (opts, cur, onPick, label) => h("div", { class: "tabs", role: "radiogroup", "aria-label": label },
    opts.map(([k, t]) => h("button", { type: "button", role: "radio", "aria-checked": String(k === cur), "aria-selected": String(k === cur), text: t,
      onclick: (e) => { onPick(k); e.currentTarget.parentNode.querySelectorAll("button").forEach((b) => { const on = b === e.currentTarget; b.setAttribute("aria-selected", on); b.setAttribute("aria-checked", on); }); } })));
  const row = (title, sub, ctl) => h("div", { class: "set-row" }, h("div", null, h("div", { class: "strong", text: title }), sub ? h("div", { class: "tiny muted", text: sub }) : null), ctl);
  const link = (href, ic, t, sub) => h("a", { class: "set-link", href }, h("span", { class: "set-ic", text: ic, "aria-hidden": "true" }),
    h("span", null, h("span", { class: "strong", text: t }), h("span", { class: "tiny muted", text: sub })), h("span", { class: "go", text: "›" }));
  const notif = "Notification" in window ? Notification.permission : "unsupported";
  const live = LIVE.on === false ? "Off" : LIVE.open ? "Live" : "Connected · market closed";
  main.append(h("h1", { class: "page-title", text: "Settings" }),
    h("div", { class: "glass card set-card" },
      row("Theme", null, seg([["light", "Light"], ["dark", "Dark"], ["system", "Auto"]], localStorage.getItem("mm-theme") || "system", setTheme, "Theme")),
      row("Default chart", null, seg([["line", "Line"], ["candle", "Candles"]], STOCK_PREFS.kind === "candle" ? "candle" : "line",
        (k) => { STOCK_PREFS.kind = k; CHART_PREFS.candles = k === "candle"; try { localStorage.setItem("mm-chart-kind", k); } catch { /* ignore */ } }, "Default chart")),
      row("Price alert notifications", notif === "granted" ? "On" : notif === "denied" ? "Blocked in browser settings" : null,
        notif === "default" ? h("button", { class: "btn ghost", type: "button", text: "Turn on", onclick: async (e) => { const p = await Notification.requestPermission(); e.target.replaceWith(h("span", { class: "pill " + (p === "granted" ? "ok" : ""), text: p === "granted" ? "On" : "Off" })); } })
          : h("span", { class: "pill " + (notif === "granted" ? "ok" : ""), text: notif === "granted" ? "On" : "Off" })),
      row("Live data (Kotak Neo, read-only)", null, h("span", { class: "pill " + (LIVE.open ? "ok" : ""), text: live })),
      STATE.status && STATE.status.auth ? row("Lock app", "Sign out on this device", h("button", { class: "btn ghost", type: "button", text: "Lock", onclick: async () => { await api("/api/logout", { method: "POST" }).catch(() => {}); location.href = "/login"; } })) : null,
      row("Refresh data", null, h("button", { class: "btn ghost", type: "button", text: "Refresh", onclick: () => { API_CACHE.clear(); STATE.stocks = null; toast("Refreshed"); } }))),
    h("div", { class: "glass card set-card" },
      link("#/how", "💡", "How it works", "The AI and its % scores, in simple words"),
      link("#/progress", "🛠️", "Project progress", "Milestones and tasks"),
      link("#/backtests", "🧪", "Backtests", "Portfolio simulations")),
    h("p", { class: "tiny muted", style: { textAlign: "center" }, text: "LetsTrade runs on your PC. Market data is read-only; it never places orders. Historical results under stated assumptions. Not investment advice." }));
}

/* ==================================================================== init */
function initTheme() {
  const saved = localStorage.getItem("mm-theme");
  const theme = saved || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  document.documentElement.dataset.theme = theme;
  // "Auto" follows the phone / PC setting live
  matchMedia("(prefers-color-scheme: dark)").addEventListener?.("change", () => { if (!localStorage.getItem("mm-theme")) setTheme("system"); });
  try { const k = localStorage.getItem("mm-chart-kind"); if (k) { STOCK_PREFS.kind = k; CHART_PREFS.candles = k === "candle"; } } catch { /* ignore */ }
  $("#theme-btn").addEventListener("click", () => setTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"));
}
initTheme();
initSearch();
window.addEventListener("hashchange", route);
// Prefetch a stock page's data when the pointer rests on its link, so the click opens instantly.
let prefetchT = null;
document.addEventListener("pointerover", (e) => {
  const a = e.target.closest && e.target.closest('a[href^="#/stock/"]');
  clearTimeout(prefetchT);
  if (!a) return;
  prefetchT = setTimeout(() => {
    const sym = decodeURIComponent(a.getAttribute("href").slice(8)).toUpperCase();
    const live = ["1D", "1W"].includes(STOCK_PREFS.range) && LIVE.on !== false;
    prefetch(`/api/stocks/${encodeURIComponent(sym)}?range=${live ? "1M" : STOCK_PREFS.range}`);
  }, 70);
});
Promise.all([loadStatus(), api("/api/companies").then((c) => Object.assign(COMPANIES, c)).catch(() => {})]).then(route).then(() => {
  // once the first page is up, quietly load the other main pages' data so every tab opens instantly
  const idle = window.requestIdleCallback || ((f) => setTimeout(f, 800));
  idle(() => ["/api/home", "/api/stocks", "/api/scan", "/api/knowledge", "/api/intelligence", "/api/intraday", "/api/paper"].forEach(prefetch));
});
tickerLoop();
setTimeout(alertLoop, 3000);
