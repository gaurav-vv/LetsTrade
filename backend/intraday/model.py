"""Intraday F&O confidence model: P(stock rises more than costs from the next candle's open to 15:15).

Time split (by trading day, no shuffling):  train 60% | validation 15% | test 25% (never touched while building).
- Model: sklearn HistGradientBoosting (learns combinations of signals; handles missing values).
- Calibration: isotonic regression fitted on VALIDATION predictions only, so "score 60" ~ 60% hit rate.
- Buy line: chosen on VALIDATION as the lowest score whose picks (first signal per stock per day) earned the
  best average net return with enough trades. The test period then decides the gate:
  gate opens only if, on TEST, AUC > 0.52, the picks' average net return > 0 and its date-clustered t-stat > 2.
- Baselines reported: base rate, logistic regression on the same features, and "all decision points".
"""

from __future__ import annotations

import pickle
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.impute import SimpleImputer
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from backend.backtesting.stats import date_clustered_tstat
from backend.intraday.features import feature_columns
from backend.intraday.tester import POSITION, Costs

MIN_PICKS = 300


def split_dates(dates: pd.Series, frac=(0.60, 0.15)) -> tuple[pd.Timestamp, pd.Timestamp]:
    u = np.sort(pd.Series(dates.unique()))
    return pd.Timestamp(u[int(len(u) * frac[0])]), pd.Timestamp(u[int(len(u) * (frac[0] + frac[1]))])


def picks(df: pd.DataFrame, score: np.ndarray, thr: float) -> pd.DataFrame:
    """First decision time per stock per day whose score >= thr (what a trader following the radar would take)."""
    d = df.assign(score=score)
    d = d[d["score"] >= thr]
    return d.sort_values(["date", "symbol", "hm"]).groupby(["date", "symbol"]).head(1)


def trade_stats(t: pd.DataFrame, rt: float) -> dict:
    if t.empty:
        return {"trades": 0}
    net = t["fwd"] - rt
    st = date_clustered_tstat(net, t["date"])
    daily = net.groupby(t["date"]).sum() * POSITION
    return {"trades": int(len(t)), "days": int(t["date"].nunique()), "win_rate": float((net > 0).mean()),
            "mean_net": float(net.mean()), "mean_gross": float(t["fwd"].mean()), "t": st["t"], "p": st["p_one_sided"],
            "rs_per_trade": float(net.mean() * POSITION), "avg_daily_rs": float(daily.mean()),
            "worst_day_rs": float(daily.min()), "best_day_rs": float(daily.max()),
            "pct_days_positive": float((daily > 0).mean())}


def buckets(y: np.ndarray, p: np.ndarray, fwd: np.ndarray, rt: float, n: int = 10) -> list[dict]:
    q = pd.qcut(pd.Series(p).rank(method="first"), n, labels=False)
    out = []
    for k in range(n):
        m = (q == k).to_numpy()
        out.append({"bucket": k + 1, "avg_score": float(p[m].mean()), "hit_rate": float(y[m].mean()),
                    "avg_net": float((fwd[m] - rt).mean()), "n": int(m.sum())})
    return out


