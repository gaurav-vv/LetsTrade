"""Option-chain AI: chance that BUYING a given option now is in profit at 15:15, after option costs.

How it works
1. A direction score for the underlying (stocks: the F&O radar model; indices: a separate index model).
2. From the validation period we store, for each score decile, the distribution of the underlying's move
   to 15:15 in "volatility units"  z = move / (avg daily range * sqrt(minutes left / 375)).
3. Live: implied volatility is backed out of the option's own price (Black-Scholes), the underlying is moved
   by every z in the score's distribution, the option is re-priced at 15:15 (less time to expiry -> theta is
   included, IV assumed unchanged), and option charges + slippage are subtracted.
   Chance of profit = share of those outcomes that end above the entry price.
4. "Normal chance" = the same with the distribution of ALL moments (what you'd expect without the AI).

Honest checks (written to data/state/options_model.json)
- Calibration of P(move >= k) on the untouched test period, AI vs normal distribution.
- Simulated index ATM option buys on the test period (Black-Scholes with IV = India VIX; an approximation,
  because free historical intraday option prices don't exist).
"""

from __future__ import annotations

import math
import pickle
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import norm
from sklearn.impute import SimpleImputer
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from backend.intraday import features, model

RATE = 0.065
SQ_MIN = 15 * 60 + 15
STRIKE_STEP = {"NIFTY": 50, "BANKNIFTY": 100, "FINNIFTY": 50, "MIDCPNIFTY": 25}
IDX_KEYS = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"]
Q = (np.arange(100) + 0.5) / 100
K_GRID = [-1.0, -0.5, 0.0, 0.5, 1.0]


# ------------------------------------------------------------------ Black-Scholes
def bs(S, K, T, sigma, kind: str, r: float = RATE):
    S, K, T, sigma = (np.asarray(x, float) for x in (S, K, T, sigma))
    T = np.maximum(T, 1e-6)
    sigma = np.maximum(sigma, 1e-4)
    d1 = (np.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * np.sqrt(T))
    d2 = d1 - sigma * np.sqrt(T)
    if kind == "CE":
        return S * norm.cdf(d1) - K * np.exp(-r * T) * norm.cdf(d2)
    return K * np.exp(-r * T) * norm.cdf(-d2) - S * norm.cdf(-d1)


def implied_vol(price: float, S: float, K: float, T: float, kind: str) -> float | None:
    if not (price and S and K and T) or price <= 0:
        return None
    intrinsic = max(0.0, S - K) if kind == "CE" else max(0.0, K - S)
    if price <= intrinsic * 0.999:
        return None
    lo, hi = 0.01, 4.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if float(bs(S, K, T, mid, kind)) > price:
            hi = mid
        else:
            lo = mid
    v = (lo + hi) / 2
    return v if 0.011 < v < 3.99 else None


def option_cost(premium, lot: int, slippage: float):
    """Round-trip cost per unit for buying then selling an option (discount broker, current NSE rates)."""
    premium = np.asarray(premium, float)
    brk = 40.0 / max(lot, 1)                      # Rs 20 per order x 2
    exch = 0.0003503 * premium * 2                # NSE options transaction charge on premium
    stt = 0.001 * premium                         # STT 0.1% of premium on the sell side
    gst = 0.18 * (brk + exch)
    stamp = 0.00003 * premium
    return brk + exch + stt + gst + stamp + 2 * slippage * premium


