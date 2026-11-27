"""Honest intraday strategy tester on 5-minute candles.

Rules (same spirit as the swing research):
- A signal uses only candles that have closed; entry is the NEXT candle's open (no look-ahead).
- Stop / target are checked candle by candle; if both are touched in the same candle the STOP is assumed
  (conservative). A gap through the stop exits at that candle's open.
- Every open position is squared off at 15:15 (close of the 15:10 candle), like broker MIS auto square-off.
- Costs: Indian intraday equity charges on a Rs 1,00,000 position plus slippage (see COSTS).
- Dates are split in time: first 2/3 = testing years (in-sample), last 1/3 = recent unseen period (out-of-sample).
- Each strategy is compared with RANDOM entries on the same stock, same day, same direction (baseline),
  t-stats are clustered by date, and Benjamini-Hochberg FDR corrects for testing many strategies.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

import numpy as np
import pandas as pd

from backend.backtesting.stats import benjamini_hochberg, date_clustered_tstat

POSITION = 100_000.0  # Rs per trade, used to turn flat brokerage into a percentage


@dataclass(frozen=True)
class Costs:
    brokerage_pct: float = 0.0003      # 0.03% per order ...
    brokerage_cap: float = 20.0        # ... capped at Rs 20 (typical discount broker intraday)
    stt_sell: float = 0.00025          # STT 0.025% on the sell side (intraday equity)
    exchange: float = 0.0000297        # NSE transaction charge, both sides
    sebi: float = 0.000001             # SEBI fee, both sides
    stamp_buy: float = 0.00003         # stamp duty 0.003% on the buy side
    gst: float = 0.18                  # GST on brokerage + exchange + SEBI
    slippage: float = 0.0003           # 0.03% per side (liquid large caps, 5-min open)

    def round_trip(self, position: float = POSITION) -> float:
        brk = min(self.brokerage_cap, self.brokerage_pct * position) / position
        per_side_fees = brk + self.exchange + self.sebi
        return 2 * per_side_fees * (1 + self.gst) + self.stt_sell + self.stamp_buy + 2 * self.slippage

    def breakdown(self, position: float = POSITION) -> dict[str, float]:
        brk = min(self.brokerage_cap, self.brokerage_pct * position)
        return {"brokerage": 2 * brk, "stt": self.stt_sell * position, "exchange_sebi": 2 * (self.exchange + self.sebi) * position,
                "stamp": self.stamp_buy * position, "gst": self.gst * (2 * brk + 2 * (self.exchange + self.sebi) * position),
                "slippage": 2 * self.slippage * position, "total": self.round_trip(position) * position}


@dataclass
class Day:
    sym: str
    date: pd.Timestamp
    hm: np.ndarray
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray  # noqa: E741
    c: np.ndarray
    v: np.ndarray
    vwap: np.ndarray
    ema9: np.ndarray
    ema21: np.ndarray
    rsi: np.ndarray
    vavg: np.ndarray
    prev_close: float
    prev_high: float
    prev_low: float
    sq: int  # index of the 15:10 candle (square-off at its close)
    extra: dict = field(default_factory=dict)


# A rule returns (side, signal_index, stop, target) or None. side: +1 long, -1 short.
Signal = tuple[int, int, float | None, float | None] | None


def _first(mask: np.ndarray, lo: int, hi: int) -> int | None:
    seg = mask[lo:hi]
    return lo + int(np.argmax(seg)) if seg.size and seg.any() else None


def _idx(d: Day, hhmm: int) -> int:
    """Index of the candle that STARTS at hh:mm (or the next one)."""
    return int(np.searchsorted(d.hm, hhmm))


def orb(minutes: int, side: int) -> Callable[[Day], Signal]:
    n = minutes // 5

    def rule(d: Day) -> Signal:
        hi, lo = d.h[:n].max(), d.l[:n].min()
        brk = d.c > hi if side > 0 else d.c < lo
        i = _first(brk, n, _idx(d, 1300))
        return None if i is None else (side, i, lo if side > 0 else hi, None)
    return rule


def vwap_cross(side: int) -> Callable[[Day], Signal]:
    def rule(d: Day) -> Signal:
        above = d.c > d.vwap
        cross = np.r_[False, above[1:] & ~above[:-1]] if side > 0 else np.r_[False, ~above[1:] & above[:-1]]
        i = _first(cross, _idx(d, 1000), _idx(d, 1430))
        if i is None:
            return None
        px = d.c[i]
        return (side, i, px * (1 - 0.005 * side), px * (1 + 0.01 * side))
    return rule


def gap_go(d: Day) -> Signal:
    gap = d.o[0] / d.prev_close - 1
    if gap > 0.01 and d.c[2] > d.o[0]:
        return (1, 2, d.l[:3].min(), None)
    return None


def gap_fade(side: int) -> Callable[[Day], Signal]:
    def rule(d: Day) -> Signal:
        gap = d.o[0] / d.prev_close - 1
        if side < 0 and gap > 0.01:
            return (-1, 2, d.h[:3].max(), d.prev_close)
        if side > 0 and gap < -0.01:
            return (1, 2, d.l[:3].min(), d.prev_close)
        return None
    return rule


def opening_drive(side: int) -> Callable[[Day], Signal]:
    def rule(d: Day) -> Signal:
        i = _idx(d, 940)
        r = d.c[i] / d.o[0] - 1
        if r * side > 0.007:
            return (side, i, d.l[:i + 1].min() if side > 0 else d.h[:i + 1].max(), None)
        return None
    return rule


def pdh_breakout(d: Day) -> Signal:
    i = _first(d.c > d.prev_high, _idx(d, 930), _idx(d, 1300))
    return None if i is None or d.o[0] > d.prev_high else (1, i, d.prev_high * 0.995, None)


def pdl_breakdown(d: Day) -> Signal:
    i = _first(d.c < d.prev_low, _idx(d, 930), _idx(d, 1300))
    return None if i is None or d.o[0] < d.prev_low else (-1, i, d.prev_low * 1.005, None)


def ema_cross(d: Day) -> Signal:
    up = d.ema9 > d.ema21
    cross = np.r_[False, up[1:] & ~up[:-1]] & (d.c > d.vwap)
    i = _first(cross, _idx(d, 945), _idx(d, 1400))
    if i is None:
        return None
    px = d.c[i]
    return (1, i, px * 0.994, px * 1.012)


def rsi_extreme(side: int) -> Callable[[Day], Signal]:
    def rule(d: Day) -> Signal:
        m = d.rsi < 25 if side > 0 else d.rsi > 75
        i = _first(m, _idx(d, 945), _idx(d, 1430))
        if i is None:
            return None
        px = d.c[i]
        return (side, i, px * (1 - 0.008 * side), px * (1 + 0.008 * side))
    return rule


def volume_breakout(d: Day) -> Signal:
    dayhigh = np.maximum.accumulate(d.h)
    m = (d.v > 3 * d.vavg) & (d.h >= dayhigh) & (d.c > d.o)
    i = _first(m, _idx(d, 930), _idx(d, 1400))
    return None if i is None else (1, i, d.l[i], None)


def late_momentum(d: Day) -> Signal:
    i = _idx(d, 1425)
    if i >= d.sq:
        return None
    if d.c[i] / d.prev_close - 1 > 0.01 and d.c[i] > d.vwap[i]:
        return (1, i, d.l[i:i + 1].min() * 0.995, None)
    return None


def market_tailwind(d: Day) -> Signal:
    """Buy the stock at 9:45 when NIFTY's first 30 minutes are strong (>+0.4%) and the stock is above VWAP."""
    nr = d.extra.get("nifty_30m")
    i = _idx(d, 940)
    if nr is not None and nr > 0.004 and d.c[i] > d.vwap[i]:
        return (1, i, d.l[:i + 1].min(), None)
    return None


