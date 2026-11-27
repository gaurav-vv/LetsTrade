"""Time Machine: honest odds for a trade plan (entry, stop loss, target) for the rest of today's session.

Idea from github.com/Jakeschincariol/day-trader-skill, rebuilt for NSE:
1. Replay: 10,000 simulated rests-of-day. Each 5-min candle is drawn from the SAME time of day on one of the
   instrument's last 59 sessions (open gap, high, low, close relative to its open), chained from the entry price.
2. History: the same plan (same % stop / target) re-run on each of those 59 real sessions, entered at the same time.
Result: chance the target is hit first, the stop is hit first, or neither by 15:15 (if one candle touches both,
the stop counts). Options: the underlying's simulated candles are repriced with Black-Scholes at the option's own
IV (held constant) with time decay. Calibration: scripts/server/study_tm.py.
It measures risk, not direction: it is not a prediction.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

LOOKBACK = 59
# Calibration (scripts/server/study_tm.py, 2,500 random plans on the unseen months Jan-Oct 2026): below 20% the raw
# replay was right (3%->5%, 15%->18%); above it the real rate was lower (45%->36-37%, 54%->39-46%). Same correction
# for target-first and stop-first: p -> 0.2 + 0.7 x (p - 0.2) above 20%.
CAL_KNEE, CAL_SLOPE = 0.20, 0.70
N_PATHS = 10_000
LAST_HM = 1510          # the 15:10 candle; its close = the 15:15 exit
SEED = 19


def _hm(t: pd.Series) -> np.ndarray:
    return (t.dt.hour * 100 + t.dt.minute).to_numpy()


def _slots(start_hm: int) -> list[int]:
    out, m = [], (start_hm // 100) * 60 + start_hm % 100
    while (m // 60) * 100 + m % 60 <= LAST_HM:
        out.append((m // 60) * 100 + m % 60)
        m += 5
    return out


def next_slot(now: datetime) -> int:
    """Start of the first candle that has not started yet (9:15 before the open / after 15:10 means tomorrow)."""
    m = now.hour * 60 + now.minute
    if m < 9 * 60 + 15 or m >= 15 * 60 + 10:
        return 915
    m = (m // 5 + 1) * 5
    return (m // 60) * 100 + m % 60


def pool(candles: pd.DataFrame, before: date, lookback: int = LOOKBACK) -> tuple[dict[int, np.ndarray], list[date]]:
    """hm -> array (sessions, 4) of (open/prev close, high/open, low/open, close/open) from the last `lookback` full
    sessions strictly before `before`."""
    d = candles.sort_values("t")
    day = d["t"].dt.date.to_numpy()
    keep_days = sorted({x for x in day if x < before})[-lookback:]
    d = d[np.isin(day, keep_days)]
    if d.empty:
        return {}, []
    o, h, lo, c = (d[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    pc = np.r_[np.nan, c[:-1]]
    rows = np.column_stack([o / pc, h / o, lo / o, c / o])
    hm = _hm(d["t"])
    out = {}
    for k in np.unique(hm):
        r = rows[(hm == k) & np.isfinite(rows).all(axis=1)]
        r = r[(r[:, 0] > 0.7) & (r[:, 0] < 1.3)]  # drops splits / bad prints
        if len(r):
            out[int(k)] = r
    return out, keep_days


def simulate(pl: dict[int, np.ndarray], start_hm: int, entry: float, n: int = N_PATHS, seed: int = SEED):
    """Simulated candles from start_hm to 15:10: arrays (n, slots) of open, high, low, close."""
    rng = np.random.default_rng(seed)
    slots = [s for s in _slots(start_hm) if s in pl]
    if not slots:
        return None
    O, H, L, C = (np.empty((n, len(slots))) for _ in range(4))
    px = np.full(n, float(entry))
    for j, s in enumerate(slots):
        r = pl[s][rng.integers(0, len(pl[s]), n)]
        o = px * (r[:, 0] if j else 1.0)  # first candle opens at the entry price
        O[:, j], H[:, j], L[:, j], C[:, j] = o, o * r[:, 1], o * r[:, 2], o * r[:, 3]
        px = C[:, j]
    return slots, O, H, L, C


def _first_hits(lo: np.ndarray, hi: np.ndarray, op: np.ndarray, long: bool, stop: float | None, target: float | None):
    """Index of the first candle that hits the stop / target (inf if never). lo/hi/op: instrument price per candle."""
    inf = np.full(lo.shape[0], np.inf)
    js = jt = inf
    if stop:
        m = (lo <= stop) if long else (hi >= stop)
        js = np.where(m.any(axis=1), m.argmax(axis=1), np.inf)
    if target:
        m = (hi >= target) if long else (lo <= target)
        jt = np.where(m.any(axis=1), m.argmax(axis=1), np.inf)
    return js, jt


def _summ(js, jt, end, entry, long, stop, target, op) -> dict:
    n = len(end)
    st = np.isfinite(js) & (js <= jt)          # stop first (ties -> stop)
    tg = np.isfinite(jt) & ~st
    nei = ~st & ~tg
    sgn = 1 if long else -1
    exit_px = end.copy()
    if stop:
        # gapped through the stop -> filled at that candle's open
        g = op[np.arange(n), np.where(st, js, 0).astype(int)]
        fill = np.where((g < stop) if long else (g > stop), g, stop)
        exit_px = np.where(st, fill, exit_px)
    if target:
        exit_px = np.where(tg, target, exit_px)
    pnl = (exit_px - entry) * sgn
    return {"target_first": float(tg.mean()), "stop_first": float(st.mean()), "neither": float(nei.mean()),
            "avg_pnl_per_unit": float(pnl.mean()), "paths": int(n),
            "end_p10": float(np.quantile(end, 0.10)), "end_p50": float(np.quantile(end, 0.50)), "end_p90": float(np.quantile(end, 0.90))}


def calibrate(o: dict) -> dict:
    """Apply the tested correction to target-first / stop-first; neither = the rest. Keeps the raw values."""
    adj = lambda p: p if p <= CAL_KNEE else CAL_KNEE + CAL_SLOPE * (p - CAL_KNEE)  # noqa: E731
    t, s = adj(o["target_first"]), adj(o["stop_first"])
    return o | {"raw": {k: o[k] for k in ("target_first", "stop_first", "neither")}, "target_first": t, "stop_first": s,
                "neither": max(0.0, 1 - t - s), "calibrated": True}


def history(candles: pd.DataFrame, days: list[date], start_hm: int, long: bool, stop_pct: float | None, tgt_pct: float | None) -> dict:
    """Same plan on each real past session (entry = that session's open of the start_hm candle)."""
    d = candles.sort_values("t")
    day = d["t"].dt.date.to_numpy()
    hm = _hm(d["t"])
    res = {"days": 0, "target": 0, "stop": 0, "neither": 0}
    for x in days:
        m = (day == x) & (hm >= start_hm) & (hm <= LAST_HM)
        if m.sum() < 2:
            continue
        o, h, lo = d["open"].to_numpy(float)[m], d["high"].to_numpy(float)[m], d["low"].to_numpy(float)[m]
        e = o[0]
        stop = e * (1 - stop_pct if long else 1 + stop_pct) if stop_pct else None
        tgt = e * (1 + tgt_pct if long else 1 - tgt_pct) if tgt_pct else None
        js, jt = _first_hits(lo[None, :], h[None, :], o[None, :], long, stop, tgt)
        res["days"] += 1
        if np.isfinite(js[0]) and js[0] <= jt[0]:
            res["stop"] += 1
        elif np.isfinite(jt[0]):
            res["target"] += 1
        else:
            res["neither"] += 1
    return res


def odds(candles: pd.DataFrame, now: datetime, side: str, entry: float, stop: float | None, target: float | None,
         n: int = N_PATHS) -> dict:
    """Stock / futures plan. side: BUY (long) or SELL (short)."""
    long = side == "BUY"
    start = next_slot(now)
    # after 15:10 the plan is for the next session, so today is part of the history
    before = now.date() + timedelta(days=1) if now.hour * 60 + now.minute >= 15 * 60 + 10 else now.date()
    pl, days = pool(candles, before)
    sim = simulate(pl, start, entry, n)
    if sim is None or len(days) < 20:
        return {"available": False, "reason": "not enough 5-minute history for this instrument"}
    slots, O, H, L, C = sim
    js, jt = _first_hits(L, H, O, long, stop, target)
    out = calibrate(_summ(js, jt, C[:, -1], entry, long, stop, target, O))
    sp = abs(entry - stop) / entry if stop else None
    tp = abs(target - entry) / entry if target else None
    out["history"] = history(candles, days, start, long, sp, tp)
    out |= {"available": True, "from": f"{start // 100}:{start % 100:02d}", "sessions": len(days)}
    return out


def odds_option(under: pd.DataFrame, now: datetime, side: str, kind: str, strike: float, premium: float, under_px: float,
                sessions_after: int, stop: float | None, target: float | None, n: int = N_PATHS) -> dict:
    """Option plan: simulate the underlying, reprice the option at its own IV (constant) with time decay."""
    from backend.intraday import options as opt

    long = side == "BUY"
    start = next_slot(now)
    if start == 915 and now.hour >= 15:
        return {"available": False, "reason": "after 15:10 the option odds are shown for the live session only"}
    pl, days = pool(under, now.date())
    sim = simulate(pl, start, under_px, n)
    if sim is None or len(days) < 20:
        return {"available": False, "reason": "not enough 5-minute history for the underlying"}
    slots, O, H, L, C = sim
    m0 = (start // 100) * 60 + start % 100
    T0 = (sessions_after + max(15 * 60 + 30 - m0, 1) / 375) / 252
    iv = opt.implied_vol(premium, under_px, strike, T0, kind)
    if not iv:
        return {"available": False, "reason": "could not read this option's IV from its price"}
    T = np.array([max(T0 - 5 * (j + 1) / 375 / 252, 1e-6) for j in range(len(slots))])[None, :]
    pH, pL, pC, pO = (opt.bs(x, strike, T, iv, kind) for x in (H, L, C, O))
    hi, lo = np.maximum(pH, pL), np.minimum(pH, pL)
    js, jt = _first_hits(lo, hi, pO, long, stop, target)
    out = calibrate(_summ(js, jt, pC[:, -1], premium, long, stop, target, pO))
    out |= {"available": True, "from": f"{start // 100}:{start % 100:02d}", "sessions": len(days), "iv": float(iv),
            "note": "IV held constant (real IV can jump on news)"}
    return out


def suggest(o: dict, entry: float, long: bool, rr: float = 2.0) -> dict | None:
    """A plan from the replay: stop at the 10th (long) / 90th (short) percentile of the 15:15 price, target rr x risk."""
    if not o.get("available"):
        return None
    stop = o["end_p10"] if long else o["end_p90"]
    risk = abs(entry - stop)
    if not risk or risk / entry < 0.001:
        return None
    tgt = entry + rr * risk if long else entry - rr * risk
    return {"stop": round(stop, 2), "target": round(max(tgt, 0.05), 2), "rr": rr}


def sessions_after(today: date, expiry: str | None) -> int:
    if not expiry:
        return 0
    """Trading days after `today` up to and including the expiry (weekdays; NSE holidays not removed)."""
    try:
        return max(0, int(np.busday_count(today + timedelta(days=1), date.fromisoformat(expiry[:10]) + timedelta(days=1))))
    except ValueError:
        return 0
