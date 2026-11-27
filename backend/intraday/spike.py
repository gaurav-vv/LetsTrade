"""Live "spike chance": probability that the ATM NIFTY / BANKNIFTY call (or put) premium jumps +20% within 20 minutes.

Model and test: scripts/server/study_spike.py ("live-light" features: index 5-min candles of NIFTY + BANKNIFTY,
previous evening's ATM IV, VIX, time, days to expiry). On unseen months the chance ranked moments well (AUC 0.71-0.89;
top 2% of scores: 37-51% real spikes vs 3-13% normally) but its highest values were about 25% too high, and BUYING
on it lost money (spikes come with big swings both ways). Shown as information, never as a buy signal.
Model files: data/state/spike_{KEY}_{long|short}.pkl.
"""

from __future__ import annotations

import pickle
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

KEYS = ("NIFTY", "BANKNIFTY")
OVERCONFIDENCE = 0.75  # exam: top bins came true ~25% less often than predicted -> shrink the excess over normal
_cache: dict = {}


def bars(df: pd.DataFrame) -> pd.DataFrame:
    d = df.sort_values("t").reset_index(drop=True)[["t", "open", "high", "low", "close"]].copy()
    d["date"] = d["t"].dt.normalize()
    d["hm"] = d["t"].dt.hour * 100 + d["t"].dt.minute
    return d[(d["hm"] >= 915) & (d["hm"] <= 1525)].reset_index(drop=True)