STRATEGIES: list[tuple[str, str, str, Callable[[Day], Signal]]] = [
    ("orb15_long", "Opening range breakout (15 min), buy", "Buy when price closes above the 9:15-9:30 high; stop at that range's low.", orb(15, 1)),
    ("orb15_short", "Opening range breakdown (15 min), sell", "Short when price closes below the 9:15-9:30 low; stop at that range's high.", orb(15, -1)),
    ("orb30_long", "Opening range breakout (30 min), buy", "Buy when price closes above the 9:15-9:45 high.", orb(30, 1)),
    ("orb30_short", "Opening range breakdown (30 min), sell", "Short when price closes below the 9:15-9:45 low.", orb(30, -1)),
    ("vwap_reclaim", "VWAP reclaim, buy", "After 10:00, buy when price crosses above VWAP; stop 0.5%, target 1%.", vwap_cross(1)),
    ("vwap_reject", "VWAP rejection, sell", "After 10:00, short when price crosses below VWAP; stop 0.5%, target 1%.", vwap_cross(-1)),
    ("gap_and_go", "Gap-up and go", "Stock opens >1% above yesterday's close and the first 15 min are green: buy.", gap_go),
    ("gap_up_fade", "Gap-up fade, sell", "Stock opens >1% up: short at 9:30, target yesterday's close.", gap_fade(-1)),
    ("gap_down_fade", "Gap-down fade, buy", "Stock opens >1% down: buy at 9:30, target yesterday's close.", gap_fade(1)),
    ("drive_long", "Strong opening drive, buy", "Up more than 0.7% by 9:45: buy and hold to 15:15.", opening_drive(1)),
    ("drive_short", "Weak opening drive, sell", "Down more than 0.7% by 9:45: short and hold to 15:15.", opening_drive(-1)),
    ("pdh_break", "Previous day high breakout", "Buy when price closes above yesterday's high (didn't gap above it).", pdh_breakout),
    ("pdl_break", "Previous day low breakdown", "Short when price closes below yesterday's low.", pdl_breakdown),
    ("ema_9_21", "EMA 9/21 crossover above VWAP", "5-min EMA 9 crosses above EMA 21 while above VWAP; stop 0.6%, target 1.2%.", ema_cross),
    ("rsi_oversold", "RSI(14) below 25, buy the dip", "5-min RSI under 25: buy; stop and target 0.8%.", rsi_extreme(1)),
    ("rsi_overbought", "RSI(14) above 75, sell the spike", "5-min RSI over 75: short; stop and target 0.8%.", rsi_extreme(-1)),
    ("volume_breakout", "Volume spike to day high", "A green 5-min candle with 3x normal volume makes a new day high: buy.", volume_breakout),
    ("late_momentum", "Last-hour momentum", "At 14:30 the stock is up >1% and above VWAP: buy into the close.", late_momentum),
    ("nifty_tailwind", "Nifty tailwind at open", "NIFTY up >0.4% in the first 30 min and the stock above VWAP: buy at 9:45.", market_tailwind),
]


