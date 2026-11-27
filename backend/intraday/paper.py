"""Live paper trading: the radar's own picks traded on paper with real Kotak prices, settled every evening.

Nothing is ever sent to a broker. Trades live in data/live/paper/book.json.

Rules (fixed in advance, so the live record is a fair forward test):
- "exam_rule": exactly the rule the v2 exam used: at each radar time take a stock whose best plan (buy or sell
  futures) scores at or above that plan's line, skip F&O-ban stocks, one trade per stock, max 3 a day.
- "top8": every day, the 8 highest-scored stocks at 10:15 (best of buy/sell plan). Always trades, so the live
  sample grows ~3 trades a day and we learn faster whether "the AI's favourites" are any good.
- "option": once a day at 10:15, buy the NIFTY option the option-chain AI rates most likely to profit, hold to 15:15.
Entry = open of the 5-min candle right after the decision candle (same as the exam); stock trades exit at the
plan's stop/target (stop assumed first if one candle touches both) or the 15:10 candle close. Futures are priced
from the stock's cash candles (as in the exam). Costs: futures intraday / options round-trip charges + slippage.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from backend.backtesting.stats import date_clustered_tstat
from backend.intraday.features import SQ_HM
from backend.intraday.strategy import EXITS, MAX_PER_DAY, FuturesCosts, _first_exit

log = logging.getLogger("marketmind")
TOP_TIME = "10:15"
TOP_N = 8
RANK_GROUPS = [(1, 3), (4, 6), (7, 8)]
OPTION_TIME = "10:15"
LIVE_GATE_TRADES = 100
EXTRA_KINDS = ("overnight", "strangle", "isell")
# Safety rules v2 (from 27 Oct 2026, after one short on a results day lost Rs 70k on 26 Oct).
# Studied on 2025-08..2026-10 data (scripts/server/study_rules.py): a 1% stop / 2% target cut the worst trade from
# about -Rs 40k to -Rs 6k and the worst day from -Rs 1.04 lakh to -Rs 43k, with the same ~zero average. No rule
# showed a reliable profit, so these are risk limits, not an edge.
RULES_VERSION = 2
SAFE_STOP, SAFE_TARGET = 0.010, 0.020
SKIP_WARNINGS = ("results", "ex-date", "ban")
# v3 (from 28 Oct, scripts/server/study_improve.py): equal money per trade and no one-way baskets. On the exam months
# "max 4 a side" cut the worst Top-8 day from -Rs 43k to -Rs 28k with the same (about zero) average.
TARGET_RS = 500_000      # each trade is about Rs 5 lakh of futures (whole lots)
MAX_LOT_RS = 1_000_000   # skip stocks where ONE lot is worth more than Rs 10 lakh (cannot be sized fairly)
TOP_PER_SIDE = 4


def book_path(root: str | Path) -> Path:
    return Path(root) / "data/live/paper/book.json"


def load_book(root: str | Path) -> dict:
    p = book_path(root)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"trades": [], "days": {}}


def save_book(root: str | Path, book: dict) -> None:
    p = book_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(book, default=str, indent=1), encoding="utf-8")
    tmp.replace(p)


def label_to_hm(label: str) -> int:
    """Radar time label '9:45' (decision made when the 9:40 candle closes) -> decision candle start 940."""
    h, m = (int(x) for x in label.split(":"))
    t = h * 60 + m - 5
    return (t // 60) * 100 + t % 60


def _best_plan(c: dict) -> tuple[str, dict] | None:
    plans = c.get("plans") or {}
    if not plans:
        return None
    side = max(plans, key=lambda s: plans[s]["p"])
    return side, plans[side]


def _sized_qty(c: dict, lots: dict) -> int:
    """Quantity (shares) for about TARGET_RS of futures in whole lots, at least 1 lot."""
    lot = int(c.get("lot") or lots.get(c["symbol"]) or 1)
    px = float(c.get("price") or 0)
    n = max(1, round(TARGET_RS / (px * lot))) if px > 0 else 1
    return n * lot


def _stock_trade(day: str, rule: str, label: str, c: dict, side: str, pl: dict, lots: dict) -> dict:
    # v2: every automatic stock trade has a 1% stop loss and a 2% target (else exit 15:15)
    stop, tgt = SAFE_STOP, SAFE_TARGET
    return {"id": f"{day}:{rule}:{c['symbol']}", "date": day, "rule": rule, "kind": "future", "symbol": c["symbol"],
            "side": side, "variant": f"{side}_s10_t20", "stop_pct": stop, "target_pct": tgt, "time": label,
            "decision_hm": label_to_hm(label), "score": pl["p"], "line": pl.get("line"), "normal": pl.get("base"),
            "price_at_signal": c.get("price"), "lot": _sized_qty(c, lots), "lot_size": int(c.get("lot") or lots.get(c["symbol"]) or 1),
            "reasons": c.get("reasons", [])[:4], "warn": c.get("warn", []), "status": "open", "rules_v": 3}


def open_from_snapshot(snap: dict, root: str | Path) -> list[dict]:
    """Record new paper trades from a LIVE radar snapshot (idempotent: re-running the same snapshot adds nothing)."""
    if snap.get("mode") != "live" or not snap.get("times"):
        return []
    root = Path(root)
    day, label = snap["date"], snap["times"][-1]
    cards = snap["by_time"].get(label) or []
    lots_p = root / "data/nse/fo_stocks.csv"
    lots = dict(pd.read_csv(lots_p)[["symbol", "lot"]].values) if lots_p.exists() else {}
    book = load_book(root)
    have = {t["id"] for t in book["trades"]}
    today = [t for t in book["trades"] if t["date"] == day]
    new = []
    # v2: no stocks with results today/just out, ex-date or F&O ban, and only when the AI's chance beats normal
    ok = [c for c in cards if not any(k in w.lower() for w in c.get("warn", []) for k in SKIP_WARNINGS) and _best_plan(c)
          and _best_plan(c)[1]["p"] > (_best_plan(c)[1].get("base") or 0)
          and (c.get("price") or 0) * int(c.get("lot") or lots.get(c["symbol"]) or 1) <= MAX_LOT_RS]
    # exam rule: crosses its plan's line, max 3/day, one per stock
    taken = {t["symbol"] for t in today if t["rule"] == "exam_rule"}
    n = len(taken)
    for c in sorted(ok, key=lambda c: -_best_plan(c)[1]["p"]):
        side, pl = _best_plan(c)
        if n >= MAX_PER_DAY or c["symbol"] in taken or pl.get("line") is None or pl["p"] < pl["line"]:
            continue
        t = _stock_trade(day, "exam_rule", label, c, side, pl, lots)
        if t["id"] not in have:
            new.append(t)
            taken.add(c["symbol"])
            n += 1
    # top 8 at 10:15 (rank kept, so ranks 1-3 vs 4-6 vs 7-8 can be compared)
    if label == TOP_TIME and not any(t["rule"] == "top8" for t in today):
        # v2: never double up on a stock the exam rule already holds today (27 Oct: Shriram/Swiggy/Ujjivan were bought twice)
        free = [c for c in ok if c["symbol"] not in taken]
        picks, per_side = [], {"long": 0, "short": 0}
        for c in sorted(free, key=lambda c: -_best_plan(c)[1]["p"]):
            sd = _best_plan(c)[0]
            if len(picks) < TOP_N and per_side[sd] < TOP_PER_SIDE:
                picks.append(c)
                per_side[sd] += 1
        for rank, c in enumerate(picks, 1):
            side, pl = _best_plan(c)
            new.append(dict(_stock_trade(day, "top8", label, c, side, pl, lots), rank=rank))
    if new:
        book["trades"] += new
        save_book(root, book)
        log.info("paper: opened %d trade(s) at %s", len(new), label)
    return new


def _last_closed_candle(now: datetime) -> int:
    """Start time (hhmm) of the last fully closed 5-min candle; the trade enters at the next candle's open."""
    m = (now.hour * 60 + now.minute) // 5 * 5 - 5
    return (m // 60) * 100 + m % 60


def open_option(neo, root: str | Path, state: str | Path, key: str = "NIFTY") -> dict | None:
    """Once a day: paper-buy the option (within 6 strikes of spot) with the highest AI chance of profit."""
    from backend.intraday import options as opt

    root, state = Path(root), Path(state)
    now = neo.clock().replace(tzinfo=None)
    day = now.date().isoformat()
    book = load_book(root)
    if any(t["date"] == day and t["rule"] == "option" for t in book["trades"]) or day in book.get("option_skipped", {}):
        return None
    ob = opt.load_bundle(state)
    if not ob or not ob.get("index_dists"):
        return None
    chain = neo.option_chain(key, None, 20)
    if not chain.get("strikes"):
        return None
    score = opt.live_index_score(neo, key, root, ob) if ob.get("index_model") else None
    opt.annotate_chain(chain, ob["index_dists"], score, opt.avg_daily_range(key, root), now)
    spot = chain.get("spot") or 0
    strikes = sorted(chain["strikes"], key=lambda s: abs(s["strike"] - spot))[:12]
    legs = [(s, side, s[side]) for s in strikes for side in ("ce", "pe") if s.get(side) and (s[side].get("ai") or {}).get("p") is not None and s[side].get("neo")]
    if not legs:
        return None
    s, side, leg = max(legs, key=lambda x: x[2]["ai"]["p"])
    # v2: skip the day when even the best option is no better than a normal option (26 Oct: 49% vs 51%, lost 19%)
    if leg["ai"]["p"] <= (leg["ai"].get("p_normal") or 0):
        why = f"best option {leg['ai']['p']:.0%} <= normal {leg['ai'].get('p_normal') or 0:.0%}"
        book.setdefault("option_skipped", {})[day] = why  # decided once a day, never retried later
        save_book(root, book)
        log.info("paper: option skipped (%s)", why)
        return None
    t = {"id": f"{day}:option:{key}", "date": day, "rule": "option", "kind": "option", "symbol": key, "side": "long",
         "option": f"{key} {str(chain['expiry'])[:10]} {s['strike']:g} {side.upper()}", "neo": leg["neo"], "strike": s["strike"],
         "opt_type": side.upper(), "expiry": str(chain["expiry"])[:10], "time": f"{now:%H:%M}",
         "decision_hm": _last_closed_candle(now),
         "score": leg["ai"]["p"], "normal": leg["ai"].get("p_normal"), "price_at_signal": leg.get("ltp"),
         "lot": int(chain.get("lot_size") or 1), "direction_score": score, "status": "open", "rules_v": 3}
    book["trades"].append(t)
    save_book(root, book)
    log.info("paper: option %s at %s", t["option"], t["price_at_signal"])
    return t


def mark_live(neo, root: str | Path, now: datetime) -> int:
    """Live: record the moment an open stock trade crosses its stop or target (the 15:20 settlement still uses the
    5-min candles for the exact fill). Lets the app show stopped trades at the stop price instead of the current price."""
    root = Path(root)
    book = load_book(root)
    day = now.date().isoformat()
    open_ = [t for t in book["trades"] if t["date"] == day and t["status"] == "open" and t.get("kind") == "future"
             and t.get("stop_pct") and not t.get("hit") and t.get("price_at_signal")]
    if not open_:
        return 0
    q = neo.stock_quotes(sorted({t["symbol"] for t in open_}))
    n = 0
    for t in open_:
        ltp = (q.get(t["symbol"]) or {}).get("ltp")
        if not ltp:
            continue
        e, long = float(t["price_at_signal"]), t["side"] == "long"
        stop = e * (1 - t["stop_pct"]) if long else e * (1 + t["stop_pct"])
        tgt = e * (1 + t["target_pct"]) if long else e * (1 - t["target_pct"])
        if (ltp <= stop) if long else (ltp >= stop):
            t["hit"] = {"reason": "stop-loss", "price": round(stop, 2), "time": now.strftime("%H:%M")}
        elif (ltp >= tgt) if long else (ltp <= tgt):
            t["hit"] = {"reason": "target", "price": round(tgt, 2), "time": now.strftime("%H:%M")}
        else:
            continue
        n += 1
    if n:
        save_book(root, book)
    return n


def _day_candles(neo, neosym: str, d: date) -> pd.DataFrame:
    from backend.intraday import data as idata

    df = idata.clean(neo.history(neosym, "5min", d, d))
    df["hm"] = df["t"].dt.hour * 100 + df["t"].dt.minute
    return df.reset_index(drop=True)


def settle_trade(t: dict, df: pd.DataFrame) -> dict | None:
    """Fill entry/exit from that day's 5-min candles. Returns updated trade, or None if candles are incomplete."""
    hm = df["hm"].to_numpy()
    k = np.flatnonzero(hm == t["decision_hm"])
    sq = np.flatnonzero(hm == SQ_HM)
    if not len(k) or not len(sq) or k[0] + 1 > sq[0]:
        return None
    a, b = k[0] + 1, sq[0] + 1
    O, H, L, C = (df[c].to_numpy(float)[a:b] for c in ("open", "high", "low", "close"))
    entry = O[0]
    if not entry > 0:
        return None
    t = dict(t)
    if t["kind"] == "option":
        from backend.intraday.options import option_cost

        exit_px = C[-1]
        cost = float(option_cost(entry, t["lot"], 0.003))
        t.update(entry=float(entry), exit=float(exit_px), exit_reason="15:15 square-off",
                 gross=float(exit_px / entry - 1), net=float((exit_px - entry - cost) / entry), rs=float((exit_px - entry - cost) * t["lot"]))
    else:
        long = t["side"] == "long"
        o, hh, ll, last = O / entry, H / entry, L / entry, C[-1] / entry
        if t.get("stop_pct"):
            sp = 1 - t["stop_pct"] if long else 1 + t["stop_pct"]
            tp = 1 + t["target_pct"] if long else 1 - t["target_pct"]
            g = _first_exit(o, hh, ll, last, sp, tp, long)
            stop_hit = (ll <= sp) if long else (hh >= sp)
            tgt_hit = (hh >= tp) if long else (ll <= tp)
            js = int(np.argmax(stop_hit)) if stop_hit.any() else 10**6
            jt = int(np.argmax(tgt_hit)) if tgt_hit.any() else 10**6
            reason = "15:15 square-off" if js == jt == 10**6 else ("stop-loss" if js <= jt else "target")
        else:
            g, reason = (last - 1 if long else 1 - last), "15:15 square-off"
        rt = FuturesCosts().round_trip(max(entry * t["lot"], 1.0))
        net = g - rt
        t.update(entry=float(entry), exit=float(entry * (1 + g if long else 1 - g)), exit_reason=reason,
                 gross=float(g), net=float(net), costs=float(rt), rs=float(net * entry * t["lot"]))
    t["status"] = "closed"
    t["settled_at"] = datetime.now().isoformat(timespec="seconds")
    return t


def settle(neo, root: str | Path, today: date | None = None) -> int:
    """Close every open trade whose day has finished (after 15:20 for today). Safe to run many times."""
    root = Path(root)
    now = neo.clock().replace(tzinfo=None)
    today = today or now.date()
    book = load_book(root)
    tokens = None
    done = 0
    for i, t in enumerate(book["trades"]):
        if t["status"] != "open" or t.get("kind") in EXTRA_KINDS:  # overnight / strangle settle in paper_extra
            continue
        d = date.fromisoformat(t["date"])
        if d > today or (d == today and now.hour * 100 + now.minute < 1520):
            continue
        try:
            if t["kind"] == "option":
                ns = t["neo"]
            else:
                tokens = tokens or neo.stock_tokens()
                ns = f"nse_cm|{tokens[t['symbol']]}"
            nt = settle_trade(t, _day_candles(neo, ns, d))
        except Exception as exc:  # noqa: BLE001
            log.warning("paper settle %s: %s", t["id"], exc)
            nt = None
        if nt is None:
            if (today - d).days > 5:
                book["trades"][i] = dict(t, status="void", exit_reason="no candles from Kotak")
            continue
        book["trades"][i] = nt
        done += 1
    if done:
        save_book(root, book)
    return done


def _stats(ts: list[dict]) -> dict:
    if not ts:
        return {"trades": 0}
    df = pd.DataFrame(ts)
    daily = df.groupby("date")["rs"].sum()
    st = date_clustered_tstat(df["net"], df["date"]) if len(df) > 2 else {"t": None}
    cum = daily.cumsum()
    return {"trades": int(len(df)), "days": int(df["date"].nunique()), "win_rate": float((df["net"] > 0).mean()),
            "mean_net": float(df["net"].mean()), "rs_total": float(df["rs"].sum()), "rs_per_trade": float(df["rs"].mean()),
            "best_day_rs": float(daily.max()), "worst_day_rs": float(daily.min()), "pct_days_positive": float((daily > 0).mean()),
            "t": st.get("t"), "equity": [{"date": d, "rs": float(v)} for d, v in cum.items()],
            "exits": df["exit_reason"].value_counts().to_dict() if "exit_reason" in df else {}}


def exit_day(t: dict, hol: set) -> str:
    """The session whose P&L a trade's result belongs to: the day it is sold / bought back. Intraday rules close the
    same day; Overnight 5 sells at 9:20 next session; the weekly strangle is settled on its expiry day."""
    from backend.intraday.paper_extra import next_session

    if t.get("kind") == "overnight":
        return next_session(date.fromisoformat(t["date"]), hol).isoformat()
    if t.get("kind") == "strangle" and t.get("expiry"):
        return str(t["expiry"])[:10]
    return t["date"]


def _dir(t: dict) -> int:
    return -1 if t.get("side") == "short" else 1


def _entry_px(t: dict) -> float | None:
    e = t.get("entry") if t.get("kind") == "isell" else t.get("price_at_signal")
    return float(e) if e else None


def quote_needs(trades: list[dict], day: str) -> tuple[list[str], list[str]]:
    """Stock symbols and contract tokens whose quotes value the open trades and the carried trades closed on `day`."""
    stocks, neos = set(), set()
    for t in trades:
        if not (t["status"] == "open" or (t["status"] == "closed" and t.get("exit_day") == day and t["date"] < day)):
            continue
        if t.get("kind") in ("strangle", "isell"):
            neos |= {leg.get("neo") for leg in (t.get("legs") or {}).values() if leg.get("neo")}
        elif t.get("kind") == "option":
            if t.get("neo"):
                neos.add(t["neo"])
        else:
            stocks.add(t["symbol"])
    return sorted(stocks), sorted(neos)


def _mark(t: dict, sq: dict, cq: dict) -> tuple[float | None, float | None]:
    """(current price, previous session close) of a trade's instrument; legs of a strangle are summed."""
    if t.get("kind") in ("strangle", "isell"):
        legs = [(cq.get(leg.get("neo")) or {}) for leg in (t.get("legs") or {}).values()]
        ok = len(legs) == 2
        ltp = sum(q["ltp"] for q in legs) if ok and all(q.get("ltp") is not None for q in legs) else None
        prev = sum(q["prev_close"] for q in legs) if ok and all(q.get("prev_close") is not None for q in legs) else None
        if ltp is None and t.get("kind") == "isell" and t.get("last") is not None:
            ltp = float(t["last"])
        return ltp, prev
    q = (cq.get(t.get("neo")) if t.get("kind") == "option" else sq.get(t["symbol"])) or {}
    return q.get("ltp"), q.get("prev_close")


def live_pnl(trades: list[dict], sq: dict, cq: dict, day: str) -> dict:
    """The AI's P&L the way a broker shows it, for session `day` (trades need `exit_day`, see report()).

    Per open trade: total = (price now - entry) x qty (before charges); today = total if it was opened today, else
    the move since the previous close. Per trade closed on `day`: today = its result after charges, minus the part
    already shown up to yesterday's close if it was carried overnight. A trade still open after its planned exit day
    is "stuck" (not settled yet): shown, but left out of the totals until it is settled.
    Portfolio shows booked_full (full results of trades closed on `day`, like the calendar) and since_start.open
    (open positions since entry), the way Groww / Zerodha do; 'total' (account change since yesterday) is kept for Octo.
    Today = closed today + open today. Since start = every closed result + every open total."""
    pos: dict = {}
    booked = booked_full = open_day = open_total = closed_total = 0.0
    n_booked = 0
    for t in trades:
        if t["status"] == "closed":
            closed_total += t.get("rs") or 0.0
            if t.get("exit_day") != day:
                continue
            part = t.get("rs") or 0.0
            booked_full += part
            if t["date"] < day:  # carried in: only the move after yesterday's close belongs to today
                _, prev = _mark(t, sq, cq)
                e = t.get("entry")
                if prev is not None and e:
                    part -= (prev - float(e)) * _dir(t) * int(t.get("lot") or 1)
            booked += part
            n_booked += 1
            pos[t["id"]] = {"today": round(part, 2), "total": round(t.get("rs") or 0.0, 2), "closed": True}
            continue
        if t["status"] != "open":
            continue
        ltp, prev = _mark(t, sq, cq)
        if t.get("hit") and t.get("kind") == "future":
            ltp = float(t["hit"]["price"])  # the stop / target already filled at this price
        e, lot, dr = _entry_px(t), int(t.get("lot") or 1), _dir(t)
        total = (ltp - e) * dr * lot if ltp is not None and e else None
        carried = t["date"] < day
        today = ((ltp - prev) * dr * lot if ltp is not None and prev is not None else None) if carried else total
        stuck = (t.get("exit_day") or t["date"]) < day
        pos[t["id"]] = {"ltp": ltp, "prev": prev, "total": None if total is None else round(total, 2),
                        "today": None if today is None else round(today, 2), "carried": carried, "stuck": stuck}
        if not stuck:
            open_day += today or 0.0
            open_total += total or 0.0
    return {"day": day, "positions": pos,
            "today": {"booked": round(booked, 2), "open": round(open_day, 2), "total": round(booked + open_day, 2), "closed_trades": n_booked,
                      "booked_full": round(booked_full, 2)},
            "since_start": {"booked": round(closed_total, 2), "open": round(open_total, 2), "total": round(closed_total + open_total, 2)},
            "stuck": sum(1 for p in pos.values() if p.get("stuck"))}


def report(root: str | Path, state: str | Path) -> dict:
    from backend.intraday.paper_extra import holidays

    root, state = Path(root), Path(state)
    book = load_book(root)
    hol = holidays(root)
    trades = sorted((dict(t, exit_day=exit_day(t, hol)) for t in book["trades"]), key=lambda t: (t["date"], t.get("time", ""), t["rule"]), reverse=True)
    closed = [t for t in trades if t["status"] == "closed"]
    by_rule = {r: _stats([t for t in closed if t["rule"] == r]) for r in ("exam_rule", "top8", "option", "overnight", "strangle", "intraday_sell")}
    by_rule["top8"]["ranks"] = [{"ranks": f"{a}-{b}", **{k: v for k, v in _stats([t for t in closed if t["rule"] == "top8" and a <= (t.get("rank") or 99) <= b]).items() if k != "equity"}}
                                for a, b in RANK_GROUPS]
    srep = json.loads((state / "fo_strategy.json").read_text(encoding="utf-8")) if (state / "fo_strategy.json").exists() else {}
    ch = (srep.get("variants") or {}).get(srep.get("chosen") or "", {})
    ex = by_rule["exam_rule"]
    live_ok = ex.get("trades", 0) >= LIVE_GATE_TRADES and (ex.get("mean_net") or -1) > 0 and (ex.get("t") or 0) > 2
    last_day = trades[0]["date"] if trades else None
    return {"trades": trades[:300], "by_rule": by_rule, "last_day": last_day,
            "today": [t for t in trades if t["date"] == last_day],
            "exam": {"chosen": srep.get("chosen"), "validation": ch.get("validation"), "test": ch.get("test"),
                     "periods": srep.get("periods"), "gate_open": (srep.get("gate") or {}).get("open")},
            "live_gate": {"open": bool(live_ok and (srep.get("gate") or {}).get("open")), "needs_trades": LIVE_GATE_TRADES,
                          "live_ok": live_ok},
            "generated": datetime.now().isoformat(timespec="seconds")}


def summary_line(rep: dict) -> str:
    today = [t for t in rep["today"] if t["status"] == "closed"]
    if not today:
        return "No paper trades settled today."
    rs = sum(t["rs"] for t in today)
    wins = sum(t["net"] > 0 for t in today)
    return f"Paper trading {rep['last_day']}: {len(today)} trades, {wins} won, {'+' if rs >= 0 else '-'}Rs {abs(rs):,.0f} after costs"

