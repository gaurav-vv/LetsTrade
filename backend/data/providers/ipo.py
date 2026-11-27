"""IPOs: NSE issue lists + details (official), grey-market premium (GMP, unofficial) and registrar allotment links.

- NSE: /api/ipo-current-issue, /api/all-upcoming-issues?category=ipo, /api/public-past-issues, /api/ipo-detail.
- GMP: ipowatch.in's public GMP table (mainboard + SME). GMP is an unofficial, unregulated grey-market quote,
  shown only as "what the street is guessing"; it is often wrong.
- Allotment: registrars and BSE use captchas, so the app does not check for you. It shows the right registrar's
  official page (and BSE's) and never sends your PAN anywhere itself.
Only public pages are requested; no user data leaves the PC.
"""

from __future__ import annotations

import re
import time
from datetime import date, datetime
from html.parser import HTMLParser

import httpx

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
GMP_URL = "https://ipowatch.in/ipo-grey-market-premium-latest-ipo-gmp/"
REGISTRARS = [  # (pattern in registrar name, label, official allotment page)
    (r"kfin|karvy", "KFin Technologies", "https://ipostatus.kfintech.com/"),
    (r"link\s*intime|mufg|mpms", "MUFG Intime (Link Intime)", "https://in.mpms.mufg.com/Initial_Offer/public-issues.html"),
    (r"bigshare", "Bigshare Services", "https://ipo.bigshareonline.com/IPO_Status.html"),
    (r"skyline", "Skyline Financial", "https://www.skylinerta.com/ipo.php"),
    (r"cameo", "Cameo Corporate", "https://ipostatus1.cameoindia.com/"),
    (r"maashitla", "Maashitla Securities", "https://maashitla.com/allotment-status/public-issues"),
    (r"purva", "Purva Sharegistry", "https://www.purvashare.com/investor-service/ipo-query"),
    (r"integrated", "Integrated Registry", "https://www.integratedregistry.in/RegistrarsToSTA.aspx?Mod=ipo"),
    (r"kosmic", "Kosmic RTA", "https://www.kosmic.co.in/ipo-allotment-status"),
    (r"beetal", "Beetal Financial", "https://beetal.in/ipo-status/"),
]
BSE_ALLOTMENT = "https://www.bseindia.com/investors/appli_check.aspx"
NSE_ALLOTMENT = "https://www.nseindia.com/products/dynaContent/equities/ipos/ipo_login.jsp"


class _Tables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self.row = self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.tables.append([])
        elif tag == "tr" and self.tables:
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None and self.row is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if self.tables:
                self.tables[-1].append(self.row)
            self.row = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)


def _num(s) -> float | None:
    m = re.search(r"-?[\d,]+(?:\.\d+)?", str(s or ""))
    return float(m.group().replace(",", "")) if m else None


def norm(name: str) -> str:
    s = re.sub(r"\b(limited|ltd|ipo|upcoming|open|closed|close|allotted|listed|sme|india|the|and|&)\b", " ", name.lower())
    return re.sub(r"[^a-z0-9]", "", s)


def parse_gmp(html: str) -> list[dict]:
    p = _Tables()
    p.feed(html)
    out = []
    kind_by_table = 0
    for t in p.tables:
        if not t or not any("gmp" in c.lower() for c in t[0]):
            continue
        kind_by_table += 1
        head = [c.lower() for c in t[0]]
        col = {k: next((i for i, c in enumerate(head) if k in c), None) for k in ("company", "gmp", "price", "gain", "date")}
        for r in t[1:]:
            if col["company"] is None or len(r) <= max(v for v in col.values() if v is not None):
                continue
            name = r[col["company"]]
            status = next((w for w in ("Upcoming", "Open", "Closed", "Allotted", "Listed") if name.endswith(w)), None)
            gmp = _num(r[col["gmp"]]) if col["gmp"] is not None else None
            price = _num(r[col["price"]]) if col["price"] is not None else None
            out.append({"name": name[: -len(status)].strip() if status else name, "status_hint": status, "gmp": gmp, "price": price,
                        "gain_pct": (gmp / price) if gmp is not None and price else None, "dates": r[col["date"]] if col["date"] is not None else None,
                        "board": "Mainboard" if kind_by_table == 1 else "SME", "key": norm(name)})
    return out


def fetch_gmp(client: httpx.Client | None = None) -> list[dict]:
    c = client or httpx.Client(headers={"User-Agent": UA}, timeout=30, follow_redirects=True)
    r = c.get(GMP_URL)
    r.raise_for_status()
    return parse_gmp(r.text)


class NSE:
    def __init__(self, client: httpx.Client | None = None):
        self.c = client or httpx.Client(headers={"User-Agent": UA, "Accept": "application/json", "Accept-Language": "en-US,en;q=0.9",
                                                 "Referer": "https://www.nseindia.com/"}, timeout=30, follow_redirects=True)
        self._warm = False

    def get(self, path: str):
        if not self._warm:
            self.c.get("https://www.nseindia.com/market-data/all-upcoming-issues-ipo")
            self._warm = True
        for k in range(3):
            r = self.c.get("https://www.nseindia.com/api/" + path)
            if r.status_code == 200 and r.text.strip()[:1] in "[{":
                return r.json()
            time.sleep(1 + k)
            self._warm = False
            self.c.get("https://www.nseindia.com/market-data/all-upcoming-issues-ipo")
        raise RuntimeError(f"NSE {path}: {r.status_code}")