def train(X: pd.DataFrame, costs: Costs = Costs(), seed: int = 7) -> tuple[dict, dict]:
    rt = costs.round_trip()
    cols = feature_columns(X)
    X = X.replace([np.inf, -np.inf], np.nan)
    d1, d2 = split_dates(X["date"])
    tr, va, te = X[X["date"] < d1], X[(X["date"] >= d1) & (X["date"] < d2)], X[X["date"] >= d2]
    A_tr, y_tr = tr[cols].to_numpy(np.float32), tr["y"].to_numpy()
    A_va, A_te = va[cols].to_numpy(np.float32), te[cols].to_numpy(np.float32)
    cands_m = {
        "gradient_boosting": HistGradientBoostingClassifier(max_iter=400, learning_rate=0.04, max_leaf_nodes=31, min_samples_leaf=400,
                                                            l2_regularization=1.0, early_stopping=True, validation_fraction=0.1,
                                                            n_iter_no_change=30, random_state=seed),
        "gradient_boosting_cautious": HistGradientBoostingClassifier(max_iter=300, learning_rate=0.03, max_depth=3, min_samples_leaf=2000,
                                                                     l2_regularization=5.0, early_stopping=False, random_state=seed),
        "logistic": make_pipeline(SimpleImputer(strategy="median"), StandardScaler(), LogisticRegression(max_iter=500, C=0.05)),
    }
    comp = {}
    for name, m in cands_m.items():
        m.fit(A_tr, y_tr)
        rv, rt_ = m.predict_proba(A_va)[:, 1], m.predict_proba(A_te)[:, 1]
        comp[name] = {"model": m, "raw_va": rv, "raw_te": rt_, "auc_val": float(roc_auc_score(va["y"], rv)), "auc_test": float(roc_auc_score(te["y"], rt_))}
    chosen = max(comp, key=lambda k: comp[k]["auc_val"])  # chosen on VALIDATION only
    gb = comp[chosen]["model"]
    raw_va = comp[chosen]["raw_va"]
    iso = IsotonicRegression(out_of_bounds="clip", y_min=0, y_max=1).fit(raw_va, va["y"].to_numpy())
    p_va = iso.predict(raw_va)
    # cap extremes: isotonic maps rare outliers to 0/1; keep scores inside the range seen on 99% of validation
    p_lo, p_hi = float(np.quantile(p_va, 0.005)), float(np.quantile(p_va, 0.995))
    p_va = np.clip(p_va, p_lo, p_hi)
    p_te = np.clip(iso.predict(comp[chosen]["raw_te"]), p_lo, p_hi)
    p_lr = comp["logistic"]["raw_te"]

    # buy line on validation
    cands = []
    for thr in np.unique(np.round(np.quantile(p_va, np.linspace(0.80, 0.995, 40)), 3)):
        s = trade_stats(picks(va, p_va, thr), rt)
        if s["trades"] >= MIN_PICKS:
            cands.append((s["mean_net"], float(thr), s))
    best = max(cands, key=lambda c: c[0]) if cands else None
    thr = best[1] if best and best[0] > 0 else None

    yte, fte = te["y"].to_numpy(), te["fwd"].to_numpy()
    auc_te = float(roc_auc_score(yte, comp[chosen]["raw_te"])) if len(np.unique(yte)) > 1 else None
    test_picks = trade_stats(picks(te, p_te, thr), rt) if thr is not None else {"trades": 0}
    top_decile = trade_stats(picks(te, p_te, float(np.quantile(p_te, 0.9))), rt)
    reasons = []
    if thr is None:
        reasons.append("On the validation period no buy line gave a positive average after costs.")
    if auc_te is None or auc_te <= 0.52:
        reasons.append(f"Ranking skill on unseen data is too weak (AUC {auc_te or 0:.3f}; 0.50 = coin toss, needs > 0.52).")
    if thr is not None and (test_picks.get("trades", 0) < 100 or (test_picks.get("mean_net") or -1) <= 0):
        reasons.append("On the unseen test period the stocks above the buy line did not make money after costs.")
    if thr is not None and (test_picks.get("t") or 0) <= 2:
        reasons.append("The test-period profit is not statistically reliable (t-stat by day ≤ 2).")
    gate_open = not reasons

    imp = permutation_importance(gb, iso, te.sample(min(len(te), 40000), random_state=seed), cols)
    report = {
        "periods": {"train": [str(tr["date"].min().date()), str(tr["date"].max().date())],
                    "validation": [str(va["date"].min().date()), str(va["date"].max().date())],
                    "test": [str(te["date"].min().date()), str(te["date"].max().date())]},
        "samples": {"train": int(len(tr)), "validation": int(len(va)), "test": int(len(te))},
        "symbols": int(X["symbol"].nunique()), "features": cols, "n_features": len(cols),
        "costs_round_trip": rt, "label": "price at 15:15 is more than costs above the next 5-min open",
        "chosen_model": chosen,
        "model_comparison": {k: {"auc_validation": v["auc_val"], "auc_test": v["auc_test"]} for k, v in comp.items()},
        "base_rate_test": float(yte.mean()),
        "test": {"auc": auc_te, "auc_logistic": float(roc_auc_score(yte, p_lr)) if auc_te else None,
                 "brier": float(brier_score_loss(yte, p_te)), "brier_base": float(brier_score_loss(yte, np.full_like(p_te, yte.mean()))),
                 "accuracy_at_50": float(((p_te >= 0.5) == yte).mean()),
                 "hit_rate_top10": float(yte[p_te >= np.quantile(p_te, 0.9)].mean()),
                 "hit_rate_all": float(yte.mean()),
                 "all_points": trade_stats(te.assign(score=1).groupby(["date", "symbol"]).head(1), rt),
                 "top_decile_picks": top_decile, "buy_line_picks": test_picks,
                 "deciles": buckets(yte, p_te, fte, rt)},
        "validation": {"buy_line_search": [{"thr": c[1], **c[2]} for c in sorted(cands, key=lambda c: c[1])]},
        "gate": {"open": gate_open, "threshold": thr if gate_open else None, "validation_threshold": thr, "reasons": reasons},
        "importance": imp[:20],
    }
    bundle = {"model": gb, "calibrator": iso, "features": cols, "threshold": thr if gate_open else None, "p_lo": p_lo, "p_hi": p_hi,
              "validation_threshold": thr, "gate_open": gate_open, "costs_round_trip": rt}
    return bundle, report


