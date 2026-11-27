"""Two more paper rules (from the night studies, scripts/server/study_night*.py). Paper only, never sent to a broker.

- "overnight" (🌙): at ~15:21 buy 1 lot of futures in the 5 F&O stocks with the highest average overnight return
  (15:25 price -> next 9:20 open) over the last 20 nights (Lou, Polk & Skouras 2019), skipping banned stocks and
  stocks with results; sell at the open of the 9:20 candle next session. Exam (Aug 2025 - Oct 2026, after futures
  costs): +0.13%/night, 64% of nights up, 12 of 14 months up, t +2.2; worst night -6%.
- "strangle" (🛡): two sessions before the NIFTY weekly expiry, at ~15:21 sell the call and the put about 1.5x the
  ATM straddle away from spot (the volatility risk premium: options price bigger moves than usually happen) and hold
  to expiry. Exam: +Rs 1,491 per lot per week, 90% of weeks up, t +2.8; worst week -Rs 18,300 per lot.
Fills for settlement come from Kotak 5-min candles (overnight) and the NIFTY close on expiry day (strangle).
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger("marketmind")
OVERNIGHT_TOP = 5
OVERNIGHT_LOOKBACK = 20
STRANGLE_K = 1.5
STRANGLE_SESSIONS = 2
OPEN_FROM, OPEN_TO = 1521, 1528   # entry window (HHMM)


# ------------------------------------------------------------------ helpers
def holidays(root: str | Path) -> set[date]:
    """NSE holidays known in advance (official list) plus days found missing afterwards; see backend/data/holidays.py."""
    from backend.data import holidays as hol

    return {date.fromisoformat(d) for d in hol.load(root)}


def sessions_until(today: date, expiry: date, hol: set[date]) -> int:
    """Number of trading sessions after `today` up to and including `expiry`."""
    n, d = 0, today
    while d < expiry:
        d += timedelta(days=1)
        if d.weekday() < 5 and d not in hol:
            n += 1
    return n


def next_session(d: date, hol: set[date]) -> date:
    d += timedelta(days=1)
    while d.weekday() >= 5 or d in hol:
        d += timedelta(days=1)
    return d


def last_session(d: date, hol: set[date]) -> date:
    """d itself on a trading day, else the trading day before it (weekends / holidays show the last session)."""
    while d.weekday() >= 5 or d in hol:
        d -= timedelta(days=1)
    return d


BUY_HM = 1520  # the paper buy is at ~15:21; Kotak's 5-min stock history usually ends with the 15:10 candle


def _buy_close(df: pd.DataFrame) -> pd.Series:
    """Per day: close of the last candle at or before 15:20 (the 15:20 candle when Kotak has it, else 15:10)."""
    hm = df["t"].dt.hour * 100 + df["t"].dt.minute
    m = hm <= BUY_HM
    sub = pd.DataFrame({"day": df.loc[m, "t"].dt.normalize().to_numpy(), "t": df.loc[m, "t"].to_numpy(), "close": df.loc[m, "close"].to_numpy(float)})
    return sub.sort_values("t").groupby("day")["close"].last()


def nights(df: pd.DataFrame) -> pd.Series:
    """Overnight return per morning: open of the 9:20 candle / close of the previous day's 15:20 candle - 1."""
    # Since ~Aug 2026 Kotak's stock history has no 15:15-15:25 candles, so a "15:20 only" buy price dropped every
    # recent night and the ranking silently used months-old nights. The last candle up to 15:20 keeps them in.
    hm = df["t"].dt.hour * 100 + df["t"].dt.minute
    day = df["t"].dt.normalize()
    b = _buy_close(df)
    o = pd.Series(df.loc[hm == 920, "open"].to_numpy(float), index=day[hm == 920])
    x = pd.DataFrame({"buy": b[~b.index.duplicated()], "o920": o[~o.index.duplicated()]}).sort_index()
    r = x["o920"] / x["buy"].shift(1) - 1
    return r.where(r.abs() <= 0.15)


def overnight_signal(candles: dict[str, pd.DataFrame], lookback: int = OVERNIGHT_LOOKBACK) -> pd.Series:
    out = {}
    for s, df in candles.items():
        if df is None or len(df) < 200:
            continue
        r = nights(df).dropna().tail(lookback)
        if len(r) >= int(lookback * 0.75):
            out[s] = float(r.mean())
    return pd.Series(out, dtype=float).sort_values(ascending=False)