def _rsi(c: pd.Series, n: int = 14) -> pd.Series:
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def make_days(sym: str, df: pd.DataFrame, nifty_30m: dict | None = None, min_bars: int = 60) -> list[Day]:
    df = df.sort_values("t").reset_index(drop=True)
    df["date"] = df["t"].dt.normalize()
    df["hm"] = df["t"].dt.hour * 100 + df["t"].dt.minute
    tp = (df["high"] + df["low"] + df["close"]) / 3
    vol = df["volume"].fillna(0).clip(lower=0)
    g = df.groupby("date", sort=True)
    pv, cv = (tp * vol).groupby(df["date"]).cumsum(), vol.groupby(df["date"]).cumsum()
    df["vwap"] = np.where(cv > 0, pv / cv.replace(0, np.nan), tp.groupby(df["date"]).transform(lambda s: s.expanding().mean()))
    df["ema9"] = df["close"].ewm(span=9, adjust=False).mean()
    df["ema21"] = df["close"].ewm(span=21, adjust=False).mean()
    df["rsi"] = _rsi(df["close"]).fillna(50)
    df["vavg"] = vol.shift(1).rolling(20, min_periods=5).mean().fillna(np.inf)
    daily = g.agg(close=("close", "last"), high=("high", "max"), low=("low", "min"), n=("close", "size"))
    out: list[Day] = []
    prev = None
    for dt, part in g:
        row = daily.loc[dt]
        if prev is not None and row["n"] >= min_bars and part["hm"].iloc[0] == 915:
            hm = part["hm"].to_numpy()
            sq = int(np.searchsorted(hm, 1510))
            if sq < len(hm) and hm[sq] == 1510:
                out.append(Day(sym, dt, hm, part["open"].to_numpy(float), part["high"].to_numpy(float), part["low"].to_numpy(float),
                               part["close"].to_numpy(float), vol.loc[part.index].to_numpy(float), part["vwap"].to_numpy(float),
                               part["ema9"].to_numpy(float), part["ema21"].to_numpy(float), part["rsi"].to_numpy(float),
                               part["vavg"].to_numpy(float), float(prev["close"]), float(prev["high"]), float(prev["low"]), sq,
                               {"nifty_30m": (nifty_30m or {}).get(dt)}))
        prev = row
    return out


