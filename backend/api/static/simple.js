/* LetsTrade simple version: 4 tabs (Home · F&O · Portfolio · More), one visual per idea, and a Portfolio
   that shows every paper trade, yours and the AI's. Loaded after screens.js. Nothing in app.js is removed:
   the old pages stay reachable (#/orders = full order book, #/papertrade = AI trade details, #/radar-scores). */

/* ------------------------------------------------------------------ detail level (Simple / Pro) */
const DETAIL_KEY = "mm-detail";
const detail = () => (localStorage.getItem(DETAIL_KEY) === "pro" ? "pro" : "simple");
document.documentElement.dataset.detail = detail();
const setDetail = (v) => { localStorage.setItem(DETAIL_KEY, v); document.documentElement.dataset.detail = v; };

/* ------------------------------------------------------------------ visual pieces */
const pctOf = (v, a, b) => Math.max(0, Math.min(100, ((v - a) / (b - a || 1)) * 100));
const rsS = (v) => (isNum(v) ? (v > 0 ? "+" : v < 0 ? "−" : "") + "₹" + Math.abs(v).toLocaleString("en-IN", { maximumFractionDigits: 0 }) : "–");
const vTag = (text, k = "") => h("span", { class: "v-tag " + k, text });
function vHr(text) {
  const sp = h("span", { class: "v-hr" });
  sp.innerHTML = '<svg viewBox="0 0 12 12" aria-hidden="true"><circle cx="6" cy="6" r="4.5" fill="none" stroke="var(--line-strong)" stroke-width="2"/><path d="M6 1.5a4.5 4.5 0 1 1-4.3 5.8" fill="none" stroke="var(--accent)" stroke-width="2" stroke-linecap="round"/></svg>';
  sp.append(text);
  return sp;
}
/** range: shaded zone lo..hi with a line at now; labels under it */
function vRange(lo, hi, now, { mini = false, caption = null, fmt = (v) => num(v, v >= 1000 ? 0 : 2) } = {}) {
  if (![lo, hi].every(isNum) || hi <= lo) return null;
  const pad = (hi - lo) * 0.45, a = Math.min(lo - pad, isNum(now) ? now - pad * 0.2 : lo), b = Math.max(hi + pad, isNum(now) ? now + pad * 0.2 : hi);
  const bar = h("div", { class: mini ? "v-mini" : "v-rng", role: "img", "aria-label": `Likely between ${fmt(lo)} and ${fmt(hi)}${isNum(now) ? ", now " + fmt(now) : ""}` },
    h("div", { class: "ax" }), h("div", { class: "bd", style: { left: pctOf(lo, a, b) + "%", right: 100 - pctOf(hi, a, b) + "%" } }),
    isNum(now) ? h("div", { class: "nw", style: { left: pctOf(now, a, b) + "%" } }) : null);
  if (mini) return bar;
  return h("div", null, bar, h("div", { class: "v-rlab" }, h("span", { text: fmt(lo) }), caption ? h("span", { class: "c", text: caption }) : null, h("span", { text: fmt(hi) })));
}
function vSeg5(level, { normal = null, warn = false } = {}) {
  return h("div", { class: "v-seg5" + (warn ? " w" : ""), role: "img", "aria-label": `Level ${level} of 5` },
    ...[1, 2, 3, 4, 5].map((k) => h("i", { class: (k <= level ? "on" : "") + (k === normal ? " ref" : "") })));
}
function vOdds(t, s, n) {
  if (![t, s].every(isNum)) return null;
  const nn = isNum(n) ? n : Math.max(0, 1 - t - s);
  return h("div", null, h("div", { class: "v-odds", role: "img", "aria-label": `Target first ${pct(t, 0)}, stop first ${pct(s, 0)}, neither ${pct(nn, 0)}` },
    h("span", { class: "t", style: { width: t * 100 + "%" } }), h("span", { class: "s", style: { width: s * 100 + "%" } }), h("span", { class: "n", style: { width: nn * 100 + "%" } })),
  h("div", { class: "v-leg" }, h("span", null, h("i", { style: { background: "var(--up)" } }), "Target ", h("b", { text: pct(t, 0) })),
    h("span", null, h("i", { style: { background: "var(--down)" } }), "Stop ", h("b", { text: pct(s, 0) })),
    h("span", null, h("i", { style: { background: "var(--surface-3)" } }), "Neither ", h("b", { text: pct(nn, 0) }))));
}
/** exit plan line: stop · entry · target with the current price as a dot. long=false flips the colours' meaning */
function vExit({ stop, entry, target, now, long = true, fmt = (v) => num(v) }) {
  const pts = [stop, entry, target, now].filter(isNum);
  if (pts.length < 2 || !isNum(entry)) return null;
  const lo = Math.min(...pts), hi = Math.max(...pts), pad = (hi - lo) * 0.08 || entry * 0.005;
  const a = lo - pad, b = hi + pad, P = (v) => pctOf(v, a, b);
  const seg = (x, y, cls2) => (isNum(x) && isNum(y) ? h("div", { class: cls2, style: { left: Math.min(P(x), P(y)) + "%", width: Math.abs(P(y) - P(x)) + "%" } }) : null);
  return h("div", null,
    h("div", { class: "v-xp", role: "img", "aria-label": `Stop ${fmt(stop)}, entry ${fmt(entry)}, target ${fmt(target)}${isNum(now) ? ", now " + fmt(now) : ""}` },
      h("div", { class: "ax" }), seg(stop, entry, "ls"), seg(entry, target, "gn"),
      isNum(stop) ? h("div", { class: "tk", style: { left: P(stop) + "%", background: "var(--down)" } }) : null,
      isNum(target) ? h("div", { class: "tk", style: { left: P(target) + "%", background: "var(--up)" } }) : null,
      h("div", { class: "en", style: { left: P(entry) + "%" } }),
      isNum(now) ? h("div", { class: "nw", style: { left: P(now) + "%" } }) : null),
    h("div", { class: "v-xlab" },
      h("span", { class: "down", text: isNum(stop) ? "Stop " + fmt(stop) : "No stop" }),
      h("span", { text: (isNum(now) ? "Now " + fmt(now) : "Entry " + fmt(entry)) }),
      h("span", { class: "up", text: isNum(target) ? "Target " + fmt(target) : long ? "No target" : "" })));
}
const vBar = (frac, k = "") => h("div", { class: "v-bar" }, h("i", { class: k, style: { width: Math.max(0, Math.min(1, frac || 0)) * 100 + "%" } }));
const vStrip = (vals) => h("div", { class: "v-strip", role: "img", "aria-label": "Daily results" }, ...vals.map((v) => h("i", { class: !isNum(v) ? "" : v > 0 ? "g" : v < 0 ? "r" : "" })));
function vSpark(vals, w = 90, hgt = 28) {
  const v = vals.filter(isNum);
  if (v.length < 2) return h("span");
  const lo = Math.min(...v), hi = Math.max(...v);
  const d = v.map((x, i) => (i ? "L" : "M") + ((i / (v.length - 1)) * w).toFixed(1) + "," + (hgt - 3 - ((x - lo) / (hi - lo || 1)) * (hgt - 6)).toFixed(1)).join("");
  return s("svg", { class: "spark", viewBox: `0 0 ${w} ${hgt}`, width: w, height: hgt, "aria-hidden": "true" },
    s("path", { d, fill: "none", stroke: v[v.length - 1] >= v[0] ? "var(--up)" : "var(--down)", "stroke-width": 1.6, "stroke-linejoin": "round" }));
}
const swingLevel = (atr) => (!isNum(atr) ? 0 : atr < 0.01 ? 1 : atr < 0.016 ? 2 : atr < 0.025 ? 3 : atr < 0.04 ? 4 : 5);
const SWING_WORD = ["–", "Low", "Calm", "Medium", "High", "Very high"];