def pick_strikes(chain: dict, k: float = STRANGLE_K) -> dict | None:
    spot = chain.get("spot") or 0
    rows = [s for s in chain.get("strikes") or [] if (s.get("ce") or {}).get("ltp") and (s.get("pe") or {}).get("ltp")]
    if not spot or len(rows) < 6:
        return None
    atm = min(rows, key=lambda s: abs(s["strike"] - spot))
    stra = atm["ce"]["ltp"] + atm["pe"]["ltp"]
    calls = [s for s in rows if s["strike"] >= spot + k * stra]
    puts = [s for s in rows if s["strike"] <= spot - k * stra]
    if not calls or not puts:
        return None
    c, p = min(calls, key=lambda s: s["strike"]), max(puts, key=lambda s: s["strike"])
    return {"spot": spot, "straddle": stra, "ce": {"strike": c["strike"], "ltp": c["ce"]["ltp"], "neo": c["ce"].get("neo")},
            "pe": {"strike": p["strike"], "ltp": p["pe"]["ltp"], "neo": p["pe"].get("neo")}}


def strangle_costs(prem: float, d0: date, lot: int) -> float:
    """Per unit: STT on the sold premium, exchange + GST, brokerage for 2 orders, slippage (1% of premium + 10 paise)."""
    stt = (0.001 if d0 >= date(2024, 10, 1) else 0.000625) * prem
    return stt + 0.0003503 * prem * 1.18 + 2 * 20 * 1.18 / max(lot, 1) + 0.01 * prem + 0.1


def strangle_result(t: dict, close_exp: float) -> dict:
    lot = int(t["lot"])
    prem = t["legs"]["ce"]["entry"] + t["legs"]["pe"]["entry"]
    pay = max(close_exp - t["legs"]["ce"]["strike"], 0) + max(t["legs"]["pe"]["strike"] - close_exp, 0)
    cost = strangle_costs(prem, date.fromisoformat(t["date"]), lot)
    pnl = prem - pay - cost
    margin = 0.12 * t["spot"]
    return dict(t, status="closed", entry=round(prem, 2), exit=round(pay, 2), exit_reason=f"expiry, NIFTY closed {close_exp:,.0f}",
                gross=float((prem - pay) / margin), net=float(pnl / margin), costs=float(cost / margin), rs=float(pnl * lot),
                settled_at=datetime.now().isoformat(timespec="seconds"))


def overnight_result(t: dict, df_entry: pd.DataFrame, df_next: pd.DataFrame) -> dict | None:
    from backend.intraday.strategy import FuturesCosts

    h0 = df_entry["t"].dt.hour * 100 + df_entry["t"].dt.minute
    h1 = df_next["t"].dt.hour * 100 + df_next["t"].dt.minute
    b, s = df_entry.loc[h0 == BUY_HM, "close"], df_next.loc[h1 == 920, "open"]
    if s.empty:
        return None
    # buy price: the 15:20 candle close; Kotak usually has no candle after 15:10 now, so then the live price the
    # paper trade was actually opened at (~15:21), and only as a last resort the last candle before 15:20
    if not b.empty:
        buy = float(b.iloc[-1])
    elif t.get("price_at_signal"):
        buy = float(t["price_at_signal"])
    else:
        bc = _buy_close(df_entry)
        if bc.empty:
            return None
        buy = float(bc.iloc[-1])
    sell = float(s.iloc[0])
    rt = FuturesCosts().round_trip(max(buy * t["lot"], 1.0))
    g = sell / buy - 1
    return dict(t, status="closed", entry=buy, exit=sell, exit_reason="sold 9:20 next morning", gross=float(g), net=float(g - rt),
                costs=float(rt), rs=float((g - rt) * buy * t["lot"]), settled_at=datetime.now().isoformat(timespec="seconds"))


# ------------------------------------------------------------------ open
def _radar_warn(state: Path) -> dict[str, list[str]]:
    import json

    p = state / "radar.json"
    try:
        s = json.loads(p.read_text(encoding="utf-8"))
        cards = s["by_time"][s["times"][-1]]
        return {c["symbol"]: c.get("warn", []) for c in cards}
    except Exception:  # noqa: BLE001
        return {}