def _d(s) -> str | None:
    for fmt in ("%d-%b-%Y", "%d-%B-%Y"):
        try:
            return datetime.strptime(str(s).strip().title(), fmt).date().isoformat()
        except ValueError:
            continue
    return None


def list_ipos(nse: NSE, past: int = 40, today: date | None = None) -> list[dict]:
    today = today or date.today()
    items: dict[str, dict] = {}
    for x in nse.get("ipo-current-issue") or []:
        items[x["symbol"]] = {"symbol": x["symbol"], "name": x.get("companyName"), "open": _d(x.get("issueStartDate")),
                              "close": _d(x.get("issueEndDate")), "price_band": x.get("issuePrice"), "series": x.get("series", "EQ"),
                              "subscription": _num(x.get("noOfTime")), "status": "open"}
    for x in nse.get("all-upcoming-issues?category=ipo") or []:
        st = "open" if (_d(x.get("issueStartDate")) or "9") <= today.isoformat() <= (_d(x.get("issueEndDate")) or "0") else "upcoming"
        items.setdefault(x["symbol"], {"symbol": x["symbol"], "name": x.get("companyName"), "open": _d(x.get("issueStartDate")),
                                       "close": _d(x.get("issueEndDate")), "price_band": x.get("issuePrice"), "series": x.get("series", "EQ"),
                                       "issue_size_shares": _num(x.get("issueSize")), "status": st})
    for x in (nse.get("public-past-issues") or [])[:past]:
        if x.get("symbol") in items:
            continue
        lst = _d(x.get("listingDate"))
        items[x["symbol"]] = {"symbol": x["symbol"], "name": x.get("company"), "open": _d(x.get("ipoStartDate")), "close": _d(x.get("ipoEndDate")),
                              "listing": lst, "price_band": x.get("priceRange"), "issue_price": _num(x.get("issuePrice")),
                              "series": x.get("securityType", "EQ"),
                              "status": "listed" if lst and lst <= today.isoformat() else "allotment"}
    for it in items.values():
        lo, hi = (_num(p) for p in (re.findall(r"[\d,.]+", it.get("price_band") or "") + [None, None])[:2])
        it["price_hi"] = hi or lo or it.get("issue_price")
    return list(items.values())


def detail(nse: NSE, symbol: str, series: str = "EQ") -> dict:
    d = nse.get(f"ipo-detail?symbol={symbol}&series={series}")
    info = {x.get("title"): x.get("value") for x in (d.get("issueInfo") or {}).get("dataList", []) if x.get("title")}
    clean = lambda v: " ".join(str(v or "").replace('"', "").split())  # noqa: E731
    lot = _num(info.get("Bid Lot") or info.get("Minimum Order Quantity"))
    reg = clean(info.get("Name of the Registrar"))
    subs = []
    for b in d.get("bidDetails") or []:
        subs.append({"category": b.get("category"), "times": _num(b.get("noOfTime")), "offered": _num(b.get("noOfSharesOffered")),
                     "bid": _num(b.get("noOfsharesBid"))})
    return {"symbol": symbol, "name": next(iter(info), symbol), "period": clean(info.get("Issue Period")), "size": clean(info.get("Issue Size")),
            "type": clean(info.get("Issue Type")), "price_range": clean(info.get("Price Range")), "face_value": clean(info.get("Face Value")),
            "lot": int(lot) if lot else None, "discount": clean(info.get("Discount")),
            "retail_max": clean(info.get("Maximum Subscription Amount for Retail Investor")),
            "lead_managers": clean(info.get("Book Running Lead Managers")), "registrar": reg, "allotment": allotment_links(reg),
            "categories": clean(info.get("Categories")), "subscription": subs}


def allotment_links(registrar: str) -> list[dict]:
    out = []
    for pat, label, url in REGISTRARS:
        if registrar and re.search(pat, registrar, re.I):
            out.append({"label": f"{label} (registrar)", "url": url})
            break
    out += [{"label": "BSE allotment status", "url": BSE_ALLOTMENT}, {"label": "NSE allotment status", "url": NSE_ALLOTMENT}]
    return out


def est_profit(price: float | None, gmp: float | None, lot: int | None, err: tuple[float, float] | None = None) -> dict | None:
    """Expected listing-day profit if the stock opens at issue price + GMP and you sell the allotted lot at the open.

    Charges: a delivery sale (STT, exchange, DP, brokerage, GST); IPO allotment itself has no buy charges.
    `err` = (low, high) listing-vs-GMP misses in % points from our own GMP log, once enough IPOs have listed.
    """
    if not price or gmp is None:
        return None
    from backend.live.papertrade import charges

    est = price + gmp
    out = {"per_share": gmp, "pct": gmp / price, "est_listing": est}
    if lot:
        cost = charges("equity", "CNC", "SELL", lot, est)["total"]
        out |= {"lot": lot, "invest": lot * price, "per_lot": lot * gmp - cost, "charges": cost, "pct_net": (lot * gmp - cost) / (lot * price)}
        if err:
            lo, hi = (lot * price * (gmp / price + e) - charges("equity", "CNC", "SELL", lot, max(price * (1 + gmp / price + e), 0.01))["total"] for e in err)
            out |= {"per_lot_lo": lo, "per_lot_hi": hi}
    return out