/* ------------------------------------------------------------------ 4 tabs + one row of section pills */
const TAB_OF = (seg) => ({ "": "home", stock: "home", watchlist: "home", search: "home", fno: "fno", index: "fno", options: "fno", radar: "fno", "radar-scores": "fno",
  portfolio: "portfolio", papertrade: "portfolio", orders: "portfolio", alerts: "portfolio", octo: "octo" }[seg] || "more");
const SUBS = {
  home: [["", "#/", "Explore"], ["watchlist", "#/watchlist", "Watchlist"]],
  fno: [["fno", "#/fno", "Chain"], ["radar", "#/radar", "Radar"], ["options", "#/options", "Option AI"]],
  portfolio: [["portfolio", "#/portfolio", "Overview"], ["papertrade", "#/papertrade", "AI trades"], ["orders", "#/orders", "Orders"], ["alerts", "#/alerts", "Alerts"]],
  lab: [["setups", "#/setups", "Setups"], ["knowledge", "#/knowledge", "Tricks"], ["ai", "#/ai", "AI model"], ["intraday", "#/intraday", "Intraday"]],
};
const SUB_CUR = { "radar-scores": "radar", index: "fno" };
function pillsFor(seg) {
  const tab = TAB_OF(seg);
  const set = ["setups", "knowledge", "ai", "intraday"].includes(seg) ? SUBS.lab : SUBS[tab];
  if (!set || ["stock", "search", "index"].includes(seg)) return null;
  const cur = SUB_CUR[seg] ?? seg;
  return h("nav", { class: "secnav", "aria-label": "Section pages" }, set.map(([k, href, t]) => h("a", { href, "aria-current": k === cur ? "page" : null, text: t })));
}
function tabify(page) {
  const seg = location.hash.replace(/^#\/?/, "").split(/[/?]/)[0];
  const tab = TAB_OF(seg);
  document.querySelectorAll("[data-tab]").forEach((a) => (a.dataset.tab === tab ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  if (!page || page.dataset.tabbed) return;
  page.dataset.tabbed = "1";
  page.querySelectorAll(":scope > .secnav").forEach((n) => n.remove());
  const pills = pillsFor(seg);
  if (pills) { const top = page.querySelector(":scope > .app-top"); top ? top.after(pills) : page.prepend(pills); }
  if (seg === "settings") addDetailRow(page);
  if (seg === "fno" || seg === "index") addChainToggle(page);
}
new MutationObserver(() => tabify($("#main").firstElementChild)).observe($("#main"), { childList: true });
window.addEventListener("hashchange", () => tabify(null));

function addDetailRow(page) {
  const sc = page.querySelector(".set-card");
  if (!sc) return;
  const seg = tabs([["simple", "Simple"], ["pro", "Pro"]], detail(), (v) => { setDetail(v); seg.querySelectorAll("button").forEach((b, i) => b.setAttribute("aria-selected", String(["simple", "pro"][i] === v))); toast(v === "pro" ? "Pro: every section open" : "Simple: the essentials, the rest folded"); }, "Detail level");
  sc.prepend(h("div", { class: "set-row" }, h("div", null, h("div", { class: "strong", text: "Detail level" }), h("div", { class: "tiny muted", text: "Simple folds the extra numbers; Pro opens everything" })), seg));
}
function addChainToggle(page) {
  const head = [...page.querySelectorAll(".sec-head h2")].find((x) => /Option chain/.test(x.textContent));
  if (!head || head.parentNode.querySelector(".chain-more")) return;
  const b = h("button", { type: "button", class: "more-link chain-more", text: document.documentElement.dataset.chainmore ? "Fewer numbers" : "PCR, max pain, lot", onclick: () => {
    const r = document.documentElement;
    if (r.dataset.chainmore) delete r.dataset.chainmore; else r.dataset.chainmore = "1";
    b.textContent = r.dataset.chainmore ? "Fewer numbers" : "PCR, max pain, lot";
  } });
  head.after(b);
}

/* ------------------------------------------------------------------ Portfolio P&L: one set of rules, computed on the server
   Every position shows TOTAL P&L (since it was opened). A position carried from an earlier day also shows TODAY
   (the move since yesterday's close). Summary: Today = trades closed today + today's move on open positions;
   Overall = everything since the start. Yours: /api/papertrade (risk.day_pnl, total_pnl). The AI's: /api/portfolio/ai. */
const BOT = { exam_rule: "Exam rule", top8: "Top 8", option: "Best option", overnight: "Overnight 5", strangle: "Weekly strangle", intraday_sell: "Intraday strangle" };
const TESTED = ["overnight", "intraday_sell", "strangle"], EARLIER = ["exam_rule", "top8", "option"];
const todayIso = () => new Date(Date.now() + 330 * 60000).toISOString().slice(0, 10); // IST date
// Under the live P&L: its two parts. Booked = trades closed today (same as today's calendar tile);
// Open = what is still open, counted from the entry price (as Groww shows positions)
const splitTxt = (booked, open) => `Booked today ${rsS(booked || 0)} · Open ${rsS(open || 0)}`;
const subTxt = (n, open, total, word) => `${n} open${n ? " " + rsS(open || 0) : ""} · ${rsS(total)} ${word}`;
const dShort = (iso) => (iso ? new Date(iso.slice(0, 10) + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" }) : "");
const dayLabel = (iso) => {
  const t = todayIso(), y = new Date(Date.parse(t + "T00:00:00Z") - 86400000).toISOString().slice(0, 10);
  const full = new Date(iso + "T00:00:00").toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short", year: iso.slice(0, 4) === t.slice(0, 4) ? undefined : "numeric" });
  return iso === t ? "Today · " + full : iso === y ? "Yesterday · " + full : full;
};

/* ------------------------------------------------------------------ Portfolio: your trades + the AI's, one place */
async function portfolioPage(main) {
  main.append(appTop("Portfolio", "Paper money · yours and the AI's · no real orders"));
  let who = localStorage.getItem("mm-pf-who") || "all";
  const whoBar = h("div");
  const body = h("div", { class: "stack" }, loading());
  main.append(whoBar, body);
  const drawWho = () => whoBar.replaceChildren(tabs([["all", "All"], ["me", "Mine"], ["ai", "AI"]], who, (v) => { who = v; localStorage.setItem("mm-pf-who", v); drawWho(); paint(); patchAll(); }, "Whose trades"));
  drawWho();
  whoBar.firstChild.classList.add("seg-full");
  let d = null, r = null, pa = null, showAll = false, stratOpen = false;
  // ---- Daily P&L calendar: one tile per trading day (green = profit, red = loss); tap a day to see its trades.
  // Only this box redraws on a tap, so the page never jumps.
  const histBox = h("div", { class: "stack" });
  let calMonth = null, selDay = null, lastHist = [];
  const kfmt = (v) => { const a = Math.abs(v), s = v > 0 ? "+" : v < 0 ? "−" : ""; return s + (a >= 1e5 ? (a / 1e5).toFixed(a >= 1e6 ? 0 : 1) + "L" : a >= 1e3 ? (a / 1e3).toFixed(a >= 1e4 ? 0 : 1) + "k" : Math.round(a)); };
  const ym = (iso) => iso.slice(0, 7);
  const shiftMonth = (m, k) => { const [y, mo] = m.split("-").map(Number); const t = new Date(Date.UTC(y, mo - 1 + k, 1)); return t.toISOString().slice(0, 7); };
  const drawHist = (hist) => {
    lastHist = hist;
    if (!hist.length) { histBox.replaceChildren(h("div", { class: "glass card" }, h("p", { class: "small muted", style: { margin: 0 }, text: "No closed trades yet. Each trading day will show here in green or red." }))); return; }
    const byDay = {};
    for (const x of hist) (byDay[x.day] = byDay[x.day] || []).push(x);
    const days = Object.keys(byDay).sort();
    const tot = (dd) => byDay[dd].reduce((a, x) => a + (x.rs || 0), 0);
    if (!selDay || !byDay[selDay]) selDay = days[days.length - 1];
    if (!calMonth) calMonth = ym(selDay);
    const [y, mo] = calMonth.split("-").map(Number);
    const first = new Date(Date.UTC(y, mo - 1, 1)), nDays = new Date(Date.UTC(y, mo, 0)).getUTCDate();
    const inMonth = days.filter((dd) => ym(dd) === calMonth);
    const peak = Math.max(1, ...inMonth.map((dd) => Math.abs(tot(dd))));
    const cells = [];
    const lead = [0, 6].includes(first.getUTCDay()) ? 0 : first.getUTCDay() - 1;  // Monday first; a weekend start needs no gap
    for (let i = 0; i < lead; i++) cells.push(h("span", { class: "cal-d blank" }));
    for (let n = 1; n <= nDays; n++) {
      const dt = new Date(Date.UTC(y, mo - 1, n)), wd = dt.getUTCDay();
      if (wd === 0 || wd === 6) continue;  // market closed at weekends
      const iso = dt.toISOString().slice(0, 10), rows = byDay[iso];
      if (!rows) { cells.push(h("span", { class: "cal-d none" + (iso === todayIso() ? " today" : "") }, h("b", { text: n }))); continue; }
      const v = tot(iso);
      cells.push(h("button", { type: "button", class: `cal-d ${v >= 0 ? "pos" : "neg"}${iso === selDay ? " sel" : ""}${iso === todayIso() ? " today" : ""}`,
        style: { "--a": (0.16 + 0.5 * Math.abs(v) / peak).toFixed(2) }, "aria-label": `${dayLabel(iso)}: ${rsS(v)}, ${rows.length} trades`, "aria-pressed": iso === selDay ? "true" : "false",
        onclick: () => { selDay = iso; drawHist(lastHist); histBox.querySelector(".day-pane")?.scrollIntoView({ behavior: "smooth", block: "nearest" }); } },
        h("b", { text: n }), h("span", { class: "num", text: kfmt(v) })));
    }
    const mTot = inMonth.reduce((a, dd) => a + tot(dd), 0), green = inMonth.filter((dd) => tot(dd) >= 0).length;
    const hasPrev = days[0] < calMonth + "-01", hasNext = days[days.length - 1] > calMonth + "-31";
    const nav = (k, ok, label) => h("button", { type: "button", class: "cal-nav", "aria-label": label, disabled: !ok, text: k < 0 ? "‹" : "›",
      onclick: () => { calMonth = shiftMonth(calMonth, k); const ds = days.filter((dd) => ym(dd) === calMonth); if (ds.length) selDay = ds[ds.length - 1]; drawHist(lastHist); } });
    const cal = h("div", { class: "glass card cal" },
      h("div", { class: "row between cal-head" },
        nav(-1, hasPrev, "Previous month"),
        h("div", { style: { textAlign: "center" } }, h("div", { class: "strong", text: first.toLocaleDateString("en-IN", { month: "long", year: "numeric", timeZone: "UTC" }) }),
          h("div", { class: "tiny muted num" }, h("span", { class: cls(mTot), text: rsS(mTot) }), ` · ${green} green · ${inMonth.length - green} red`)),
        nav(1, hasNext, "Next month")),
      h("div", { class: "cal-grid cal-wd" }, ...["Mon", "Tue", "Wed", "Thu", "Fri"].map((w) => h("span", { text: w }))),
      h("div", { class: "cal-grid" }, ...cells));
    // the chosen day: total, then each trade
    const rows = byDay[selDay] || [], v = tot(selDay), won = rows.filter((x) => x.rs > 0).length;
    const pane = h("div", { class: "glass card day-pane " + (v >= 0 ? "pos" : "neg") },
      h("div", { class: "row between day-ph" },
        h("div", null, h("div", { class: "strong", text: dayLabel(selDay) }), h("div", { class: "tiny muted", text: `${rows.length} trade${rows.length > 1 ? "s" : ""} · ${won} won · ${rows.length - won} lost` })),
        h("div", { class: "mid num " + cls(v), text: rsS(v) })),
      ...rows.map((x) => h("div", { class: "trade-row" },
        h("span", { class: "tr-bar " + (x.rs >= 0 ? "pos" : "neg") }),
        h("div", { style: { minWidth: 0 } },
          h("div", { class: "small strong clamp", text: x.name }),
          h("div", { class: "row", style: { gap: "6px", marginTop: "3px" } }, h("span", { class: "who" + (x.ai ? " ai" : ""), text: x.who }),
            h("span", { class: "tiny num", text: `${x.side} ${num(x.qty, 0)}${isNum(x.entry) && isNum(x.exit) ? " · " + num(x.entry) + " → " + num(x.exit) : ""}` })),
          h("div", { class: "tiny muted num", style: { marginTop: "3px" }, text: `Opened ${x.opened} · Closed ${x.time}${x.why ? " · " + x.why : ""}` })),
        h("span", { class: "num strong " + cls(x.rs), text: rsS(x.rs) }))));
    histBox.replaceChildren(cal, pane);
  };
  const getMine = () => api("/api/papertrade", { noCache: true }).catch((e) => (d && !d.error ? d : { error: e.message }));
  const getAi = () => api("/api/portfolio/ai", { noCache: true }).catch(() => pa);
  const load = async () => {
    [d, r, pa] = await Promise.all([getMine(), api("/api/paper-live", { noCache: true }).catch(() => r || { trades: [], by_rule: {} }), getAi()]);
  };
  const instOf = (p) => ({ kind: p.kind, symbol: p.symbol, neo: p.neo, label: p.label, lot: p.lot, expiry: p.expiry, underlying: p.underlying, strike: p.strike, price: p.ltp, product: p.product });
  // the numbers: one place, used by the first paint and by every live patch. Same rules as Groww / Zerodha:
  // Booked today = full result of every trade closed today (equals today's tile in the calendar);
  // Open positions = total P&L of what is still open, counted from the entry price.
  const nums = () => {
    const ok = d && !d.error, rk = (ok && d.risk) || {}, day = rk.day || (pa && pa.day) || todayIso();
    const me = { booked: ok ? (d.trips || []).filter((t) => t.closed.slice(0, 10) === day).reduce((a, t) => a + (t.pnl || 0), 0) : null,
      open: ok ? d.positions.filter((p) => !p.stale).reduce((a, p) => a + (p.pnl || 0), 0) : null, total: ok ? d.total_pnl : null };
    const ai = pa ? { booked: pa.today.booked_full ?? pa.today.booked, open: pa.since_start.open, total: pa.since_start.total }
      : { booked: null, open: null, total: Object.values((r && r.by_rule) || {}).reduce((a, s) => a + (s.rs_total || 0), 0) };
    me.today = (me.booked || 0) + (me.open || 0); ai.today = (ai.booked || 0) + (ai.open || 0);
    const useMe = who !== "ai", useAi = who !== "me";
    const add = (k) => (useMe ? me[k] || 0 : 0) + (useAi ? ai[k] || 0 : 0);
    return { me, ai, today: add("today"), booked: add("booked"), open: add("open") };
  };
  const paint = () => {
    if (!d) return;
    if (d.error) { body.replaceChildren(card(h("p", { class: "muted", text: d.error }))); return; }
    const me = who !== "ai", ai = who !== "me";
    const trades = r.trades || [], open = trades.filter((t) => t.status === "open");
    const P = (pa && pa.positions) || {};
    const N = nums();
    const rk = d.risk || {}, lim = rk.limits || {};
    const out = [];

    // 1. summary: Booked today (closed trades), Open positions (since entry), Overall, risk meters
    out.push(h("div", { class: "glass card" },
      h("div", { class: "row between" }, h("div", null, h("div", { class: "v-lbl", text: who === "all" ? "Live P&L · you + AI" : who === "me" ? "Live P&L · you" : "Live P&L · AI" }),
        h("div", { class: "mid num " + cls(N.today), dataset: { live: "today" }, text: rsS(N.today) }),
        h("div", { class: "tiny muted num", dataset: { live: "split" }, text: splitTxt(N.booked, N.open) })),
        me ? h("div", { style: { textAlign: "right" } }, h("div", { class: "v-lbl", text: "Your account" }), h("div", { class: "strong num", dataset: { live: "equity" }, text: inr(d.equity, 0) }),
          h("div", { class: "tiny num " + cls(d.total_pnl), dataset: { live: "total" }, text: rsS(d.total_pnl) + " overall" }))
          : h("div", { style: { textAlign: "right" } }, h("div", { class: "v-lbl", text: "AI since start" }), h("div", { class: "strong num " + cls(N.ai.total), dataset: { live: "aitotal" }, text: rsS(N.ai.total) }))),
      who === "all" ? h("div", { class: "pf-sum" },
        h("div", null, h("div", { class: "row between" }, h("span", { class: "who", text: "You" }), h("span", { class: "small num strong " + cls(N.me.today), dataset: { live: "myday" }, text: rsS(N.me.today) })),
          h("div", { class: "tiny muted", style: { marginTop: "4px" }, dataset: { live: "mysub" }, text: subTxt(d.positions.length, N.me.open, d.total_pnl, "overall") })),
        h("div", null, h("div", { class: "row between" }, h("span", { class: "who ai", text: "AI" }), h("span", { class: "small num strong " + cls(N.ai.today), dataset: { live: "aiday" }, text: rsS(N.ai.today) })),
          h("div", { class: "tiny muted", style: { marginTop: "4px" }, dataset: { live: "aisub" }, text: subTxt(open.length, N.ai.open, N.ai.total, "since start") }))) : null,
      pa && pa.stuck && ai ? h("div", { style: { marginTop: "10px" } }, vTag(`${pa.stuck} waiting to settle`, "w"), h("span", { class: "tiny muted", style: { marginLeft: "6px" }, text: "not in the totals yet" })) : null,
      me ? h("div", { class: "v-kpi" },
        h("div", null, h("div", { class: "row between" }, h("span", { class: "muted", text: "Daily loss limit" }), h("span", { class: "num", text: lim.daily_loss ? `${num(Math.max(0, -(rk.day_pnl || 0)), 0)} / ${num(lim.daily_loss, 0)}` : "not set" })),
          vBar(lim.daily_loss ? Math.max(0, -(rk.day_pnl || 0)) / lim.daily_loss : 0, (rk.day_pnl || 0) < 0 ? "d" : "u")),
        h("div", null, h("div", { class: "row between" }, h("span", { class: "muted", text: "Trades today" }), h("span", { class: "num", text: `${rk.trades_today || 0}${lim.max_trades ? " / " + lim.max_trades : ""}` })),
          vBar(lim.max_trades ? (rk.trades_today || 0) / lim.max_trades : 0)),
        h("div", null, h("div", { class: "row between" }, h("span", { class: "muted", text: "Money in use" }), h("span", { class: "num", text: pct(d.equity ? d.margin_used / d.equity : 0, 0) })),
          vBar(d.equity ? d.margin_used / d.equity : 0, "i")),
        h("a", { class: "more-link", href: "#/orders", text: "Set limits, order book, reset ›" })) : null));

    // 2. open positions: big number = total P&L; "Today" line when it was carried from an earlier day
    // only carried positions get the line; it stays hidden until its previous close is known
    const todayLine = (attr, key, v, carried) => carried ? h("div", { class: "tiny num " + cls(v), dataset: { [attr]: key }, hidden: !isNum(v), text: isNum(v) ? "Today " + rsS(v) : "" }) : null;
    // carried positions: say that the big number is the total since the day it was opened
    const totalCap = (since, carried) => carried ? h("div", { class: "tiny muted", text: "Total since " + dShort(since) }) : null;
    const posCards = [];
    if (me) for (const p of d.positions) {
      const legs = d.pending.filter((x) => (x.tag === "sl" || x.tag === "target") && x.symbol === p.symbol && (x.neo || null) === (p.neo || null));
      const sl = legs.find((x) => x.tag === "sl"), tg = legs.find((x) => x.tag === "target");
      const long = p.qty > 0, carried = p.opened.slice(0, 10) < (rk.day || todayIso());
      posCards.push(h("div", { class: "glass card pf-card" },
        h("div", { class: "pf-head" }, p.kind === "equity" ? avatar(p.symbol) : h("span", { class: "avatar idx", text: p.kind === "option" ? "OP" : "FU" }),
          h("a", { class: "grow", href: p.kind === "equity" ? "#/stock/" + p.symbol : "#/fno/" + (p.underlying || "NIFTY"),
            onclick: p.kind !== "equity" && p.neo ? (e) => { e.preventDefault(); openChart({ kind: "contract", key: p.neo, title: p.label || p.symbol,
              sub: `${p.kind === "option" ? "Option" : "Futures"} · lot ${num(p.lot || 1, 0)}${p.expiry ? " · expiry " + fmtDate(p.expiry) : ""}`, ranges: ["1D", "1W", "1M"], trade: instOf(p) }); } : null },
            h("div", { class: "row", style: { gap: "6px" } }, h("span", { class: "who", text: "You" }), h("span", { class: "strong small clamp", text: p.kind === "equity" ? shortName(p.symbol) : p.label })),
            h("div", { class: "tiny muted num", text: `${long ? "Long" : "Short"} ${num(Math.abs(p.qty), 0)} @ ${num(p.avg)} · ${p.product === "MIS" ? "intraday, exit by 15:20" : p.kind === "equity" ? "delivery" : "carry"} · opened ${dShort(p.opened)} ${p.opened.slice(11, 16)}` })),
          h("div", { class: "r" }, h("div", { class: "num strong " + (p.stale ? "" : cls(p.pnl)), dataset: { pk: p.key }, text: p.stale ? "–" : rsS(p.pnl) }),
            totalCap(p.opened, carried),
            h("div", { class: "tiny muted num", dataset: { pl: p.key }, text: p.stale ? "waiting for live price" : num(p.ltp) }))),
        vExit({ stop: sl?.trigger, entry: p.avg, target: tg?.price, now: p.ltp, long }) || null,
        h("div", { class: "pf-acts" }, tradeBtns(instOf(p), true),
          h("button", { type: "button", class: "btn ghost sm", text: "Exit", onclick: () => orderTicket({ ...instOf(p) }, long ? "SELL" : "BUY", Math.abs(p.qty)) }))));
    }
    if (ai) for (const t of open) {
      const lq = P[t.id] || {}, e = t.kind === "isell" ? t.entry : t.price_at_signal, long = t.side !== "short";
      const name = t.kind === "option" || t.kind === "strangle" || t.kind === "isell" ? t.option : shortName(t.symbol);
      const plan = t.kind === "future" && isNum(e) && t.stop_pct ? { stop: long ? e * (1 - t.stop_pct) : e * (1 + t.stop_pct), target: long ? e * (1 + t.target_pct) : e * (1 - t.target_pct) }
        : t.kind === "isell" && isNum(t.stop_px) ? { stop: t.stop_px, target: null } : null;
      const when = lq.stuck ? `bought ${fmtDate(t.date)} · waiting to settle` : t.kind === "overnight" ? "sells 9:20 next morning" : t.kind === "strangle" ? "held to expiry " + fmtDate(t.expiry) : t.kind === "isell" ? "buy back by 15:15" : "exit by 15:15";
      posCards.push(h("div", { class: "glass card pf-card" },
        h("div", { class: "pf-head" }, ["option", "strangle", "isell"].includes(t.kind) ? h("span", { class: "avatar idx", text: "OP" }) : avatar(t.symbol),
          h("a", { class: "grow", href: ["option", "strangle", "isell"].includes(t.kind) ? "#/fno/" + t.symbol : "#/stock/" + t.symbol,
            onclick: t.kind === "option" && t.neo ? (ev) => { ev.preventDefault(); openChart({ kind: "contract", key: t.neo, title: t.option, sub: "AI · " + (BOT[t.rule] || "bot"), ranges: ["1D", "1W", "1M"] }); }
              : ["strangle", "isell"].includes(t.kind) ? (ev) => { ev.preventDefault(); openChart({ kind: "index", key: t.symbol, title: t.symbol === "NIFTY" ? "NIFTY 50" : t.symbol, sub: "AI · " + t.option }); } : null },
            h("div", { class: "row", style: { gap: "6px" } }, h("span", { class: "who ai", text: BOT[t.rule] || "AI" }), h("span", { class: "strong small clamp", text: name })),
            h("div", { class: "tiny muted num", text: `${t.kind === "option" ? "Bought option" : ["strangle", "isell"].includes(t.kind) ? "Sold call + put" : long ? "Bought futures" : "Sold futures"} at ${t.time} ${dShort(t.date)} · qty ${num(t.lot, 0)} · ${when}` })),
          h("div", { class: "r" }, h("div", { class: "num strong " + cls(lq.total), dataset: { ak: t.id }, text: isNum(lq.total) ? rsS(lq.total) : "–" }),
            totalCap(t.date, !!lq.carried),
            h("div", { class: "tiny muted num", dataset: { al: t.id }, text: isNum(lq.ltp) ? num(lq.ltp) : "…" }))),
        plan ? vExit({ stop: plan.stop, entry: e, target: plan.target, now: lq.ltp, long }) : null,
        t.hit ? h("div", { style: { marginTop: "8px" } }, vTag(t.hit.reason === "target" ? `Target hit ${t.hit.time}` : `Stop hit ${t.hit.time}`, t.hit.reason === "target" ? "u" : "d")) : null,
        lq.stuck ? h("div", { style: { marginTop: "8px" } }, vTag("Waiting to settle", "w"), h("span", { class: "tiny muted", style: { marginLeft: "6px" }, text: "not in the totals yet" })) : null));
    }
    out.push(h2Row(`Open positions (${posCards.length})`, ai ? moreLink("#/papertrade", "AI details") : null));
    out.push(posCards.length ? h("div", null, ...posCards) : h("div", { class: "glass card" }, h("p", { class: "small muted", style: { margin: 0 }, text: who === "ai" ? "The AI has no open paper trades right now." : "No open positions. Tap Buy or Sell on any stock or option." })));

    // 3. your waiting orders
    const pend = me ? d.pending.filter((o) => o.tag === "entry") : [];
    if (pend.length) out.push(h2Row(`Waiting orders (${pend.length})`), listCard(...pend.map((o) => h("div", { class: "hist-row" },
      h("div", null, h("div", { class: "small strong", text: `${o.side === "BUY" ? "Buy" : "Sell"} ${num(o.qty, 0)} ${o.kind === "equity" ? shortName(o.symbol) : o.label}` }),
        h("div", { class: "tiny muted num", text: `${o.order_type === "LIMIT" ? "Limit " + num(o.price) : "Trigger " + num(o.trigger) + (o.price ? " → " + num(o.price) : "")} · ${o.validity === "GTC" ? "till cancelled" : "today"}` })),
      h("div", { class: "row", style: { gap: "6px" } },
        h("button", { type: "button", class: "btn ghost sm", text: "Modify", onclick: () => orderTicket(instOf(o), o.side, o.qty, o) }),
        h("button", { type: "button", class: "btn ghost sm", text: "Cancel", onclick: async () => { try { await api("/api/papertrade/cancel", { method: "POST", body: JSON.stringify({ id: o.id }) }); toast("Order cancelled"); refresh(true); } catch (e2) { toast(e2.message, true); } } }))))));

    // 4. AI strategies: built here, shown at the bottom behind a button (tested first, earlier ones folded)
    const strat = [];
    if (ai) {
      const closed = trades.filter((t) => t.status === "closed");
      const dayOf = (t) => t.exit_day || t.date;
      const days = [...new Set(closed.map(dayOf))].sort().slice(-15);
      const stratRow = (k) => {
        const st = (r.by_rule || {})[k] || {};
        const byDay = days.map((dd) => { const xs = closed.filter((t) => t.rule === k && dayOf(t) === dd); return xs.length ? xs.reduce((a, t) => a + t.rs, 0) : null; });
        const openN = open.filter((t) => t.rule === k).length;
        return h("div", { class: "v-lc" },
          h("div", null, h("div", { class: "small strong", text: BOT[k] }), st.trades ? vStrip(byDay) : h("div", { class: "tiny muted", text: openN ? `${openN} open, first result soon` : "No trades yet" }),
            st.trades ? h("div", { class: "tiny muted", style: { marginTop: "4px" }, text: `${st.trades} trades · ${pct(st.win_rate, 0)} won · ${pct(st.pct_days_positive, 0)} days green` } ) : null),
          st.equity && st.equity.length > 1 ? vSpark(st.equity.map((x) => x.rs)) : h("span"),
          h("span", { class: "num small strong " + cls(st.rs_total), text: st.trades ? rsS(st.rs_total) : "–" }));
      };
      strat.push(h2Row("AI strategies · tested", moreLink("#/papertrade", "Details")), listCard(...TESTED.map(stratRow)));
      const fold = h("details", { class: "glass fold-card" }, h("summary", null, h("span", { text: "Earlier strategies (still running): Exam rule, Top 8, Best option" }), h("span", { class: "muted", text: "›" })),
        h("div", { class: "list-plain" }, ...EARLIER.map(stratRow)));
      if (detail() === "pro") fold.open = true;
      strat.push(fold);
    }

    // 5. history: every closed trade, yours and the AI's, newest first (AI trades dated by the day they closed)
    const hist = [];
    const hm = (ts) => (ts || "").slice(11, 16);
    if (me) for (const p of d.trips || []) {
      const od = p.opened.slice(0, 10), xd = p.closed.slice(0, 10);
      hist.push({ day: xd, time: hm(p.closed), who: "You", name: p.kind === "equity" ? shortName(p.symbol) : p.label, rs: p.pnl,
        side: p.side === "long" ? "Buy" : "Sell", qty: p.qty, entry: p.entry, exit: p.exit,
        why: p.product === "MIS" ? "Intraday" : p.kind === "equity" ? "Delivery" : "Carry", opened: od !== xd ? `${dShort(od)} ${hm(p.opened)}` : hm(p.opened) });
    }
    if (ai) for (const t of trades.filter((x) => x.status === "closed")) {
      const xd = t.exit_day || t.date;
      const time = t.kind === "overnight" ? "09:20" : t.kind === "strangle" ? "15:30" : (t.hit && t.hit.time) || ((t.exit_reason || "").match(/\d{1,2}:\d{2}/) || [])[0] || "15:15";
      const e = t.kind === "isell" ? t.entry : t.entry ?? t.price_at_signal;
      const why = (t.exit_reason || "").replace(/^\d{1,2}:\d{2}\s*/, "").replace(/\s*\d{1,2}:\d{2}$/, "");
      hist.push({ day: xd, time: time.padStart(5, "0"), who: BOT[t.rule] || "AI", ai: true, rs: t.rs,
        name: ["option", "strangle", "isell"].includes(t.kind) ? t.option : shortName(t.symbol),
        side: t.side === "short" ? "Sell" : "Buy", qty: t.lot, entry: e, exit: t.exit, why: why ? why[0].toUpperCase() + why.slice(1) : "",
        opened: xd !== t.date ? `${dShort(t.date)} ${t.time || ""}` : t.time || "" });
    }
    hist.sort((a, b) => (a.day + a.time < b.day + b.time ? 1 : -1));
    out.push(h2Row("Daily P&L"), histBox);
    drawHist(hist);
    // 6. button that shows / hides the AI strategies (remembered while the page is open)
    if (strat.length) {
      const box = h("div", { class: "stack", hidden: !stratOpen }, ...strat);
      const btn = h("button", { type: "button", class: "glass card strat-btn", "aria-expanded": String(stratOpen),
        onclick: () => { stratOpen = !stratOpen; box.hidden = !stratOpen; btn.setAttribute("aria-expanded", String(stratOpen)); lbl.textContent = stratOpen ? "Hide AI strategies" : "AI strategies · tested"; if (stratOpen) box.scrollIntoView({ behavior: "smooth", block: "nearest" }); } });
      const lbl = h("span", { class: "strong small", text: stratOpen ? "Hide AI strategies" : "AI strategies · tested" });
      btn.append(h("span", null, lbl, h("span", { class: "tiny muted", style: { display: "block", marginTop: "2px" }, text: "Each bot's record, results by day" })), h("span", { class: "strat-chev", "aria-hidden": "true", text: "›" }));
      out.push(btn, box);
    }
    out.push(h("p", { class: "tiny muted", style: { margin: "4px" }, text: "Live P&L = booked today (trades closed today, same as today's tile in the calendar) + open positions (profit or loss since entry). Your results include charges; the AI's closed trades are after charges, its open positions before. Paper only." }));
    body.replaceChildren(...out);
  };
  // first paint at once; after that the page is only redrawn when the list of trades changes, and every number is
  // patched in place every 3 s (no freeze on phones). Each live number remembers its last value for the flash.
  let n = 0, sig = null;
  const layoutSig = () => JSON.stringify([who, showAll, d && !d.error ? [d.positions.map((p) => p.key), d.pending.length, d.closed.length] : 0,
    r ? [(r.trades || []).map((t) => t.id + t.status), r.last_day] : 0, pa ? [pa.day, pa.stuck, Object.keys(pa.positions).length] : 0]);
  const put = (sel, v, text, signCls = true) => {
    const el = body.querySelector(sel);
    if (!el) return;
    const before = el.dataset.v === undefined ? NaN : Number(el.dataset.v);
    setLive(el, text, isNum(v) && isNum(before) ? Math.sign(v - before) : 0);
    if (isNum(v)) { el.dataset.v = v; if (el.hidden) el.hidden = false; }
    if (signCls) { el.classList.remove("up", "down"); const c = cls(v); if (c) el.classList.add(c); }
  };
  const patchAll = () => {
    if (!d || d.error) return;
    const N = nums();
    put('[data-live="today"]', N.today, rsS(N.today));
    put('[data-live="split"]', null, splitTxt(N.booked, N.open), false);
    put('[data-live="myday"]', N.me.today, rsS(N.me.today));
    put('[data-live="aiday"]', N.ai.today, rsS(N.ai.today));
    put('[data-live="aitotal"]', N.ai.total, rsS(N.ai.total));
    put('[data-live="equity"]', d.equity, inr(d.equity, 0), false);
    put('[data-live="total"]', d.total_pnl, rsS(d.total_pnl) + " overall");
    put('[data-live="mysub"]', null, subTxt(d.positions.length, N.me.open, d.total_pnl, "overall"), false);
    if (r) put('[data-live="aisub"]', null, subTxt((r.trades || []).filter((t) => t.status === "open").length, N.ai.open, N.ai.total, "since start"), false);
    for (const p of d.positions) {
      if (p.stale) continue;
      put(`[data-pk="${CSS.escape(p.key)}"]`, p.pnl, rsS(p.pnl));
      put(`[data-pl="${CSS.escape(p.key)}"]`, p.ltp, num(p.ltp), false);
    }
    for (const [id, x] of Object.entries((pa && pa.positions) || {})) {
      if (x.closed) continue;
      put(`[data-ak="${CSS.escape(id)}"]`, x.total, isNum(x.total) ? rsS(x.total) : "–");
      put(`[data-al="${CSS.escape(id)}"]`, x.ltp, isNum(x.ltp) ? num(x.ltp) : "…", false);
    }
  };
  const refresh = async (force = false) => {
    await load();
    const s2 = layoutSig();
    if (force || s2 !== sig) { sig = s2; paint(); }
    patchAll();
  };
  await refresh(true);
  const fast = async () => {
    if (++n % 5 === 0) { await refresh(); return; }
    const [nd, npa] = await Promise.all([who !== "ai" ? getMine() : d, who !== "me" ? getAi() : pa]);
    d = nd; pa = npa;
    const s2 = layoutSig();
    if (s2 !== sig) { sig = s2; paint(); }
    patchAll();
  };
  if (LIVE.open) every(2000, fast);
}
ROUTES.portfolio = ["markets", portfolioPage];
ROUTES.orders = ["markets", pagePortfolio];

/* ------------------------------------------------------------------ More */
const MENU_ICON = {
  ipo: '<path d="M12 15c-2-1-3-2-4-4 1-5 4-8 9-8 0 5-3 8-8 9"/><path d="M8 11H5l2-3h3M13 16v3l3-2v-3"/>',
  journal: '<rect x="4" y="5" width="16" height="15" rx="2"/><path d="M4 10h16M9 3v4M15 3v4"/>',
  lab: '<path d="M9 3h6M10 3v6L5 19a1.5 1.5 0 0 0 1.3 2h11.4a1.5 1.5 0 0 0 1.3-2L14 9V3"/><path d="M7.5 15h9"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M12 3v2.5M12 18.5V21M3 12h2.5M18.5 12H21M5.6 5.6l1.8 1.8M16.6 16.6l1.8 1.8M5.6 18.4l1.8-1.8M16.6 7.4l1.8-1.8"/>',
  how: '<circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .8-1 1.5V14M12 17h.01"/>',
  backtests: '<path d="M4 19V5M4 19h16M7 15l4-5 3 3 5-6"/>',
  progress: '<path d="M4 12h4l3 7 4-14 3 7h2"/>',
};
function menuRow(href, ic, title, sub) {
  const c = h("span", { class: "ic-c", "aria-hidden": "true" });
  c.innerHTML = `<svg viewBox="0 0 24 24">${MENU_ICON[ic]}</svg>`;
  return h("a", { class: "menu-row", href }, c, h("div", null, h("div", { class: "small strong", text: title }), h("div", { class: "tiny muted", text: sub })), h("span", { class: "muted", text: "›" }));
}
async function morePage(main) {
  main.append(appTop("More", "IPOs, journal, research and settings"));
  main.append(listCard(menuRow("#/ipo", "ipo", "IPOs", "Open and upcoming issues, grey-market premium, allotment"),
    menuRow("#/journal", "journal", "Journal", "Your real trades and how they compare"),
    menuRow("#/setups", "lab", "Lab", "Setups, tricks, AI model, intraday tests"),
    menuRow("#/settings", "settings", "Settings", "Theme, detail level, notifications, lock")));
  const lab = [["Price range (80%)", "Held 79–81% of the time on unseen months", 0.8, "u", "Passed", "u"],
    ["Overnight 5", "+0.13% a night after charges, 12 of 14 months up", 0.86, "u", "Passed", "u"],
    ["NIFTY weekly strangle", "90% of weeks up in the exam; worst week −₹18,300 a lot", 0.9, "u", "Passed", "u"],
    ["Intraday strangle", "Backtest was optimistic; the live paper record decides", 0.5, "i", "On trial", "i"],
    ["Spike warning", "Finds busy moments; buying on it lost money", 0.6, "i", "Info only", "i"],
    ["Up / down prediction", "Right 49–51% of the time, about ₹0 after charges", 0.5, "w", "Failed", "d"]];
  main.append(h2Row("What we tested", moreLink("#/setups", "Full lab")), listCard(...lab.map(([t, sub, f, k, tag, tk]) => h("div", { class: "lab-row" },
    h("div", null, h("div", { class: "small strong", text: t }), vBar(f, k), h("div", { class: "tiny muted", style: { marginTop: "5px" }, text: sub })), vTag(tag, tk)))));
  main.append(h2Row("Learn"), listCard(menuRow("#/how", "how", "How it works", "The AI and its numbers in plain words"),
    menuRow("#/backtests", "backtests", "Backtests", "Portfolio simulations with real costs"),
    menuRow("#/progress", "progress", "Project progress", "Milestones and tasks")));
}
ROUTES.more = ["settings", morePage];

/* ------------------------------------------------------------------ Range scorecard: did the likely ranges hold, live?
   Fills in after the page draws. A band is honest when it holds about as often as it promises (80% ~ 80%). */
function rangeScoreBox() {
  const box = h("div");
  api("/api/ranges/score").then((s) => {
    const m = (s.months || [])[0];
    if (!m || !m.days) return;
    const mon = new Date(m.month + "-01T00:00:00").toLocaleDateString("en-IN", { month: "long", year: "numeric" });
    const cell = (x, promise) => {
      if (!x || !isNum(x.held)) return h("span", { class: "num muted", text: "–" });
      const off = x.held * 100 - promise;
      return h("span", { class: "num strong " + (Math.abs(off) <= 5 ? "up" : "warn-t"), text: pct(x.held, 0) });
    };
    const row = (b) => h("div", { class: "rs-row" }, h("span", { class: "muted", text: `${b}% band` }), cell(m.hour[b], +b), cell(m.close[b], +b));
    const n = (m.close["80"] || {}).n || 0;
    box.replaceChildren(h("div", { class: "glass card rs-card" },
      h("div", { class: "row between" }, h("span", { class: "small strong", text: "Range accuracy · " + mon }),
        h("span", { class: "tiny muted", text: `${m.days} day${m.days > 1 ? "s" : ""} · ${num(n, 0)} ranges` })),
      h("div", { class: "rs-row rs-hd" }, h("span"), h("span", { text: "Next hour" }), h("span", { text: "By 15:15" })),
      row("50"), row("80"), row("90"),
      h("p", { class: "tiny muted", style: { margin: "8px 0 0" }, text: "How often the real price ended inside each band. Green = within 5 points of what the band promises." })));
  }).catch(() => {});
  return box;
}

/* ------------------------------------------------------------------ Radar: range cards (the % up/down is practice only) */
async function radarPage(main) {
  main.append(appTop("Radar", "F&O stocks: how far each may move today"));
  let d;
  try { d = await api("/api/fo-radar", { noCache: true }); } catch (e) { main.append(card(h("p", { class: "muted", style: { margin: 0 }, text: "Radar not ready yet: " + e.message }))); return; }
  const rad = d.radar || {};
  if (!rad.times || !rad.times.length) { main.append(card(h("p", { class: "muted", style: { margin: 0 }, text: rad.message || "No radar scores yet today." })), moreLink("#/radar-scores", "Scores and exam ›")); return; }
  const t = rad.times[rad.times.length - 1], rows = rad.by_time[t] || [];
  let mode = "moves";
  const chips = h("div"), list = h("div", { class: "stack" });
  main.append(h("div", { class: "row between wrap" }, h("span", { class: "tiny muted", text: (rad.mode === "live" ? "Live · " : "Last session · ") + fmtDate(rad.date) + " · " + t + " · " + rows.length + " stocks" }), moreLink("#/radar-scores", "Scores and exam ›")), rangeScoreBox(), chips, list);
  const draw = () => {
    chips.replaceChildren(h("div", { class: "chips" }, ...[["moves", "Biggest moves"], ["up", "Gainers"], ["down", "Losers"], ["warn", "Events today"]].map(([k, tt]) =>
      h("button", { type: "button", class: "exp-chip", "aria-pressed": String(k === mode), text: tt, onclick: () => { mode = k; draw(); } }))));
    const rr = mode === "warn" ? rows.filter((c) => (c.warn || []).length) : [...rows].sort((a, b) => mode === "up" ? (b.ret_open ?? -9) - (a.ret_open ?? -9) : mode === "down" ? (a.ret_open ?? 9) - (b.ret_open ?? 9) : Math.abs(b.ret_open ?? 0) - Math.abs(a.ret_open ?? 0));
    list.replaceChildren(...rr.slice(0, 30).map((c) => {
      const r80 = c.range && c.range.close && c.range.close["80"], r1h = c.range && c.range.hour && c.range.hour["80"];
      return h("div", { class: "glass card pf-card radar-card" },
        h("div", { class: "pf-head" }, avatar(c.symbol), h("a", { class: "grow", href: "#/stock/" + c.symbol }, h("div", { class: "strong small clamp", text: shortName(c.symbol) }),
          h("div", { class: "tiny muted num", text: `${num(c.price)}${c.lot ? " · lot " + c.lot : ""}` })),
          h("div", { class: "r" }, h("div", { class: "num small " + cls(c.ret_open), text: spct(c.ret_open) }), h("div", { class: "tiny muted", text: "today" }))),
        r80 ? vRange(r80[0], r80[1], c.price, { caption: "Likely by 15:15 · ≈80%" }) : h("p", { class: "tiny muted", style: { margin: "8px 0 0" }, text: "No range for this stock yet" }),
        r1h ? h("div", { class: "tiny muted num", style: { marginTop: "4px" }, text: `Next hour: ${num(r1h[0])} – ${num(r1h[1])}` }) : null,
        h("div", { class: "row between", style: { marginTop: "10px", gap: "8px" } },
          h("div", { class: "row wrap", style: { gap: "6px" } }, ...(c.warn || []).slice(0, 2).map((w) => vTag(w, "w")), isNum(c.score) ? vTag(`Direction ${pct(c.score, 0)} · practice only`) : null),
          tradeBtns({ kind: "equity", symbol: c.symbol, price: c.price, product: "MIS" }, true)));
    }));
  };
  draw();
}
ROUTES.radar = ["fno", radarPage];
ROUTES["radar-scores"] = ["fno", pageRadar];