def open_overnight(neo, root: str | Path, state: str | Path, now: datetime) -> list[dict]:
    from backend.intraday import data as idata
    from backend.intraday import paper

    root, state = Path(root), Path(state)
    day = now.date().isoformat()
    book = paper.load_book(root)
    if any(t["date"] == day and t["rule"] == "overnight" for t in book["trades"]):
        return []
    fo = pd.read_csv(root / "data/nse/fo_stocks.csv")
    lots = dict(fo[["symbol", "lot"]].values)
    candles = {s: df for s, df in idata.load(root / "data/intraday/5min").items() if s in lots}
    last = max((df["t"].max() for df in candles.values() if len(df)), default=None)
    if last is None or (now.date() - last.date()).days > 5:
        log.warning("overnight: 5-min cache is stale (%s); skipped", last)
        return []
    sig = overnight_signal(candles)
    # the cache is refreshed in the evening; top up the missing days (incl. this morning) for the leading candidates
    try:
        tokens = neo.stock_tokens()
        for s in list(sig.index[:30]):
            df = candles[s]
            start = (df["t"].max() + timedelta(days=1)).date()
            if s in tokens and start <= now.date():
                new = idata.clean(neo.history(f"nse_cm|{tokens[s]}", "5min", start, now.date()))
                candles[s] = pd.concat([df, new], ignore_index=True).drop_duplicates("t").sort_values("t")
        sig = overnight_signal({s: candles[s] for s in sig.index[:30]})
    except Exception as exc:  # noqa: BLE001 - fall back to the cached ranking
        log.warning("overnight top-up: %s", exc)
    warn = _radar_warn(state)
    ok = [s for s in sig.index if not any(k in w.lower() for w in warn.get(s, []) for k in ("ban", "results"))]
    picks = ok[:OVERNIGHT_TOP]
    quotes = {}
    try:
        quotes = neo.stock_quotes(picks)
    except Exception as exc:  # noqa: BLE001
        log.warning("overnight quotes: %s", exc)
    new = []
    for rank, s in enumerate(picks, 1):
        new.append({"id": f"{day}:overnight:{s}", "date": day, "rule": "overnight", "kind": "overnight", "symbol": s, "side": "long",
                    "time": now.strftime("%H:%M"), "rank": rank, "score": None, "signal": float(sig[s]),
                    "price_at_signal": (quotes.get(s) or {}).get("ltp"),
                    "lot": paper._sized_qty({"symbol": s, "price": (quotes.get(s) or {}).get("ltp"), "lot": int(lots.get(s) or 1)}, lots),
                    "lot_size": int(lots.get(s) or 1),
                    "reasons": [f"avg overnight {sig[s] * 100:+.2f}% over the last {OVERNIGHT_LOOKBACK} nights"], "warn": [],
                    "status": "open", "rules_v": 1})
    if new:
        book["trades"] += new
        paper.save_book(root, book)
        log.info("paper: overnight bought %s", ", ".join(picks))
    return new


def open_strangle(neo, root: str | Path, now: datetime) -> dict | None:
    from backend.intraday import paper

    root = Path(root)
    day = now.date().isoformat()
    book = paper.load_book(root)
    if any(t["date"] == day and t["rule"] == "strangle" for t in book["trades"]) or day in book.get("strangle_skipped", {}):
        return None
    chain = neo.option_chain("NIFTY", None, 40)
    exp = date.fromisoformat(str(chain.get("expiry"))[:10])
    if sessions_until(now.date(), exp, holidays(root)) != STRANGLE_SESSIONS:
        return None
    pk = pick_strikes(chain)
    if pk is None:
        book.setdefault("strangle_skipped", {})[day] = "no liquid strikes far enough out"
        paper.save_book(root, book)
        return None
    lot = int(chain.get("lot_size") or 75)
    t = {"id": f"{day}:strangle:NIFTY", "date": day, "rule": "strangle", "kind": "strangle", "symbol": "NIFTY", "side": "short",
         "option": f"NIFTY {exp} {pk['pe']['strike']:g} PE + {pk['ce']['strike']:g} CE (sold)", "expiry": exp.isoformat(),
         "time": now.strftime("%H:%M"), "score": None, "spot": pk["spot"], "straddle": pk["straddle"], "lot": lot,
         "legs": {"ce": dict(pk["ce"], entry=pk["ce"]["ltp"]), "pe": dict(pk["pe"], entry=pk["pe"]["ltp"])},
         "price_at_signal": pk["ce"]["ltp"] + pk["pe"]["ltp"], "status": "open", "rules_v": 1,
         "reasons": [f"sold {STRANGLE_K}x the expected move ({pk['straddle']:.0f} pts) away on both sides, held to expiry"]}
    book["trades"].append(t)
    paper.save_book(root, book)
    log.info("paper: strangle %s for %.1f", t["option"], t["price_at_signal"])
    return t