def permutation_importance(gb, iso, df: pd.DataFrame, cols: list[str], seed: int = 7) -> list[dict]:
    rng = np.random.default_rng(seed)
    A = df[cols].to_numpy(np.float32)
    y = df["y"].to_numpy()
    if len(np.unique(y)) < 2:
        return []
    base = roc_auc_score(y, gb.predict_proba(A)[:, 1])
    out = []
    for j, c in enumerate(cols):
        B = A.copy()
        B[:, j] = B[rng.permutation(len(B)), j]
        out.append({"feature": c, "auc_drop": float(base - roc_auc_score(y, gb.predict_proba(B)[:, 1]))})
    return sorted(out, key=lambda r: -r["auc_drop"])


def score(bundle: dict, X: pd.DataFrame) -> np.ndarray:
    A = X.reindex(columns=bundle["features"]).replace([np.inf, -np.inf], np.nan).to_numpy(np.float32)
    p = bundle["calibrator"].predict(bundle["model"].predict_proba(A)[:, 1])
    return np.clip(p, bundle.get("p_lo", 0.0), bundle.get("p_hi", 1.0))


def save(bundle: dict, path: str | Path) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_bytes(pickle.dumps(bundle))


def load(path: str | Path) -> dict | None:
    p = Path(path)
    return pickle.loads(p.read_bytes()) if p.exists() else None  # noqa: S301 - our own file


EXPLAIN = {
    "ret_open": ("up {v} since the open", "down {v} since the open"),
    "dist_vwap": ("trading {v} above VWAP", "trading {v} below VWAP"),
    "rel_nifty_open": ("beating NIFTY by {v} today", "lagging NIFTY by {v} today"),
    "rel_sector_open": ("stronger than its sector by {v}", "weaker than its sector by {v}"),
    "sec_ret_open": ("its sector is up {v}", "its sector is down {v}"),
    "m_nifty_ret_open": ("NIFTY is up {v}", "NIFTY is down {v}"),
    "gap": ("opened {v} gap-up", "opened {v} gap-down"),
    "ret_30m": ("up {v} in the last 30 min", "down {v} in the last 30 min"),
    "d_ret_20": ("up {v} over the last month", "down {v} over the last month"),
}


def reasons(row: pd.Series) -> list[str]:
    """Plain-language facts for the radar card (descriptive, not a claim of causality)."""
    out = []
    for k, (pos, neg) in EXPLAIN.items():
        v = row.get(k)
        if v is None or pd.isna(v) or abs(v) < 0.002:
            continue
        out.append((pos if v > 0 else neg).format(v=f"{abs(v) * 100:.1f}%"))
    if row.get("fo_long_buildup") == 1:
        out.append("yesterday: long buildup in futures (price up, OI up)")
    elif row.get("fo_short_buildup") == 1:
        out.append("yesterday: short buildup in futures (price down, OI up)")
    elif row.get("fo_short_cover") == 1:
        out.append("yesterday: short covering (price up, OI down)")
    vv = row.get("vol_vs_usual")
    if vv is not None and not pd.isna(vv) and vv > 1.5:
        out.append(f"volume {vv:.1f}x the usual for this time")
    return out[:6]