def first_days(prices_path, symbols: list[str]) -> dict[str, dict]:
    """First NSE session per symbol (listing day): date, open, close."""
    import pandas as pd

    syms = sorted({s for s in symbols if s})
    if not syms:
        return {}
    try:
        p = pd.read_parquet(prices_path, columns=["symbol", "trading_date", "open", "close"], filters=[("symbol", "in", syms)])
    except Exception:  # noqa: BLE001 - prices file missing or unreadable
        return {}
    if p.empty:
        return {}
    f = p.sort_values("trading_date").groupby("symbol").first()
    return {s: {"date": str(pd.Timestamp(r.trading_date).date()), "open": float(r.open), "close": float(r.close)} for s, r in f.iterrows()}


def update_gmp_log(log: dict, items: list[dict], today: str) -> bool:
    """Keep one GMP reading per IPO per day (key = NSE symbol) so later we can check GMP against the real listing."""
    changed = False
    for it in items:
        sym, g = it.get("symbol"), it.get("gmp")
        if not sym or g is None or it.get("status") == "listed":
            continue
        e = log.setdefault(sym, {"name": it.get("name"), "price": it.get("price_hi"), "board": it.get("board"), "points": []})
        e["price"] = it.get("price_hi") or e.get("price")
        if e["points"] and e["points"][-1][0] == today:
            if e["points"][-1][1] != g:
                e["points"][-1][1] = g
                changed = True
        else:
            e["points"].append([today, g])
            changed = True
    return changed


def gmp_track(log: dict, firsts: dict[str, dict]) -> dict:
    """How far the real listing open was from the last GMP before listing, over the IPOs we logged."""
    import numpy as np

    rows = []
    for sym, e in log.items():
        f, px = firsts.get(sym), e.get("price")
        pts = [p for p in e.get("points", []) if f and p[0] < f["date"]]
        if not f or not px or not pts:
            continue
        g = pts[-1][1] / px
        a = f["open"] / px - 1
        rows.append({"symbol": sym, "gmp_pct": g, "open_pct": a, "miss": a - g, "listing": f["date"]})
    if not rows:
        return {"n": 0, "rows": []}
    m = np.array([r["miss"] for r in rows])
    return {"n": len(rows), "median_miss": float(np.median(m)), "median_abs_miss": float(np.median(np.abs(m))),
            "gmp_too_high": int((m < 0).sum()), "p25": float(np.percentile(m, 25)), "p75": float(np.percentile(m, 75)),
            "rows": sorted(rows, key=lambda r: r["listing"], reverse=True)[:20]}


def recent_listings(items: list[dict], firsts: dict[str, dict]) -> dict:
    """Real listing-day results of recent NSE IPOs (open and close vs issue price)."""
    import numpy as np

    rows = []
    for it in items:
        f, px = firsts.get(it.get("symbol") or ""), it.get("issue_price") or it.get("price_hi")
        if it.get("status") != "listed" or not f or not px:
            continue
        it["listed_open_pct"], it["listed_close_pct"] = f["open"] / px - 1, f["close"] / px - 1
        rows.append(it["listed_open_pct"])
    if not rows:
        return {"n": 0}
    r = np.array(rows)
    return {"n": len(r), "median_open": float(np.median(r)), "above_issue": int((r > 0).sum()), "below_issue": int((r < 0).sum())}


MIN_TRACK = 5  # logged listings needed before the profit range uses our own GMP misses


def record_gmp(state_dir, items: list[dict], today: str) -> dict:
    """Load data/state/gmp_log.json, add today's GMP readings, save if anything changed; returns the log."""
    import json
    from pathlib import Path

    p = Path(state_dir) / "gmp_log.json"
    try:
        log = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except ValueError:
        log = {}
    if update_gmp_log(log, items, today):
        p.write_text(json.dumps(log), encoding="utf-8")
    return log


def merge_gmp(ipos: list[dict], gmp: list[dict]) -> list[dict]:
    by = {g["key"]: g for g in gmp}
    for it in ipos:
        k = norm(it.get("name") or "")
        g = by.get(k) or next((v for kk, v in by.items() if kk and k and (kk.startswith(k[:10]) or k.startswith(kk[:10]))), None)
        if g:
            it["gmp"] = g["gmp"]
            it["board"] = g["board"]
            px = it.get("price_hi") or g.get("price")
            it["price_hi"] = px
            it["gmp_pct"] = (g["gmp"] / px) if g.get("gmp") is not None and px else None
            it["est_listing"] = px + g["gmp"] if px and g.get("gmp") is not None else None
    return ipos