# ------------------------------------------------------------------ intraday option selling (live prices only)
# "isell" (🔻): at 10:15 sell a NIFTY and a BANKNIFTY call + put ~1x the ATM straddle away; buy back if the pair costs
# 40% more than it was sold for, else at 15:15. Backtest (scripts/server/study_sell.py) looked very strong but its
# constant-IV repricing was optimistic vs the recorded live chain (scripts/server/check_sell_live.py), so this paper
# rule uses ONLY real live quotes (every ~30 s) for entry, stop and exit.
ISELL_KEYS = ("NIFTY", "BANKNIFTY")
ISELL_OPEN = (1015, 1025)
ISELL_K = 1.0
ISELL_STOP = 0.40
ISELL_EXIT = 1515
ISELL_SLIP = 0.005


def isell_result(t: dict, exit_px: float, reason: str, now: datetime) -> dict:
    from backend.intraday.options import option_cost

    lot = int(t["lot"])
    e = float(t["entry"])
    cost = 2 * float(option_cost(e / 2, lot, ISELL_SLIP))  # two legs, sold then bought back
    pnl = e - exit_px - cost
    return dict(t, status="closed", exit=round(exit_px, 2), exit_reason=reason, gross=float((e - exit_px) / e),
                net=float(pnl / e), costs=float(cost / e), rs=float(pnl * lot), settled_at=now.isoformat(timespec="seconds"))


def open_isell(neo, root: str | Path, now: datetime) -> list[dict]:
    from backend.intraday import paper

    root = Path(root)
    day = now.date().isoformat()
    book = paper.load_book(root)
    have = {t["symbol"] for t in book["trades"] if t["date"] == day and t["rule"] == "intraday_sell"}
    new = []
    for key in ISELL_KEYS:
        if key in have:
            continue
        try:
            chain = neo.option_chain(key, None, 40)
            pk = pick_strikes(chain, k=ISELL_K)
        except Exception as exc:  # noqa: BLE001
            log.warning("isell %s: %s", key, exc)
            continue
        if not pk or not pk["ce"].get("neo") or not pk["pe"].get("neo"):
            continue
        entry = pk["ce"]["ltp"] + pk["pe"]["ltp"]
        exp = str(chain.get("expiry"))[:10]
        new.append({"id": f"{day}:intraday_sell:{key}", "date": day, "rule": "intraday_sell", "kind": "isell", "symbol": key, "side": "short",
                    "option": f"{key} {exp} {pk['pe']['strike']:g} PE + {pk['ce']['strike']:g} CE (sold)", "expiry": exp,
                    "time": now.strftime("%H:%M"), "score": None, "spot": pk["spot"], "straddle": pk["straddle"],
                    "lot": int(chain.get("lot_size") or 1), "legs": {"ce": dict(pk["ce"], entry=pk["ce"]["ltp"]), "pe": dict(pk["pe"], entry=pk["pe"]["ltp"])},
                    "entry": round(entry, 2), "price_at_signal": round(entry, 2), "stop_px": round(entry * (1 + ISELL_STOP), 2),
                    "max_seen": round(entry, 2), "status": "open", "rules_v": 1,
                    "reasons": [f"sold ~{ISELL_K:g}x the expected move away; stop if the pair costs +{ISELL_STOP:.0%}; else bought back 15:15"]})
    if new:
        book["trades"] += new
        paper.save_book(root, book)
        log.info("paper: intraday sell %s", ", ".join(t["option"] for t in new))
    return new