# ------------------------------------------------------------------ move distributions
def minutes_left(hm) -> np.ndarray:
    hm = np.asarray(hm)
    return SQ_MIN - ((hm // 100) * 60 + hm % 100 + 5)


def z_of(fwd, avg_range, hm):
    return np.asarray(fwd) / (np.asarray(avg_range) * np.sqrt(minutes_left(hm) / 375.0))


def fit_dists(scores: np.ndarray, z: np.ndarray, n: int = 10) -> dict:
    ok = np.isfinite(scores) & np.isfinite(z)
    s, zz = scores[ok], np.clip(z[ok], -8, 8)
    edges = np.unique(np.quantile(s, np.linspace(0, 1, n + 1)[1:-1]))
    b = np.searchsorted(edges, s, side="right")
    dists = [np.quantile(zz[b == k], Q).tolist() if (b == k).sum() > 50 else np.quantile(zz, Q).tolist() for k in range(len(edges) + 1)]
    return {"edges": edges.tolist(), "dists": dists, "normal": np.quantile(zz, Q).tolist()}


def dist_for(d: dict, score: float | None) -> np.ndarray:
    if score is None or not np.isfinite(score):
        return np.asarray(d["normal"])
    return np.asarray(d["dists"][int(np.searchsorted(np.asarray(d["edges"]), score, side="right"))])


def calibration(d: dict, scores, z) -> dict:
    """On held-out data: predicted P(z >= k) (AI vs normal) vs what happened, for several k."""
    ok = np.isfinite(scores) & np.isfinite(z)
    scores, z = np.asarray(scores)[ok], np.asarray(z)[ok]
    E = np.asarray(d["edges"])
    D = np.asarray(d["dists"])
    b = np.searchsorted(E, scores, side="right")
    out = []
    for k in K_GRID:
        p_ai = (D[b] >= k).mean(axis=1)
        p_n = float((np.asarray(d["normal"]) >= k).mean())
        hit = (z >= k).astype(float)
        out.append({"k": k, "observed": float(hit.mean()), "ai_avg": float(p_ai.mean()), "normal": p_n,
                    "brier_ai": float(((p_ai - hit) ** 2).mean()), "brier_normal": float(((p_n - hit) ** 2).mean())})
    return {"by_k": out, "ai_better": bool(sum(r["brier_ai"] for r in out) < sum(r["brier_normal"] for r in out))}


# ------------------------------------------------------------------ index model
def index_samples(idx: dict[str, pd.DataFrame], root: str | Path = ".", label: bool = True, decision_hm=features.DECISION_HM) -> pd.DataFrame:
    root = Path(root)
    blocks = []
    for k, df in idx.items():
        if df is None or len(df) < 100:
            continue
        b = features.intraday_block(df, decision_hm, label)
        b["symbol"] = k
        blocks.append(b)
    X = pd.concat(blocks, ignore_index=True)
    X["ts"] = X["date"] + pd.to_timedelta((X["hm"] // 100) * 60 + X["hm"] % 100, unit="m")
    if "NIFTY" in idx:
        n = features.intraday_block(idx["NIFTY"], decision_hm, label=False)[["date", "hm", "ret_open", "ret_30m", "dist_vwap"]]
        n.columns = ["date", "hm", "m_nifty_ret_open", "m_nifty_ret_30m", "m_nifty_dist_vwap"]
        X = X.merge(n, on=["date", "hm"], how="left")
        X["rel_nifty_open"] = X["ret_open"] - X["m_nifty_ret_open"]
    ff = root / "data/intraday/fo_features.parquet"
    if ff.exists():
        br = pd.read_parquet(ff, columns=["date", "hm", "x_breadth", "x_above_vwap"]).groupby(["date", "hm"]).first().reset_index()
        X = X.merge(br, on=["date", "hm"], how="left")
    X["t_minutes"] = (X["hm"] // 100) * 60 + X["hm"] % 100 - 555
    X["t_dow"] = X["date"].dt.dayofweek
    X["idx_code"] = X["symbol"].map({k: i for i, k in enumerate(IDX_KEYS)}).fillna(9)
    fo, part = root / "data/nse/fo_daily.parquet", root / "data/nse/participant_oi.parquet"
    if fo.exists() and part.exists():
        _, m = features.fo_context(fo, part, root / "data/nse/india_vix.csv")
        X = features._attach_prev(X, m, None)
    if label:
        X["y"] = (X["fwd"] > 0).astype(int)
    return X.sort_values(["date", "hm", "symbol"]).reset_index(drop=True)


def train_index(X: pd.DataFrame, seed: int = 7) -> tuple[dict, dict]:
    cols = features.feature_columns(X)
    X = X.replace([np.inf, -np.inf], np.nan)
    d1, d2 = model.split_dates(X["date"])
    tr, va, te = X[X["date"] < d1], X[(X["date"] >= d1) & (X["date"] < d2)], X[X["date"] >= d2]
    m = make_pipeline(SimpleImputer(strategy="median"), StandardScaler(), LogisticRegression(max_iter=500, C=0.02))
    m.fit(tr[cols].to_numpy(np.float32), tr["y"].to_numpy())
    rv, rt = m.predict_proba(va[cols].to_numpy(np.float32))[:, 1], m.predict_proba(te[cols].to_numpy(np.float32))[:, 1]
    iso = IsotonicRegression(out_of_bounds="clip", y_min=0, y_max=1).fit(rv, va["y"].to_numpy())
    p_va, p_te = iso.predict(rv), iso.predict(rt)
    lo, hi = float(np.quantile(p_va, 0.005)), float(np.quantile(p_va, 0.995))
    p_va, p_te = np.clip(p_va, lo, hi), np.clip(p_te, lo, hi)
    bundle = {"model": m, "calibrator": iso, "features": cols, "p_lo": lo, "p_hi": hi}
    rep = {"periods": {"train": [str(tr["date"].min().date()), str(tr["date"].max().date())],
                       "validation": [str(va["date"].min().date()), str(va["date"].max().date())],
                       "test": [str(te["date"].min().date()), str(te["date"].max().date())]},
           "samples": {"train": len(tr), "validation": len(va), "test": len(te)},
           "auc_validation": float(roc_auc_score(va["y"], rv)), "auc_test": float(roc_auc_score(te["y"], rt)),
           "base_rate_test": float(te["y"].mean()),
           "hit_rate_top10_test": float(te["y"].to_numpy()[p_te >= np.quantile(p_te, 0.9)].mean()),
           "hit_rate_bottom10_test": float(te["y"].to_numpy()[p_te <= np.quantile(p_te, 0.1)].mean())}
    return bundle, rep | {"_va": (va, p_va), "_te": (te, p_te)}


def model_score(b: dict, X: pd.DataFrame) -> np.ndarray:
    A = X.reindex(columns=b["features"]).replace([np.inf, -np.inf], np.nan).to_numpy(np.float32)
    return np.clip(b["calibrator"].predict(b["model"].predict_proba(A)[:, 1]), b["p_lo"], b["p_hi"])


def simulate_index_options(te: pd.DataFrame, p: np.ndarray, slippage: float = 0.003, days_to_expiry: float = 4.0) -> dict:
    """Test period: buy the ATM call when the score is in the top 10%, the ATM put in the bottom 10%; hold to 15:15.
    Black-Scholes with IV = India VIX (approximation; trading-day time). Returns stats per strategy, in % of premium."""
    t = te.assign(score=p).dropna(subset=["entry", "exit", "m_vix"])
    hi, lo = np.quantile(t["score"], 0.9), np.quantile(t["score"], 0.1)
    out = {}
    for name, kind, mask in [("call_top10", "CE", t["score"] >= hi), ("call_all", "CE", t["score"] > -1),
                             ("put_bottom10", "PE", t["score"] <= lo), ("put_all", "PE", t["score"] > -1)]:
        s = t[mask].groupby(["date", "symbol"]).head(1)
        if s.empty:
            continue
        step = s["symbol"].map(STRIKE_STEP).fillna(50).to_numpy()
        S0, S1 = s["entry"].to_numpy(), s["exit"].to_numpy()
        K = np.round(S0 / step) * step
        iv = s["m_vix"].to_numpy() / 100 * np.where(s["symbol"] == "NIFTY", 1.0, 1.15)
        T0 = (days_to_expiry + (375 - (s["hm"].to_numpy() // 100 * 60 + s["hm"].to_numpy() % 100 + 5 - 555)) / 375) / 252
        T1 = T0 - minutes_left(s["hm"].to_numpy()) / 375 / 252
        c0, c1 = bs(S0, K, T0, iv, kind), bs(S1, K, T1, iv, kind)
        net = (c1 - c0 - option_cost(c0, 75, slippage)) / c0
        out[name] = {"trades": int(len(s)), "win_rate": float((net > 0).mean()), "avg_return_on_premium": float(np.mean(net)),
                     "median_return_on_premium": float(np.median(net))}
    return out


# ------------------------------------------------------------------ build everything
def build_all(root: str | Path = ".", state: str | Path = "data/state") -> dict:
    root, state = Path(root), Path(state)
    out: dict = {"generated": datetime.now().isoformat(timespec="seconds")}
    # stocks: distributions from the radar model on its validation period
    sb = model.load(state / "fo_model/model.pkl")
    ff = root / "data/intraday/fo_features.parquet"
    stock_d = None
    if sb is not None and ff.exists():
        X = pd.read_parquet(ff, columns=list({*sb["features"], "date", "hm", "symbol", "fwd", "avg_range_10"}))
        d1, d2 = model.split_dates(X["date"], (0.60, 0.15))
        va, te = X[(X["date"] >= d1) & (X["date"] < d2)], X[X["date"] >= d2]
        sva, ste = model.score(sb, va), model.score(sb, te)
        stock_d = fit_dists(sva, z_of(va["fwd"], va["avg_range_10"], va["hm"]))
        out["stocks"] = {"calibration_test": calibration(stock_d, ste, z_of(te["fwd"], te["avg_range_10"], te["hm"]))}
    # indices
    idx = __import__("backend.intraday.data", fromlist=["load_indices"]).load_indices(root / "data/intraday/5min")
    ib = idx_d = None
    if len(idx) >= 2:
        XI = index_samples(idx, root)
        ib, rep = train_index(XI)
        (va, p_va), (te, p_te) = rep.pop("_va"), rep.pop("_te")
        idx_d = fit_dists(p_va, z_of(va["fwd"], va["avg_range_10"], va["hm"]))
        rep["calibration_test"] = calibration(idx_d, p_te, z_of(te["fwd"], te["avg_range_10"], te["hm"]))
        rep["simulated_options_test"] = simulate_index_options(te, p_te)
        out["indices"] = rep
    bundle = {"stock_dists": stock_d, "index_model": ib, "index_dists": idx_d}
    (state / "options_model").mkdir(parents=True, exist_ok=True)
    (state / "options_model/model.pkl").write_bytes(pickle.dumps(bundle))
    return out


def load_bundle(state: str | Path = "data/state") -> dict | None:
    p = Path(state) / "options_model/model.pkl"
    return pickle.loads(p.read_bytes()) if p.exists() else None  # noqa: S301 - our own file


# ------------------------------------------------------------------ live annotation
def avg_daily_range(symbol: str, root: str | Path = ".", days: int = 10) -> float | None:
    """Average (high/low - 1) of the last `days` sessions from the cached 5-min candles."""
    root = Path(root)
    p = root / "data/intraday/5min" / (f"IDX_{symbol}.parquet" if symbol in IDX_KEYS else f"{symbol}.parquet")
    if not p.exists():
        return None
    df = pd.read_parquet(p, columns=["t", "high", "low"])
    df = df[df["t"] >= df["t"].max() - pd.Timedelta(days=days * 2)]
    g = df.groupby(df["t"].dt.normalize())
    r = (g["high"].max() / g["low"].min() - 1).tail(days)
    return float(r.mean()) if len(r) else None


def live_index_score(neo, key: str, root: str | Path, ob: dict) -> float | None:
    """Score the index now from today's 5-min candles (plus cached history for yesterday's context)."""
    from backend.intraday import data as idata

    root = Path(root)
    hist = idata.load_indices(root / "data/intraday/5min")
    need = {key, "NIFTY"}
    now = neo.clock().replace(tzinfo=None)
    today = now.date()
    for k in need:
        u = neo._underlying(k)
        t = idata.clean(neo.history(f"{u.seg}|{u.token}", "5min", today, today))
        old = hist.get(k)
        old = old[old["t"].dt.normalize() < pd.Timestamp(today)].tail(75 * 30) if old is not None else None
        hist[k] = pd.concat([x for x in (old, t) if x is not None], ignore_index=True)
    closed = [h for h in features.DECISION_HM if (h // 100) * 60 + h % 100 + 5 <= now.hour * 60 + now.minute]
    if not closed:
        return None
    X = index_samples({k: hist[k] for k in need}, root, label=False, decision_hm=[closed[-1]])
    X = X[(X["symbol"] == key) & (X["date"] == pd.Timestamp(today))]
    return float(model_score(ob["index_model"], X)[0]) if len(X) else None


def annotate_chain(chain: dict, dists: dict, score: float | None, avg_range: float | None, now: datetime,
                   lot: int | None = None, slippage: float = 0.003) -> dict:
    """Adds leg['ai'] = {p, p_normal, breakeven, exp_lot} to every leg with a price; returns the header info."""
    hm_now = now.hour * 60 + now.minute
    rem = SQ_MIN - hm_now
    spot = chain.get("spot")
    if rem < 15 or not spot or not avg_range or not chain.get("expiry"):
        return {"available": False, "reason": "AI chances are shown between 9:45 and 15:00 on trading days."}
    lot = int(lot or chain.get("lot_size") or 1)
    # time in TRADING days (options decay mostly in market hours): sessions left after today + rest of today
    exp_d = np.datetime64(str(chain["expiry"])[:10])
    today = np.datetime64(now.date().isoformat())
    sessions_after = max(0, int(np.busday_count(today + 1, exp_d + 1)))
    left_today = max(0, 15 * 60 + 30 - hm_now) / 375
    T0 = max(sessions_after + left_today, 0.02) / 252
    T1 = max(T0 - rem / 375 / 252, 1e-6)
    scale = avg_range * math.sqrt(rem / 375)
    z_ai, z_n = dist_for(dists, score), np.asarray(dists["normal"])
    for s in chain.get("strikes", []):
        for side, kind in (("ce", "CE"), ("pe", "PE")):
            leg = s.get(side)
            if not leg or not leg.get("ltp"):
                continue
            px = float(leg["ltp"])
            iv = implied_vol(px, spot, s["strike"], T0, kind)
            if iv is None:
                continue
            cost = float(option_cost(px, lot, slippage))
            v_ai = bs(spot * (1 + z_ai * scale), s["strike"], T1, iv, kind) - px - cost
            v_n = bs(spot * (1 + z_n * scale), s["strike"], T1, iv, kind) - px - cost
            lo_m, hi_m = -0.2, 0.2
            f = lambda m: float(bs(spot * (1 + m), s["strike"], T1, iv, kind)) - px - cost  # noqa: E731
            be = None
            if (f(hi_m) > 0) if kind == "CE" else (f(lo_m) > 0):
                a, b = (0.0, hi_m) if kind == "CE" else (lo_m, 0.0)
                if f(0.0) > 0:
                    be = 0.0
                else:
                    for _ in range(40):
                        mid = (a + b) / 2
                        if (f(mid) > 0) == (kind == "CE"):
                            b = mid
                        else:
                            a = mid
                    be = (a + b) / 2
            leg["ai"] = {"p": float((v_ai > 0).mean()), "p_normal": float((v_n > 0).mean()), "iv": iv,
                         "breakeven": be, "exp_lot": float(v_ai.mean() * lot), "cost_lot": cost * lot}
    # honest range to 15:15 from the history-calibrated "normal" move distribution (80% band held 80% on the last 9 months)
    rng = {lvl: [round(float(spot * (1 + np.percentile(z_n, a) * scale)), 2), round(float(spot * (1 + np.percentile(z_n, b) * scale)), 2)]
           for lvl, (a, b) in (("50", (25, 75)), ("80", (10, 90)))}
    return {"available": True, "score": score, "minutes_left": rem, "scale": scale, "lot": lot,
            "expected_move_1sd": float(np.std(z_ai) * scale), "range": rng}