def feats(d: pd.DataFrame, p: str) -> pd.DataFrame:
    """Same definitions as scripts/server/study_scalp.py (the models were trained on these)."""
    g = d.groupby("date", sort=False)
    c = d["close"]
    f = pd.DataFrame(index=d.index)
    for n, k in ((1, "r5"), (3, "r15"), (6, "r30"), (12, "r60")):
        f[p + k] = c / g["close"].shift(n) - 1
    day_open = g["open"].transform("first")
    f[p + "ret_open"] = c / day_open - 1
    prev_close = g["close"].last().shift(1)
    f[p + "gap"] = day_open / d["date"].map(prev_close) - 1
    tp = (d["high"] + d["low"] + c) / 3
    twap = tp.groupby(d["date"]).cumsum() / g.cumcount().add(1)
    f[p + "dist_twap"] = c / twap - 1
    hi, lo = g["high"].cummax(), g["low"].cummin()
    f[p + "range_pos"] = (c - lo) / (hi - lo).replace(0, np.nan)
    f[p + "dist_hi"], f[p + "dist_lo"] = c / hi - 1, c / lo - 1
    orh = d["high"].where(d["hm"] < 930).groupby(d["date"]).transform("max")
    orl = d["low"].where(d["hm"] < 930).groupby(d["date"]).transform("min")
    f[p + "orb_pos"] = ((c - orl) / (orh - orl).replace(0, np.nan)).where(d["hm"] >= 930)
    r1 = np.log(c).diff().where(d["date"] == d["date"].shift(1))
    sig = r1.rolling(150, min_periods=60).std().shift(1)
    f[p + "sig5"] = sig
    f[p + "z5"] = f[p + "r5"] / sig
    f[p + "z15"] = f[p + "r15"] / (sig * np.sqrt(3))
    f[p + "z60"] = f[p + "r60"] / (sig * np.sqrt(12))
    dd = c.diff()
    up = dd.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    dn = (-dd.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    f[p + "rsi"] = 100 - 100 / (1 + up / dn.replace(0, np.nan))
    f[p + "body"] = (c - d["open"]) / (d["high"] - d["low"]).replace(0, np.nan)
    f[p + "bar_range_z"] = (d["high"] / d["low"] - 1) / sig
    f[p + "above_twap_prev"] = (c.shift(1) > twap.shift(1)).astype(float).where(d["date"] == d["date"].shift(1))
    return f


def models(state: str | Path, key: str) -> dict | None:
    out = {}
    for lab in ("long", "short"):
        p = Path(state) / f"spike_{key}_{lab}.pkl"
        if not p.exists():
            return None
        ck = (str(p), p.stat().st_mtime)
        if ck not in _cache:
            _cache[ck] = pickle.loads(p.read_bytes())  # noqa: S301 - our own file
        out[lab] = _cache[ck]
    return out


def feature_row(candles: dict[str, pd.DataFrame], key: str, iv_prev: float, vix_prev: float, vix_chg: float,
                sessions_after: int) -> pd.DataFrame:
    """Features of the LAST candle in `candles[key]` (only closed candles must be passed)."""
    d = bars(candles[key])
    f = feats(d, "")
    other = "BANKNIFTY" if key == "NIFTY" else "NIFTY"
    od = bars(candles[other])
    of = feats(od, "o_")[["o_r5", "o_r15", "o_ret_open", "o_z5", "o_z15", "o_dist_twap"]]
    of["t"] = od["t"]
    X = pd.concat([d, f], axis=1).merge(of, on="t", how="left")
    X = X.iloc[[-1]].copy()
    X["rel_o_r15"] = X["o_r15"] - X["r15"]
    X["t_min"] = (X["hm"] // 100) * 60 + X["hm"] % 100 - 555
    X["dow"] = X["date"].dt.dayofweek
    X["vix_prev"], X["vix_chg_prev"], X["iv"] = vix_prev, vix_chg, iv_prev
    X["dte"] = sessions_after
    X["expiry_day"] = float(sessions_after == 0)
    return X


def score(ms: dict, X: pd.DataFrame) -> dict:
    out = {}
    for lab, m in ms.items():
        A = X.reindex(columns=m["features"]).replace([np.inf, -np.inf], np.nan).to_numpy(np.float32)
        p = float(m["calibrator"].predict(m["model"].predict_proba(A)[:, 1])[0])
        base = float(m["base_test"])
        p = base + max(p - base, 0) * OVERCONFIDENCE + min(p - base, 0)
        out["call" if lab == "long" else "put"] = {"p": round(p, 4), "normal": round(base, 4), "x": round(p / base, 2) if base else None}
    return out


def _prev_iv(key: str, root: Path, candles: pd.DataFrame) -> float | None:
    """Previous evening's ATM call IV from the latest cached NSE bhavcopy (as the model was trained)."""
    from backend.data.providers.nse_fo import eod_chain
    from backend.intraday import options as opt
    from backend.intraday.paper_extra import holidays, sessions_until

    ch = eod_chain(key)
    if not ch:
        return None
    as_of = pd.Timestamp(ch["as_of"])
    day = candles[candles["t"].dt.normalize() == as_of]
    S = float(day.sort_values("t")["close"].iloc[-1]) if len(day) else float(ch.get("spot") or 0)
    if not S:
        return None
    hol = holidays(root)
    for E in ch["expiries"][:3]:
        n = sessions_until(as_of.date(), pd.Timestamp(E).date(), hol)
        if n < 1:
            continue
        c2 = eod_chain(key, expiry=E) if E != ch["expiry"] else ch
        rows = [s for s in c2["strikes"] if s.get("ce") and s["ce"].get("ltp")]
        if not rows:
            return None
        atm = min(rows, key=lambda s: abs(s["strike"] - S))
        return opt.implied_vol(float(atm["ce"]["ltp"]), S, float(atm["strike"]), n / 252, "CE")
    return None


def live(neo, key: str, root: str | Path, state: str | Path, expiry: str) -> dict | None:
    from backend.intraday import data as idata
    from backend.intraday.paper_extra import holidays, sessions_until

    root = Path(root)
    ms = models(state, key)
    if ms is None:
        return None
    now = neo.clock().replace(tzinfo=None)
    hm = now.hour * 100 + now.minute
    if not 930 <= hm <= 1505:
        return {"available": False, "reason": "Spike chances are shown live between 9:30 and 15:05."}
    hist = idata.load_indices(root / "data/intraday/5min")
    candles = {}
    for k in KEYS:
        u = neo._underlying(k)
        t = idata.clean(neo.history(f"{u.seg}|{u.token}", "5min", now.date() - timedelta(days=7), now.date()))
        old = hist.get(k)
        if old is not None:
            old = old[old["t"] < t["t"].min()] if len(t) else old
            t = pd.concat([old.tail(75 * 12), t], ignore_index=True)
        t = t[t["t"] + timedelta(minutes=5) <= now]  # closed candles only
        candles[k] = t.drop_duplicates("t").sort_values("t").reset_index(drop=True)
    last = candles[key]["t"].iloc[-1]
    if last.date() != now.date():
        return None
    iv = _prev_iv(key, root, candles[key])
    vix = pd.read_csv(root / "data/nse/india_vix.csv", parse_dates=["trading_date"]).sort_values("trading_date")
    vix = vix[vix["trading_date"] < pd.Timestamp(now.date())]
    vp, vc = float(vix["close"].iloc[-1]), float(vix["close"].pct_change().iloc[-1])
    n_after = sessions_until(now.date(), datetime.fromisoformat(str(expiry)[:10]).date(), holidays(root))
    X = feature_row(candles, key, iv or np.nan, vp, vc, n_after)
    out = score(ms, X)
    return {"available": True, "as_of": last.strftime("%H:%M"), "horizon_min": 20, "jump_pct": 20, **out,
            "forecast": forecast(candles[key], X, state, key), "_sig": float(X["sig5"].iloc[0]) if np.isfinite(X["sig5"].iloc[0]) else None,
            "_sessions_after": n_after}


def forecast(c: pd.DataFrame, X: pd.DataFrame, state: str | Path, key: str) -> dict | None:
    """Next 5-30 min cone from the recent 5-min volatility (scripts/server/study_cone.py: the 80% band held ~79% on
    unseen months). Direction is NOT forecast: the tested models were right only 49-51% of the time."""
    p = Path(state) / f"cone_{key}.pkl"
    sig = float(X["sig5"].iloc[0]) if "sig5" in X and np.isfinite(X["sig5"].iloc[0]) else None
    if not p.exists() or not sig:
        return None
    ck = (str(p), p.stat().st_mtime)
    if ck not in _cache:
        _cache[ck] = pickle.loads(p.read_bytes())  # noqa: S301 - our own file
    m = _cache[ck]
    today = c[c["t"].dt.normalize() == c["t"].iloc[-1].normalize()].tail(24)
    S = float(today["close"].iloc[-1])
    t0 = today["t"].iloc[-1] + timedelta(minutes=5)
    cone = []
    for h in range(1, 7):
        q = m["zq"][h]
        f = [round(S * float(np.exp(z * sig * np.sqrt(h))), 2) for z in q]
        cone.append({"t": (t0 + timedelta(minutes=5 * (h - 1))).strftime("%H:%M"), "p10": f[0], "p25": f[1], "p50": f[2], "p75": f[3], "p90": f[4]})
    cov = m["coverage"][6]["80"]
    return {"past": [{"t": (t + timedelta(minutes=5)).strftime("%H:%M"), "c": round(float(v), 2)} for t, v in zip(today["t"], today["close"])],
            "spot": S, "cone": cone, "coverage80": round(cov, 3),
            "direction": "No reliable up/down signal: tested models were right only 49-51% of the time over 15-30 min."}


def premium_cone(chain: dict, fc: dict, sig: float, state: str | Path, key: str, now: datetime, sessions_after: int) -> int:
    """Adds leg["fc"] = {"15": [lo, hi], "30": [lo, hi]} (80% range of the premium) to every priced leg.
    Index cone -> option price with Black-Scholes at the leg's own IV (IV held constant). Check on the recorded live
    chain of 27 Oct 2026 (scripts/server/check_premium_cone.py): real premium inside 83-88% of ~4,000 checks."""
    from backend.intraday import options as opt

    p = Path(state) / f"cone_{key}.pkl"
    if not p.exists() or not sig or not fc:
        return 0
    ck = (str(p), p.stat().st_mtime)
    if ck not in _cache:
        _cache[ck] = pickle.loads(p.read_bytes())  # noqa: S301 - our own file
    zq = _cache[ck]["zq"]
    S = chain.get("spot") or fc["spot"]
    m = now.hour * 60 + now.minute
    T0 = (sessions_after + max(15 * 60 + 30 - m, 1) / 375) / 252
    n = 0
    for s in chain.get("strikes") or []:
        for side, kind in (("ce", "CE"), ("pe", "PE")):
            leg = s.get(side)
            if not leg or not leg.get("ltp") or leg["ltp"] < 0.5:
                continue
            iv = (leg.get("ai") or {}).get("iv") or opt.implied_vol(float(leg["ltp"]), S, s["strike"], T0, kind)
            if not iv:
                continue
            out = {}
            for h, lab in ((3, "15"), (6, "30")):
                T1 = max(T0 - 5 * h / 375 / 252, 1e-6)
                a, b = (float(opt.bs(S * np.exp(z * sig * np.sqrt(h)), s["strike"], T1, iv, kind)) for z in (zq[h][0], zq[h][4]))
                out[lab] = [round(min(a, b), 2), round(max(a, b), 2)]
            leg["fc"] = out
            n += 1
    return n