def manage_isell(neo, root: str | Path, now: datetime) -> int:
    """Check every open intraday-sell trade with live quotes: stop, 15:15 exit, or update the last seen price."""
    from backend.intraday import paper

    root = Path(root)
    book = paper.load_book(root)
    hm = now.hour * 100 + now.minute
    changed = 0
    for i, t in enumerate(book["trades"]):
        if t.get("kind") != "isell" or t["status"] != "open":
            continue
        stale = t["date"] < now.date().isoformat()
        px = None
        if not stale:
            try:
                a = (neo.contract_quote(t["legs"]["ce"]["neo"]) or {}).get("ltp")
                b = (neo.contract_quote(t["legs"]["pe"]["neo"]) or {}).get("ltp")
                px = float(a) + float(b) if a is not None and b is not None else None
            except Exception as exc:  # noqa: BLE001
                log.warning("isell quote %s: %s", t["id"], exc)
        if px is not None:
            t["last"], t["last_t"] = round(px, 2), now.strftime("%H:%M")
            t["max_seen"] = round(max(float(t.get("max_seen") or 0), px), 2)
            changed += 1
            if px >= t["stop_px"]:
                book["trades"][i] = isell_result(t, px, f"stop-loss {now:%H:%M}", now)
                continue
            if hm >= ISELL_EXIT:
                book["trades"][i] = isell_result(t, px, "15:15 buy-back", now)
                continue
        elif stale or hm >= 1530:
            if t.get("last") is not None:
                book["trades"][i] = isell_result(t, float(t["last"]), f"closed at last price {t.get('last_t')}", now)
            else:
                book["trades"][i] = dict(t, status="void", exit_reason="no live quotes")
            changed += 1
    if changed:
        paper.save_book(root, book)
    return changed


# ------------------------------------------------------------------ settle
def settle_extra(neo, root: str | Path, now: datetime) -> int:
    from backend.intraday import data as idata
    from backend.intraday import paper

    root = Path(root)
    book = paper.load_book(root)
    hol = holidays(root)
    hm = now.hour * 100 + now.minute
    done, tokens = 0, None
    for i, t in enumerate(book["trades"]):
        if t["status"] != "open" or t.get("kind") not in ("overnight", "strangle"):
            continue
        d0 = date.fromisoformat(t["date"])
        try:
            if t["kind"] == "overnight":
                d1 = next_session(d0, hol)
                if now.date() < d1 or (now.date() == d1 and hm < 925):
                    continue
                tokens = tokens or neo.stock_tokens()
                ns = f"nse_cm|{tokens[t['symbol']]}"
                df = idata.clean(neo.history(ns, "5min", d0, now.date()))
                days = sorted(df["t"].dt.date.unique())
                nxt = [d for d in days if d > d0]
                nt = overnight_result(t, df[df["t"].dt.date == d0], df[df["t"].dt.date == nxt[0]]) if nxt else None
            else:
                e = date.fromisoformat(t["expiry"])
                if now.date() < e or (now.date() == e and hm < 1535):
                    continue
                u = neo._underlying("NIFTY")
                df = idata.clean(neo.history(f"{u.seg}|{u.token}", "5min", e, e))
                nt = strangle_result(t, float(df["close"].iloc[-1])) if len(df) else None
        except Exception as exc:  # noqa: BLE001
            log.warning("paper settle %s: %s", t["id"], exc)
            nt = None
        if nt is None:
            if (now.date() - d0).days > 10:
                book["trades"][i] = dict(t, status="void", exit_reason="no candles from Kotak")
                done += 1
            continue
        book["trades"][i] = nt
        done += 1
    if done:
        paper.save_book(root, book)
    return done


def tick(neo, root: str | Path, state: str | Path, now: datetime, memo: dict) -> None:
    """Called every ~30 s by the radar loop. Opens in the 15:21-15:28 window, settles at most every 10 minutes."""
    hm = now.hour * 100 + now.minute
    day = now.date()
    if ISELL_OPEN[0] <= hm <= ISELL_OPEN[1] and neo.is_open() and memo.get("isell_opened") != day:
        memo["isell_opened"] = day
        try:
            open_isell(neo, root, now)
        except Exception as exc:  # noqa: BLE001
            log.warning("paper isell open: %s", exc)
    if hm >= ISELL_OPEN[0]:
        try:
            manage_isell(neo, root, now)
        except Exception as exc:  # noqa: BLE001
            log.warning("paper isell manage: %s", exc)
    if OPEN_FROM <= hm <= OPEN_TO and neo.is_open() and memo.get("opened") != day:
        memo["opened"] = day
        for fn in (lambda: open_overnight(neo, root, state, now), lambda: open_strangle(neo, root, now)):
            try:
                fn()
            except Exception as exc:  # noqa: BLE001
                log.warning("paper extra open: %s", exc)
    if hm >= 925 and (memo.get("settled") is None or (now - memo["settled"]).total_seconds() > 600):
        memo["settled"] = now
        try:
            settle_extra(neo, root, now)
        except Exception as exc:  # noqa: BLE001
            log.warning("paper extra settle: %s", exc)