def simulate(d: Day, side: int, entry_i: int, stop: float | None, target: float | None) -> tuple[float, int, str] | None:
    """Gross return, exit index and reason for a trade entered at the open of candle entry_i."""
    if entry_i > d.sq:
        return None
    px = d.o[entry_i]
    sl = slice(entry_i, d.sq + 1)
    lo, hi, op = d.l[sl], d.h[sl], d.o[sl]
    n = d.sq + 1 - entry_i
    if side > 0:
        s_hit = lo <= stop if stop is not None else np.zeros(n, bool)
        t_hit = hi >= target if target is not None else np.zeros(n, bool)
    else:
        s_hit = hi >= stop if stop is not None else np.zeros(n, bool)
        t_hit = lo <= target if target is not None else np.zeros(n, bool)
    js = int(np.argmax(s_hit)) if s_hit.any() else n
    jt = int(np.argmax(t_hit)) if t_hit.any() else n
    if js < n and js <= jt:  # stop first (also when both in the same candle)
        exit_px = min(stop, op[js]) if side > 0 else max(stop, op[js])
        j, why = js, "stop"
    elif jt < n:
        exit_px = max(target, op[jt]) if side > 0 else min(target, op[jt])
        j, why = jt, "target"
    else:
        exit_px, j, why = d.c[d.sq], n - 1, "15:15 square-off"
    return side * (exit_px / px - 1), entry_i + j, why


def run_days(days: list[Day], costs: Costs = Costs(), seed: int = 7) -> pd.DataFrame:
    """One row per trade (at most one trade per strategy per stock per day), with a random-entry twin."""
    rng = np.random.default_rng(seed)
    rt = costs.round_trip()
    rows = []
    for d in days:
        for sid, _, _, rule in STRATEGIES:
            sig = rule(d)
            if sig is None:
                continue
            side, i, stop, target = sig
            # if the next open is already past the stop, simulate() exits at that open (honest small loss)
            res = simulate(d, side, i + 1, stop, target)
            if res is None:
                continue
            gross, j, why = res
            ri = int(rng.integers(3, max(4, d.sq - 6)))  # random entry between ~9:30 and ~14:40, same side, held to 15:15
            base = side * (d.c[d.sq] / d.o[ri] - 1)
            rows.append((sid, d.sym, d.date, side, int(d.hm[i + 1]), int(d.hm[j]), why, gross, gross - rt, base - rt))
    return pd.DataFrame(rows, columns=["strategy", "symbol", "date", "side", "entry_hm", "exit_hm", "exit_reason",
                                       "gross", "net", "baseline_net"])


def _summ(t: pd.DataFrame) -> dict:
    if t.empty:
        return {"trades": 0}
    st = date_clustered_tstat(t["net"], t["date"])
    wins, losses = t.loc[t["net"] > 0, "net"].sum(), -t.loc[t["net"] < 0, "net"].sum()
    return {"trades": int(len(t)), "days": int(t["date"].nunique()), "win_rate": float((t["net"] > 0).mean()),
            "mean_net": float(t["net"].mean()), "mean_gross": float(t["gross"].mean()), "median_net": float(t["net"].median()),
            "baseline_net": float(t["baseline_net"].mean()), "excess_vs_random": float(t["net"].mean() - t["baseline_net"].mean()),
            "profit_factor": float(wins / losses) if losses > 0 else None, "t": st["t"], "p": st["p_one_sided"],
            "rs_per_trade": float(t["net"].mean() * POSITION),
            "exit_reasons": {k: int(v) for k, v in t["exit_reason"].value_counts().items()}}


