/* LetsTrade screens: the mockup layouts (Paper Light / Mono Pro) built on app.js data and actions.
   Loaded after app.js. Every feature keeps working because the old page functions still build the
   content; this file adds the mockup header to every page and rebuilds Home, Search and the stock page head. */

/* ------------------------------------------------------------------ icons (static SVG, no user text) */
const ICON = {
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
  bell: '<path d="M6 8a6 6 0 1 1 12 0c0 7 3 8 3 8H3s3-1 3-8M10 21h4"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.2 4.2l2.1 2.1M17.7 17.7l2.1 2.1M2 12h3M19 12h3M4.2 19.8l2.1-2.1M17.7 6.3l2.1-2.1"/>',
  back: '<path d="m15 18-6-6 6-6"/>',
  star: '<path d="m12 3.5 2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9l-5.2 2.7 1-5.8-4.3-4.1 5.9-.9z"/>',
  chain: '<path d="M4 19V5M4 19h16M8 15l3-4 3 2 5-6"/>',
  moon: '<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
  x: '<path d="M6 6l12 12M18 6 6 18"/>',
};
function svgIcon(name) {
  const sp = h("span", { class: "ico", "aria-hidden": "true" });
  sp.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${ICON[name]}</svg>`;
  return sp;
}
function iconBtn(name, label, href, onclick, extra = "") {
  const attrs = { class: "icon-btn hdr " + extra, "aria-label": label, title: label };
  const el = href ? h("a", { ...attrs, href }) : h("button", { ...attrs, type: "button", onclick });
  el.append(svgIcon(name));
  return el;
}
let NAVS = 0;
window.addEventListener("hashchange", () => { NAVS++; });
const goBack = () => { if (NAVS > 0) history.back(); else go("#/"); };

/* ------------------------------------------------------------------ page header (mockup "top" row) */
const commonActs = () => [iconBtn("search", "Search", "#/search", null, "phone-only"), iconBtn("bell", "Alerts", "#/alerts", null, "phone-only"),
  iconBtn("gear", "Settings", "#/settings", null, "phone-only")];
function appTop(title, sub, { back = false, lead = null, acts = null } = {}) {
  return h("div", { class: "app-top" },
    back ? iconBtn("back", "Back", null, goBack) : null, lead,
    h("h1", { class: "page-title" }, h("span", { class: "t", text: title }), sub ? h("span", { class: "sub", text: sub }) : null),
    h("div", { class: "app-acts" }, ...(acts || commonActs())));
}
const PAGE_TITLES = { fno: ["F&O", "Index chart & option chain"], index: ["Index", "Live chart"], options: ["Option AI", "Chance per option"], radar: ["Radar", "F&O stocks today"],
  papertrade: ["Paper trading", "The AI's own paper trades"], intraday: ["Intraday lab", "Day-trading tests"], knowledge: ["Knowledge", "Every technique, tested"] };
const marketSub = () => new Date().toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short", timeZone: "Asia/Kolkata" }) +
  (LIVE.on === false ? "" : LIVE.open ? " · market open" : " · market closed");

/* After every route: put the mockup header on top of the page (before the section pills), and
   switch the phone bottom bar for the Buy/Sell bar on pages that have one. */
function decoratePage(page) {
  if (!page) return;
  document.body.classList.toggle("has-buybar", !!page.querySelector(".buybar"));
  if (page.dataset.dec) { const t = page.querySelector(":scope > .app-top"); if (t && page.firstElementChild !== t) page.prepend(t); return; }
  page.dataset.dec = "1";
  const sec = page.querySelector(":scope > .secnav");
  if (page.dataset.nosec && sec) sec.remove();
  let top = page.querySelector(":scope > .app-top");
  if (!top) {
    const h1 = page.querySelector(":scope > h1.page-title, :scope > .hero h1.page-title, :scope > div > h1.page-title");
    const key = location.hash.replace(/^#\/?/, "").split(/[/?]/)[0];
    if (h1 && !h1.closest(".app-top")) {
      const sub = h1.nextElementSibling && h1.nextElementSibling.classList.contains("page-meta") ? h1.nextElementSibling.textContent : null;
      top = appTop(h1.textContent, sub);
      h1.remove();
    } else if (PAGE_TITLES[key]) top = appTop(PAGE_TITLES[key][0], PAGE_TITLES[key][1]);
    if (top) page.prepend(top);
  } else page.prepend(top);
}
new MutationObserver(() => decoratePage($("#main").firstElementChild)).observe($("#main"), { childList: true });

/* ------------------------------------------------------------------ recent searches */
const RC_KEY = "mm-recent";
const rcGet = () => { try { return JSON.parse(localStorage.getItem(RC_KEY) || "[]").filter((s) => /^[A-Z0-9&_.\-]{1,30}$/.test(s)); } catch { return []; } };
const rcPush = (s) => { const r = rcGet().filter((x) => x !== s); r.unshift(s); try { localStorage.setItem(RC_KEY, JSON.stringify(r.slice(0, 8))); } catch { /* full */ } };

/* ------------------------------------------------------------------ small building blocks */
const listCard = (...rows) => h("div", { class: "glass list-card" }, ...rows);
const h2Row = (title, link) => h("div", { class: "h2row" }, h("h2", { text: title }), link || null);
const moreLink = (href, text) => h("a", { class: "more-link", href, text });
function rangeBand(lo, hi, now, labels = null) {
  if (![lo, hi, now].every(isNum) || hi <= lo) return null;
  const pad = (hi - lo) * 0.35, a = lo - pad, b = hi + pad, at = (v) => Math.max(0, Math.min(100, ((v - a) / (b - a)) * 100));
  return h("div", null,
    h("div", { class: "rbar" }, h("div", { class: "band", style: { left: at(lo) + "%", right: 100 - at(hi) + "%" } }), h("div", { class: "now", style: { left: at(now) + "%" } })),
    h("div", { class: "rlab num" }, h("span", { text: labels ? labels[0] : num(lo, 0) }), h("span", { class: "strong", text: "now " + num(now, 0) }), h("span", { text: labels ? labels[1] : num(hi, 0) })));
}
function idxMini(q, spark) {
  const card2 = h("a", { class: "glass idx-mini", href: (q.has_options ? "#/fno/" : "#/index/") + q.key },
    h("span", { class: "name", text: q.name }), h("span", { class: "val num", text: num(q.ltp) }),
    h("span", { class: "small num " + cls(q.change), text: chg(q) }));
  const sp = h("div", { class: "spark" });
  card2.append(sp);
  if (spark && spark.length > 1) sp.append(sparkline(spark, 140, 34));
  return card2;
}
function newsMini(x) {
  const when = new Date(x.ts).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false });
  const t = (x.tags || [])[0];
  const title = x.link ? h("a", { class: "small strong", href: x.link, target: "_blank", rel: "noopener noreferrer", text: x.title }) : h("div", { class: "small strong", text: x.title });
  return h("div", { class: "news-mini" }, h("div", { class: "row between" }, h("span", { class: "tiny muted clamp", text: `${x.source} · ${when}${x.sym ? " · " + x.sym : ""}` }),
    t ? h("span", { class: "pill sm " + (/result/.test(t) ? "warn" : "info"), text: t }) : null), title);
}

/* ------------------------------------------------------------------ Home (mockup home.html) */
async function homePage(main) {
  const home = await api("/api/home");
  if (!home.ready) return noStateBanner(main);
  const st = STATE.status || {};
  main.append(appTop("Home", marketSub(), { lead: h("img", { class: "app-logo", src: "/static/logo.svg", alt: "", width: 40, height: 40 }) }));
  main.append(h("a", { class: "search-pill phone-only", href: "#/search" }, svgIcon("search"), h("span", { text: "Search stocks, F&O, IPO" })));
  if (st.synthetic) main.append(h("div", { class: "banner warn", role: "note" }, h("strong", { text: "Demo mode." }), h("span", { text: " Prices are synthetic test data." })));
  // areas: a = indices, b = watchlist, c = news, d = everything else (folded)
  const A = h("div", { class: "home-a stack" }), B = h("div", { class: "home-b stack" }), C = h("div", { class: "home-c stack" }), D = h("div", { class: "home-d" });
  main.append(h("div", { class: "home-grid2" }, A, B, C, D));

  // ---- indices: each card carries its tested 15:15 range
  const idxBox = h("div", { class: "idx2" }), idxPills = h("div", { class: "chips" });
  A.append(idxBox, idxPills);
  const ranges = {};
  const idxCard = (q) => {
    const rg = ranges[q.key];
    return h("a", { class: "glass card idx-r", href: (q.has_options ? "#/fno/" : "#/index/") + q.key },
      h("div", { class: "row between" }, h("span", { class: "v-lbl", text: q.name }), rg ? vHr("≈80% hit rate") : null),
      h("div", { class: "row between", style: { marginTop: "6px", alignItems: "baseline" } }, h("span", { class: "mid num", text: num(q.ltp) }), h("span", { class: "small num strong " + cls(q.change), text: chg(q) })),
      rg ? vRange(rg[0], rg[1], q.ltp, { caption: "Likely close by 15:15", fmt: (v) => num(v, 0) }) : h("p", { class: "tiny muted", style: { margin: "10px 0 0" }, text: LIVE.open ? "Loading today's likely range…" : "The likely range shows during market hours" }));
  };
  let idxLast = [];
  const drawIdx = async () => {
    const idx = (await liveIndices()) || [];
    if (!idx.length) {
      const m = home.market || {};
      idxBox.replaceChildren(h("div", { class: "glass card idx-r" }, h("span", { class: "v-lbl", text: "Nifty 200 · equal weight" }), h("div", { class: "mid num", text: num(m.index_level) }),
        h("span", { class: "small num " + cls(m.change_1d), text: spct(m.change_1d) + " today" })));
      return;
    }
    const pick = ["NIFTY", "BANKNIFTY"].map((k) => idx.find((q) => q.key === k)).filter(Boolean);
    idxLast = pick;
    idxBox.replaceChildren(...pick.map(idxCard));
    idxPills.replaceChildren(...idx.filter((q) => !pick.includes(q)).slice(0, 3).map((q) => h("a", { class: "pill num", href: (q.has_options ? "#/fno/" : "#/index/") + q.key },
      h("span", { text: q.name + " " + num(q.ltp, 0) + " " }), h("span", { class: cls(q.change), text: isNum(q.change_pct) ? spct(q.change_pct) : "" }))),
      h("span", { class: "pill" }, h("span", { class: "mkt-dot " + (LIVE.open ? "open" : "") }), LIVE.open ? "Live" : "Closed"));
  };
  await drawIdx();
  ["NIFTY", "BANKNIFTY"].forEach((k) => api(`/api/options/${k}`).then((r) => { const rg = r.chain && r.chain.range && r.chain.range["80"]; if (rg) { ranges[k] = rg; if (idxLast.length) idxBox.replaceChildren(...idxLast.map(idxCard)); } }).catch(() => {}));

  // ---- watchlist: price, change and a mini range for F&O stocks
  const all = await stocks().catch(() => []);
  const bySym = Object.fromEntries(all.map((x) => [x.symbol, x]));
  const wl = wlGet().slice(0, 6);
  const wlBox = listCard(h("p", { class: "small muted pad", text: "Tap the star on any stock to track it here." }));
  B.append(h2Row("Watchlist", moreLink("#/watchlist", wl.length ? "Edit" : "Open")), wlBox);
  let radarRange = {};
  const wlRow = (sym, q) => {
    const r = bySym[sym] || {}, px = q.ltp ?? r.price, ch = q.change_pct ?? r.change, rg = radarRange[sym];
    return h("a", { class: "wl-row", href: "#/stock/" + sym }, avatar(sym),
      h("div", { class: "grow" }, h("div", { class: "row between" }, h("span", { class: "strong small clamp", text: shortName(sym) }), h("span", { class: "num strong small", text: num(px) })),
        rg ? vRange(rg[0], rg[1], px, { mini: true }) : null,
        h("div", { class: "row between tiny muted num", style: { marginTop: "5px" } }, h("span", { text: rg ? `${num(rg[0])} – ${num(rg[1])} likely` : sym }), h("span", { class: cls(ch), text: spct(ch) }))));
  };
  const drawWl = async () => { if (!wl.length) return; const q = await wlQuotes(wl); wlBox.replaceChildren(...wl.map((s2) => wlRow(s2, q[s2] || {}))); };
  drawWl();
  if (wl.length) api("/api/fo-radar").then((r) => {
    const rad = r.radar || {}, t = rad.times && rad.times[rad.times.length - 1];
    for (const c of (t && rad.by_time[t]) || []) { const rg = c.range && c.range.close && c.range.close["80"]; if (rg) radarRange[c.symbol] = rg; }
    drawWl();
  }).catch(() => {});

  // ---- news on your stocks
  const newsSyms = [...wl, ...SCREENS[0][2](all).slice(0, 2).map((r) => r.symbol)].filter((s2, i, a) => a.indexOf(s2) === i).slice(0, 3);
  const newsBox = listCard(h("p", { class: "small muted pad", text: "Loading news…" }));
  C.append(h2Row(wl.length ? "News on your stocks" : "News on top movers"), newsBox);
  Promise.all(newsSyms.map((s2) => api(`/api/news/${encodeURIComponent(s2)}`).then((n) => [...(n.announcements || []).filter((x) => !x.routine).slice(0, 2), ...(n.headlines || []).slice(0, 2)].map((x) => ({ ...x, sym: s2 }))).catch(() => [])))
    .then((lists) => {
      const items = lists.flat().sort((a, b) => Date.parse(b.ts) - Date.parse(a.ts)).slice(0, 5);
      newsBox.replaceChildren(...(items.length ? items.map((x) => {
        const tg = (x.tags || [])[0];
        const kind = tg && /result|earn/.test(tg) ? "w" : tg ? "i" : "";
        const when = new Date(x.ts).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false });
        return h("div", { class: "v-note" }, h("span", { class: "mk", style: { background: kind === "w" ? "var(--amber)" : kind === "i" ? "var(--accent)" : "var(--line-strong)" } }),
          h("div", { style: { minWidth: 0, flex: 1 } }, h("div", { class: "row between", style: { gap: "8px" } }, h("span", { class: "tiny muted clamp", text: `${x.source} · ${when} · ${x.sym}` }), tg ? vTag(tg, kind) : null),
            x.link ? h("a", { class: "small strong news-t", href: x.link, target: "_blank", rel: "noopener noreferrer", text: x.title }) : h("div", { class: "small strong", text: x.title })));
      }) : [h("p", { class: "small muted pad", text: "No news in the last week." })]));
    });

  // ---- folded: movers, market breadth, AI picks, trading screens, all stocks
  const fold = h("details", { class: "glass fold-card home-fold" }, h("summary", null, h("span", { text: "More: movers, market breadth, AI picks, all stocks" }), h("span", { class: "muted", text: "›" })));
  const inner = h("div", { class: "stack" });
  fold.append(inner);
  D.append(fold);
  let built = false;
  const build = () => {
    if (built) return;
    built = true;
    const mvBox = listCard();
    let which = "gainers", showAll = false;
    const mvTabs = h("div");
    const extraFor = { volume: (r) => num(r.vol_ratio, 1) + "× usual volume", active: (r) => inrShort(r.turnover) + " traded", high52: (r) => spct(r.dist_52w_high) + " from 52W high",
      low52: (r) => spct(r.price / r.low_52w - 1) + " above 52W low", delivery: (r) => pct(r.delivery_pct, 0) + " delivery", oversold: (r) => "RSI " + num(r.rsi, 0), overbought: (r) => "RSI " + num(r.rsi, 0),
      near52: (r) => spct(r.dist_52w_high) + " from 52W high" };
    const main3 = [["gainers", "Gainers"], ["losers", "Losers"], ["active", "Most active"]];
    const seeAll = h("button", { type: "button", class: "more-link", text: "More screens", onclick: () => { showAll = !showAll; seeAll.textContent = showAll ? "Fewer" : "More screens"; drawMv(); } });
    const drawMv = () => {
      mvTabs.replaceChildren(tabs(main3, which, (k) => { which = k; drawMv(); }, "Top movers"),
        showAll ? h("div", { class: "chip-row", style: { marginTop: "8px" } }, ...SCREENS.filter(([k]) => !main3.some((m) => m[0] === k)).map(([k, t]) =>
          h("button", { type: "button", class: "exp-chip", "aria-pressed": String(k === which), text: t, onclick: () => { which = k; drawMv(); } }))) : null);
      mvTabs.firstChild.classList.add("seg-full");
      const rows = SCREENS.find((s2) => s2[0] === which)[2](all).slice(0, showAll ? 10 : 5);
      mvBox.replaceChildren(...(rows.length ? rows.map((r) => moverRow(r, extraFor[which] ? extraFor[which](r) : r.symbol)) : [h("p", { class: "small muted pad", text: "No stocks match right now." })]));
    };
    inner.append(h2Row("Top movers", seeAll), mvTabs, mvBox);
    drawMv();
    const m = home.market || {};
    const moodBox = h("div", { class: "chart-box" });
    inner.append(h2Row("Market breadth", LIVE.on === false ? null : moreLink("#/index/NIFTY200", "Live chart")), h("div", { class: "glass card" },
      h("div", { class: "row between wrap" }, h("div", null, h("div", { class: "v-lbl", text: "Nifty 200 · equal weight · 1 year" }), h("div", { class: "mid num", text: num(m.index_level) })),
        h("div", { class: "row wrap", style: { gap: "6px" } }, vTag("1Y " + spct(m.change_1y), m.change_1y >= 0 ? "u" : "d"), vTag(pct(m.breadth, 0) + " above 200-DMA"))),
      h("div", { style: { marginTop: "10px" } }, h("div", { class: "row between tiny muted" }, h("span", { text: "Stocks above their 200-day average" }), h("span", { class: "num", text: pct(m.breadth, 0) })), vBar(m.breadth, m.breadth >= 0.5 ? "u" : "d")),
      moodBox));
    chart(moodBox, { points: (m.series || []).map((p) => ({ x: Date.parse(p.date), v: p.value })), height: 170, minimal: true, label: "Market index over the last year",
      lines: [{ key: "v", color: (m.change_1y || 0) >= 0 ? "var(--up)" : "var(--down)", area: true }], lastTag: "v", lastColor: (m.change_1y || 0) >= 0 ? "var(--up)" : "var(--down)",
      tagFmt: (x) => new Date(x).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" }) });
    const sc = home.scan || {};
    const gateOpen = sc.gate_open !== false && isNum(sc.threshold);
    inner.append(h2Row("AI picks", moreLink("#/setups", "All")));
    if (sc.signals && sc.signals.length) inner.append(h("div", { class: "stack" }, sc.signals.slice(0, 3).map((x) => setupCard(x, true))));
    else inner.append(h("div", { class: "glass card" }, h("div", { class: "row between" }, h("span", { class: "strong small", text: gateOpen ? "No buy setups today" : "No-trade mode" }), vTag(gateOpen ? "Checked" : "Paused", gateOpen ? "" : "w")),
      h("p", { class: "tiny muted", style: { margin: "6px 0 0" }, text: gateOpen ? `None of ${sc.candidates ?? "the"} stocks scored above the buy line. Staying out is a valid answer.`
        : "On years it never saw, the AI's picks didn't beat holding every stock, so it suggests nothing." })));
    inner.append(screensPanel(all, { set: (k) => { which = k; showAll = true; seeAll.textContent = "Fewer"; drawMv(); mvTabs.scrollIntoView({ behavior: "smooth", block: "start" }); }, onChange: () => {} }));
    const allBox = h("div");
    const f2 = h("details", { class: "glass fold-card" }, h("summary", null, h("span", { text: `All stocks (${all.length})` }), h("span", { class: "muted", text: "›" })), allBox);
    f2.addEventListener("toggle", () => { if (f2.open && !allBox.firstChild) allBox.append(table([
      { label: "Company", key: "symbol", render: (v) => h("span", { class: "row co-cell" }, avatar(v), h("span", null, h("strong", { class: "co-name", text: shortName(v) }), h("span", { class: "tiny muted co-sym", text: v }))) },
      { label: "Price", key: "price", fmt: (v) => inr(v) }, { label: "1D", key: "change", fmt: spct, sign: true }, { label: "1Y", key: "change_1y", fmt: spct, sign: true },
      { label: "RSI", key: "rsi", fmt: (v) => num(v, 0) }, { label: "60D trend", key: "spark", render: (v) => sparkline(v) },
    ], all, { onRow: (r) => go("#/stock/" + r.symbol) })); });
    inner.append(f2);
    const mvLive = async () => {
      if (!LIVE.open || !inner.isConnected) return;
      try {
        const r = await api("/api/live/movers");
        for (const x of all) { const q = r.quotes[x.symbol]; if (q && isNum(q.ltp)) { x.price = q.ltp; x.change = q.change_pct; if (isNum(q.volume)) x.turnover = q.ltp * q.volume; } }
        drawMv();
      } catch { /* keep last close */ }
    };
    mvLive();
  };
  fold.addEventListener("toggle", () => { if (fold.open) build(); });
  if (detail() === "pro") { fold.open = true; build(); }
  if (LIVE.open) every(10000, () => { drawIdx(); drawWl(); });
}
ROUTES[""][1] = homePage;

/* ------------------------------------------------------------------ Search (mockup search.html) */
async function searchPage(main) {
  main.dataset.nosec = "1";
  const input = h("input", { type: "search", class: "search-big", placeholder: "Search stocks, F&O, IPO", autocomplete: "off", "aria-label": "Search", enterkeyhint: "search" });
  const top = h("div", { class: "app-top" }, iconBtn("back", "Back", null, goBack), h("label", { class: "search-pill live" }, svgIcon("search"), input));
  let kind = "all";
  const chipsBox = h("div"), out = h("div");
  main.append(top, chipsBox, out);
  const all = await stocks().catch(() => []);
  const idx = (await liveIndices()) || [];
  const drawChips = () => chipsBox.replaceChildren(h("div", { class: "chips" }, ...[["all", "All"], ["stocks", "Stocks"], ["fno", "F&O"], ["index", "Index"]].map(([k, t]) =>
    h("button", { type: "button", class: "exp-chip", "aria-pressed": String(k === kind), text: t, onclick: () => { kind = k; drawChips(); draw(); } }))));
  const stockRow = (x) => h("a", { class: "mv-row", href: "#/stock/" + x.symbol }, avatar(x.symbol),
    h("div", { class: "mv-name" }, h("div", { class: "clamp strong", text: shortName(x.symbol) }), h("div", { class: "tiny muted", text: x.symbol + " · NSE" + (x.other ? "" : "") })),
    x.other ? h("span", { class: "tiny muted", text: "›" }) : h("div", { class: "mv-px" }, h("div", { class: "num strong", text: inr(x.price) }), h("div", { class: "tiny num " + cls(x.change), text: spct(x.change) })));
  const idxRow = (q) => h("a", { class: "mv-row", href: (q.has_options ? "#/fno/" : "#/index/") + q.key }, h("span", { class: "avatar idx", text: q.name.split(" ").map((w) => w[0]).join("").slice(0, 2) }),
    h("div", { class: "mv-name" }, h("div", { class: "strong", text: q.name }), h("div", { class: "tiny muted", text: q.has_options ? "Index · option chain" : "Index" })),
    h("div", { class: "mv-px" }, h("div", { class: "num strong", text: num(q.ltp) }), h("div", { class: "tiny num " + cls(q.change), text: isNum(q.change_pct) ? spct(q.change_pct) : "" })));
  const draw = () => {
    const q = input.value.trim().toUpperCase();
    if (!q) {
      const rc = rcGet();
      out.replaceChildren(...(rc.length ? [h2Row("Recent", h("button", { type: "button", class: "more-link", text: "Clear", onclick: () => { localStorage.removeItem(RC_KEY); draw(); } })),
        h("div", { class: "chips" }, ...rc.map((s) => h("a", { class: "pill", href: "#/stock/" + s, text: shortName(s) })))] : []),
        h2Row("Indices"), listCard(...idx.slice(0, 6).map(idxRow)),
        h("p", { class: "tiny muted", style: { margin: "4px" }, text: "One search for everything. Results open the stock page, the index or its option chain." }));
      return;
    }
    const fno = new Set(all.filter((x) => x.fo || x.in_fo).map((x) => x.symbol));
    const uni = all.filter((x) => x.symbol.includes(q) || coName(x.symbol).toUpperCase().includes(q));
    const inUni = new Set(all.map((x) => x.symbol));
    const rest = Object.entries(COMPANIES).filter(([s, c]) => !inUni.has(s) && (s.includes(q) || (c.name || "").toUpperCase().includes(q)))
      .sort(([a], [b]) => (a.startsWith(q) ? 0 : 1) - (b.startsWith(q) ? 0 : 1) || a.localeCompare(b)).slice(0, 20).map(([s]) => ({ symbol: s, other: true }));
    const ix = idx.filter((x) => x.name.toUpperCase().includes(q) || x.key.includes(q));
    const blocks = [];
    if ((kind === "all" || kind === "index" || kind === "fno") && ix.length) blocks.push(h2Row(kind === "fno" ? "Option chains" : "Indices"), listCard(...ix.filter((x) => kind !== "fno" || x.has_options).map(idxRow)));
    const st = kind === "fno" ? uni.filter((x) => fno.has(x.symbol)) : kind === "index" ? [] : [...uni, ...rest];
    if (st.length) blocks.push(h2Row(kind === "fno" ? "F&O stocks" : "Stocks"), listCard(...st.slice(0, 15).map(stockRow)));
    if (kind === "fno" && st.length) blocks.push(h("p", { class: "tiny muted", style: { margin: "4px" }, text: "Open a stock, then 🧠 for its options." }));
    out.replaceChildren(...(blocks.length ? blocks : [h("div", { class: "glass card" }, h("p", { class: "muted small", style: { margin: 0 }, text: `No match for “${input.value.trim()}”.` }))]));
  };
  input.addEventListener("input", draw);
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") { const a = out.querySelector("a.mv-row"); if (a) go(a.getAttribute("href")); } });
  drawChips(); draw();
  setTimeout(() => input.focus(), 50);
}
ROUTES.search = ["markets", searchPage];

/* ------------------------------------------------------------------ Stock page (mockup stock.html) */
const pageStockBase = pageStock;
pageStock = async function (main, symbol) {
  await pageStockBase(main, symbol);
  rcPush(symbol);
  const headCard = main.querySelector(".split > div > .card");
  const sh = headCard && headCard.querySelector(".stock-head");
  if (!sh) return;
  const actions = sh.querySelector(".stock-actions");
  const trade = actions && actions.querySelector(".trade-btns");
  const priceEl = headCard.querySelector(".price-big");
  const curPx = () => parseFloat((priceEl && priceEl.textContent || "").replace(/[^0-9.]/g, "")) || null;
  // top row: back · option AI · alert · watchlist star
  const star = iconBtn("star", "Watchlist", null, () => { const on = wlToggle(symbol); star.setAttribute("aria-pressed", String(on)); toast(on ? "Added to watchlist" : "Removed from watchlist"); });
  star.setAttribute("aria-pressed", String(wlHas(symbol)));
  star.classList.add("star");
  const top = h("div", { class: "app-top" }, iconBtn("back", "Back", null, goBack), h("div", { style: { flex: 1 } }),
    h("div", { class: "app-acts show" }, iconBtn("chain", "Options for this stock", "#/options/" + symbol), iconBtn("bell", "Create alert", null, () => alertDialog(symbol, curPx())), star));
  main.prepend(top);
  if (actions) actions.querySelectorAll(".star-btn").forEach((b) => b.remove());
  // name row stays at the top of the card; the chart gets its own soft card like the mockup
  sh.classList.add("name-row");
  const box = headCard.querySelector(".chart-box"), ctl = headCard.querySelector(".chart-controls");
  if (box && ctl) {
    const chartCard = h("div", { class: "glass card chart-card" });
    headCard.after(chartCard);
    chartCard.append(box, ctl);
    headCard.classList.add("head-plain");
  }
  // Buy / Sell: a fixed bar at the bottom on phones (replaces the tab bar), inline on desktop
  if (trade) {
    const bar = h("div", { class: "buybar" }); bar.append(trade);
    if (window.innerWidth > 920) sh.after(bar); else main.append(bar);
  }
  // three range cards under the chart
  const facts = h("div", { class: "grid3 facts" });
  (main.querySelector(".chart-card") || headCard).after(facts);
  try {
    const d = await api(`/api/stocks/${encodeURIComponent(symbol)}?range=1M`);
    const s0 = d.stats || {}, px = curPx() || d.price;
    const fact = (k, ...kids) => h("div", { class: "glass fact" }, h("span", { class: "v-lbl", text: k }), ...kids);
    const lv = swingLevel(s0.atr_pct);
    const rangeFact = (lo, hi, label) => fact(label, vRange(lo, hi, px, { mini: true }) || h("span"), h("span", { class: "tiny strong num", style: { marginTop: "6px" }, text: isNum(lo) ? `${num(lo, 0)} – ${num(hi, 0)}` : "–" }));
    facts.replaceChildren(rangeFact(s0.low, s0.high, "Today"),
      fact("Daily swing", vSeg5(lv), h("span", { class: "tiny strong", style: { marginTop: "6px" }, text: `${SWING_WORD[lv]}${isNum(s0.atr_pct) ? " · " + pct(s0.atr_pct, 1) : ""}` })),
      rangeFact(s0.low_52w, s0.high_52w, "52 weeks"));
    // 80% range to 15:15 for F&O stocks (the radar's tested range model) replaces "Today"
    (window.requestIdleCallback || setTimeout)(() => api("/api/fo-radar").then((r) => {
      const rad = r.radar || {}, t = rad.times && rad.times[rad.times.length - 1], row = t && (rad.by_time[t] || []).find((x) => x.symbol === symbol);
      const rg = row && row.range && row.range.close && row.range.close["80"];
      if (rg) facts.children[0].replaceWith(rangeFact(rg[0], rg[1], "Likely by 15:15"));
      const w = row && (row.warn || [])[0];
      if (w) facts.after(h("div", { class: "row", style: { gap: "6px" } }, vTag(w, "w"), h("span", { class: "tiny muted", text: "The AI strategies skip this stock today" })));
    }).catch(() => {}));
  } catch { facts.remove(); }
  decoratePage(main);
};