def evaluate(trades: pd.DataFrame, costs: Costs = Costs(), oos_frac: float = 1 / 3) -> dict:
    dates = np.sort(trades["date"].unique()) if len(trades) else np.array([])
    split = pd.Timestamp(dates[int(len(dates) * (1 - oos_frac))]) if len(dates) else None
    results = []
    for sid, name, desc, _ in STRATEGIES:
        t = trades[trades["strategy"] == sid]
        is_t, oos_t = (t[t["date"] < split], t[t["date"] >= split]) if split is not None else (t, t.iloc[0:0])
        daily = t.groupby("date")["net"].mean().sort_index()
        curve = daily.cumsum()
        step = max(1, len(curve) // 150)
        results.append({"id": sid, "name": name, "description": desc, "side": "buy" if t["side"].mean() > 0 else "sell" if len(t) else None,
                        "in_sample": _summ(is_t), "out_of_sample": _summ(oos_t),
                        "curve": [[str(d.date()), float(v)] for d, v in curve.iloc[::step].items()]})
    qs = benjamini_hochberg([r["in_sample"].get("p") for r in results])
    for r, q in zip(results, qs):
        r["in_sample"]["q"] = q
        r["verdict"], r["why"] = verdict(r)
    results.sort(key=lambda r: -(r["out_of_sample"].get("mean_net") or -9))
    return {"split_date": str(split.date()) if split is not None else None,
            "first_date": str(pd.Timestamp(dates[0]).date()) if len(dates) else None,
            "last_date": str(pd.Timestamp(dates[-1]).date()) if len(dates) else None,
            "symbols": sorted(trades["symbol"].unique().tolist()) if len(trades) else [],
            "costs": {"round_trip_pct": costs.round_trip(), "per_trade_rs": costs.breakdown(), "position_rs": POSITION},
            "counts": {v: sum(r["verdict"] == v for r in results) for v in ("validated", "promising", "no_edge", "negative", "insufficient_data")},
            "results": results}


def verdict(r: dict) -> tuple[str, str]:
    i, o = r["in_sample"], r["out_of_sample"]
    if i.get("trades", 0) < 30 or o.get("trades", 0) < 20:
        return "insufficient_data", "Too few trades to judge."
    im, om, ox = i["mean_net"], o["mean_net"], o["excess_vs_random"]
    if im <= 0 and om <= 0:
        return "negative", f"Lost money after costs in both periods ({im * 100:+.2f}% and {om * 100:+.2f}% per trade)."
    if (i.get("q") or 1) < 0.10 and om > 0 and (o.get("p") or 1) < 0.10 and ox > 0:
        return "validated", "Made money in the testing years AND the recent unseen period, and beat random entries."
    if im > 0 and om > 0 and ox > 0:
        return "promising", "Positive in both periods but not statistically strong enough to trust yet."
    if om <= 0:
        return "no_edge", f"Didn't hold up on the recent unseen period ({om * 100:+.2f}% per trade after costs)."
    return "no_edge", "Recent gain looks like luck: it was weak in the testing years or no better than random entries."


def run(data: dict[str, pd.DataFrame], costs: Costs = Costs()) -> tuple[pd.DataFrame, dict]:
    nifty = data.get("NIFTY")
    n30: dict = {}
    if nifty is not None and len(nifty):
        nd = nifty.assign(date=nifty["t"].dt.normalize(), hm=nifty["t"].dt.hour * 100 + nifty["t"].dt.minute)
        for dt, p in nd.groupby("date"):
            p = p.sort_values("t")
            k = p[p["hm"] == 940]
            if len(k) and p["hm"].iloc[0] == 915:
                n30[dt] = float(k["close"].iloc[0] / p["open"].iloc[0] - 1)
    days: list[Day] = []
    for sym, df in data.items():
        if sym == "NIFTY" or df.empty:
            continue
        days += make_days(sym, df, n30)
    trades = run_days(days, costs)
    return trades, evaluate(trades, costs)
