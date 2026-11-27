"""Meta-model: combine many weak, overlapping knowledge signals into one honest probability.

Chronological, purged splits (no row's outcome may leak across a boundary):

    |------------- train -------------|---- validation ----|======= test (OOS) =======|  holdout (locked)
    start                       val_start          in_sample_end           out_of_sample_end

1. Fit candidate models on TRAIN: evidence-weighted vote (transparent baseline),
   regularized logistic regression, shallow gradient-boosted trees.
2. Pick the model with the best VALIDATION log-loss ("auto"), or the configured one.
3. Calibrate on VALIDATION (isotonic if >= 300 rows, else Platt) so 0.70 means ~70%.
4. Choose the confidence-gate threshold on VALIDATION: the probability above which
   selected trades had the best mean net return, with minimum coverage/count, and only
   if that beats taking every candidate. Otherwise the gate stays CLOSED (abstain).
5. Report everything on TEST (out-of-sample), which played no part in steps 1-4.
The model that is evaluated is exactly the model that is saved and used by the scanner.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.impute import SimpleImputer
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from backend import __version__
from backend.core.config import RunConfig
from backend.intelligence.dataset import CONTEXT_FEATURES, dedup_clusters

MODEL_VERSION = "swing-meta-1"


def _clean(x):
    if x is None:
        return None
    if isinstance(x, (float, np.floating)):
        return None if math.isnan(x) or math.isinf(x) else float(x)
    if isinstance(x, (np.integer,)):
        return int(x)
    return x


# ------------------------------------------------------------------ models
class VoteModel:
    """Evidence-weighted vote: each fired cluster adds its training t-statistic."""

    def __init__(self, cols: list[str]):
        self.cols = cols
        self.weights: dict[str, float] = {}

    def fit(self, X: pd.DataFrame, y: pd.Series, net: pd.Series) -> "VoteModel":
        base = net.mean()
        for c in self.cols:
            r = net[X[c] == 1]
            if len(r) >= 10 and r.std(ddof=1) > 0:
                t = (r.mean() - base) / (r.std(ddof=1) / math.sqrt(len(r)))
                self.weights[c] = float(np.clip(t, -3, 3))
            else:
                self.weights[c] = 0.0
        return self

    def decision(self, X: pd.DataFrame) -> np.ndarray:
        w = np.array([self.weights.get(c, 0.0) for c in self.cols])
        return X[self.cols].to_numpy(dtype=float) @ w

    def predict_proba(self, X: pd.DataFrame) -> np.ndarray:
        p = 1 / (1 + np.exp(-0.5 * self.decision(X)))
        return np.column_stack([1 - p, p])


def _fit_models(Xtr, ytr, net_tr, flag_cols, seed) -> dict:
    models = {"vote": VoteModel(flag_cols).fit(Xtr, ytr, net_tr)}
    logit = make_pipeline(SimpleImputer(strategy="median"), StandardScaler(),
                          LogisticRegression(C=0.3, max_iter=2000))
    models["logistic"] = logit.fit(Xtr, ytr)
    gbm = HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=150, l2_regularization=1.0,
                                         min_samples_leaf=40, random_state=seed)
    models["gbm"] = gbm.fit(Xtr, ytr)
    return models


class Calibrator:
    def __init__(self, kind: str):
        self.kind = kind
        self.iso: IsotonicRegression | None = None
        self.platt: LogisticRegression | None = None

    def fit(self, p: np.ndarray, y: np.ndarray) -> "Calibrator":
        if self.kind == "isotonic":
            self.iso = IsotonicRegression(y_min=0.01, y_max=0.99, out_of_bounds="clip").fit(p, y)
        else:
            z = np.log(np.clip(p, 1e-6, 1 - 1e-6) / (1 - np.clip(p, 1e-6, 1 - 1e-6))).reshape(-1, 1)
            self.platt = LogisticRegression(C=10.0).fit(z, y)
        return self

    def transform(self, p: np.ndarray) -> np.ndarray:
        if self.iso is not None:
            return self.iso.predict(p)
        z = np.log(np.clip(p, 1e-6, 1 - 1e-6) / (1 - np.clip(p, 1e-6, 1 - 1e-6))).reshape(-1, 1)
        return self.platt.predict_proba(z)[:, 1]


@dataclass
class ModelBundle:
    version: str
    model_name: str
    model: object
    calibrator: Calibrator
    feature_cols: list[str]
    flag_cols: list[str]
    clusters: dict[str, list[str]]
    entry_ids: list[str]
    threshold: float | None
    down_regime_extra: float
    horizon_days: int
    trained_until: str
    config_hash: str
    report: dict = field(default_factory=dict)

    def raw_proba(self, X: pd.DataFrame) -> np.ndarray:
        return self.model.predict_proba(X[self.feature_cols])[:, 1]

    def proba(self, X: pd.DataFrame) -> np.ndarray:
        return np.clip(self.calibrator.transform(self.raw_proba(X)), 0.0, 1.0)

    def effective_threshold(self, regime: str) -> float | None:
        if self.threshold is None:
            return None
        extra = self.down_regime_extra if str(regime).startswith("down") else 0.0
        return min(0.99, self.threshold + extra)


# --------------------------------------------------------------- features
def design_matrix(cand: pd.DataFrame, clusters: dict[str, list[str]]) -> pd.DataFrame:
    """Cluster-level flags (a cluster fires if any member fires) + context features."""
    parts: dict[str, np.ndarray] = {}
    for rep, members in clusters.items():
        present = [m for m in members if m in cand.columns]
        parts[rep] = cand[present].to_numpy(dtype=float).max(axis=1) if present else np.zeros(len(cand))
    for c in CONTEXT_FEATURES:
        if c in cand.columns:
            parts[c] = cand[c].to_numpy(dtype=float)
    regime = cand["regime"].astype(str) if "regime" in cand.columns else pd.Series("unknown", index=cand.index)
    parts["regime_down"] = regime.str.startswith("down").to_numpy(dtype=float)
    parts["regime_volatile"] = regime.str.endswith("volatile").to_numpy(dtype=float)
    X = pd.DataFrame(parts, index=cand.index)
    X["n_clusters_fired"] = X[list(clusters)].sum(axis=1) if clusters else 0.0
    return X


# --------------------------------------------------------------- metrics
def reliability(p: np.ndarray, y: np.ndarray, bins: int = 10) -> list[dict]:
    edges = np.linspace(0, 1, bins + 1)
    out = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (p >= lo) & (p < hi if hi < 1 else p <= hi)
        if m.sum():
            out.append({"bin": f"{lo:.1f}-{hi:.1f}", "predicted": float(p[m].mean()), "observed": float(y[m].mean()),
                        "count": int(m.sum())})
    return out


def prob_metrics(p: np.ndarray, y: np.ndarray) -> dict:
    if len(y) == 0:
        return {"n": 0}
    out = {"n": int(len(y)), "base_rate": float(y.mean()), "brier": float(brier_score_loss(y, p)),
           "brier_baseline": float(brier_score_loss(y, np.full_like(p, y.mean())))}
    try:
        out["log_loss"] = float(log_loss(y, np.clip(p, 1e-6, 1 - 1e-6), labels=[0, 1]))
    except ValueError:
        out["log_loss"] = None
    out["auc"] = float(roc_auc_score(y, p)) if len(np.unique(y)) == 2 else None
    return out


def gate_metrics(p: np.ndarray, y: np.ndarray, net: np.ndarray, thr: float | None, dates: pd.Series) -> dict:
    allm = {"n": int(len(net)), "win_rate": _clean(y.mean()) if len(y) else None,
            "mean_net": _clean(net.mean()) if len(net) else None}
    if thr is None:
        return {"open": False, "all_candidates": allm, "selected": {"n": 0}}
    sel = p >= thr
    s_net, s_y = net[sel], y[sel]
    days = pd.Series(dates.to_numpy()[sel]).nunique()
    return {
        "open": True,
        "threshold": thr,
        "all_candidates": allm,
        "selected": {
            "n": int(sel.sum()),
            "coverage": _clean(sel.mean()) if len(sel) else None,
            "precision": _clean(s_y.mean()) if sel.sum() else None,
            "mean_net": _clean(s_net.mean()) if sel.sum() else None,
            "median_net": _clean(np.median(s_net)) if sel.sum() else None,
            "signal_days": int(days),
            "mean_predicted": _clean(p[sel].mean()) if sel.sum() else None,
        },
    }


def choose_threshold(p: np.ndarray, net: np.ndarray, min_cov: float, min_n: int) -> tuple[float | None, list[dict]]:
    curve, best, best_val = [], None, None
    all_mean = float(net.mean()) if len(net) else 0.0
    for q in np.linspace(0.5, 0.98, 25):
        t = float(np.quantile(p, q))
        if curve and abs(t - curve[-1]["threshold"]) < 1e-9:
            continue
        sel = p >= t
        n = int(sel.sum())
        if n == 0:
            continue
        m = float(net[sel].mean())
        curve.append({"threshold": t, "coverage": float(sel.mean()), "n": n, "mean_net": m,
                      "win_rate": float((net[sel] > 0).mean())})
        if sel.mean() >= min_cov and n >= min_n and m > 0 and m > all_mean and (best_val is None or m > best_val):
            best, best_val = t, m
    return best, curve


# ----------------------------------------------------------------- train
def train_meta_model(candidates: pd.DataFrame, cfg: RunConfig, knowledge_report: dict | None = None) -> ModelBundle:
    ic = cfg.intelligence
    data = candidates.dropna(subset=["label"]).copy()
    flag_cols = [c for c in data.columns if c.startswith("k_")]
    is_end = pd.Timestamp(cfg.split.in_sample_end)
    oos_end = pd.Timestamp(cfg.split.out_of_sample_end)
    val_start = is_end - pd.DateOffset(months=ic.validation_months)

    tr = data[(data["trading_date"] < val_start) & (data["exit_date"] < val_start)]
    va = data[(data["trading_date"] >= val_start) & (data["trading_date"] <= is_end) & (data["exit_date"] <= is_end)]
    te = data[(data["trading_date"] > is_end) & (data["trading_date"] <= oos_end)]
    if len(tr) < 200 or len(va) < 50:
        raise ValueError(f"not enough candidates to train (train={len(tr)}, validation={len(va)})")

    clusters = dedup_clusters(tr[flag_cols], ic.dedup_threshold)
    Xtr, Xva, Xte = (design_matrix(d, clusters) for d in (tr, va, te))
    feature_cols = list(Xtr.columns)
    models = _fit_models(Xtr, tr["label"], tr["net_return"], list(clusters), cfg.seed)

    selection = {}
    for name, m in models.items():
        pv = m.predict_proba(Xva[feature_cols] if name != "vote" else Xva)[:, 1]
        selection[name] = prob_metrics(pv, va["label"].to_numpy())
    name = ic.model if ic.model != "auto" else min(selection, key=lambda k: selection[k].get("log_loss") or 9e9)
    model = models[name]

    def raw(X):
        return model.predict_proba(X[feature_cols] if name != "vote" else X)[:, 1]

    cal = Calibrator("isotonic" if len(va) >= 300 else "platt").fit(raw(Xva), va["label"].to_numpy())
    p_va = np.clip(cal.transform(raw(Xva)), 0, 1)
    thr, curve = choose_threshold(p_va, va["net_return"].to_numpy(), ic.min_gate_coverage, ic.min_gate_signals)

    p_te = np.clip(cal.transform(raw(Xte)), 0, 1) if len(te) else np.array([])
    y_te = te["label"].to_numpy() if len(te) else np.array([])
    net_te = te["net_return"].to_numpy() if len(te) else np.array([])

    # Best single knowledge entry out-of-sample (for 'does combining help?').
    best_single = None
    if len(te):
        for c in flag_cols:
            r = te.loc[te[c] == 1, "net_return"]
            if len(r) >= ic.min_gate_signals and (best_single is None or r.mean() > best_single["mean_net"]):
                best_single = {"id": c[2:], "n": int(len(r)), "mean_net": float(r.mean())}

    by_regime = {}
    if len(te) and thr is not None:
        for reg, g in te.assign(p=p_te).groupby("regime"):
            t = min(0.99, thr + (ic.down_regime_extra_prob if str(reg).startswith("down") else 0))
            s = g[g["p"] >= t]
            by_regime[str(reg)] = {"candidates": int(len(g)), "selected": int(len(s)),
                                   "mean_net_selected": _clean(s["net_return"].mean()) if len(s) else None,
                                   "mean_net_all": _clean(g["net_return"].mean())}

    importance = _importance(name, model, feature_cols, Xva, va["label"], cfg.seed)
    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "marketmind_version": __version__,
        "model_version": MODEL_VERSION,
        "chosen_model": name,
        "selection_on_validation": {k: {kk: _clean(vv) for kk, vv in v.items()} for k, v in selection.items()},
        "calibration_method": cal.kind,
        "horizon_days": ic.horizon_days,
        "trade_plan": f"buy next open, stop {ic.stop_atr_multiple}x ATR, exit after {ic.horizon_days} sessions",
        "splits": {
            "train": {"rows": int(len(tr)), "from": str(tr["trading_date"].min().date()), "to": str(val_start.date())},
            "validation": {"rows": int(len(va)), "from": str(val_start.date()), "to": str(is_end.date())},
            "test_oos": {"rows": int(len(te)), "from": str((is_end + pd.Timedelta(days=1)).date()),
                         "to": str(oos_end.date())},
        },
        "knowledge_entries": len(flag_cols),
        "clusters": {k[2:]: [m[2:] for m in v] for k, v in clusters.items()},
        "n_clusters": len(clusters),
        "gate": {"threshold": thr, "open": thr is not None, "curve_validation": curve,
                 "down_regime_extra": ic.down_regime_extra_prob},
        "validation": {"prob": prob_metrics(p_va, va["label"].to_numpy()),
                       "gate": gate_metrics(p_va, va["label"].to_numpy(), va["net_return"].to_numpy(), thr,
                                            va["trading_date"])},
        "test": {"prob": prob_metrics(p_te, y_te) if len(te) else {"n": 0},
                 "reliability": reliability(p_te, y_te) if len(te) else [],
                 "gate": gate_metrics(p_te, y_te, net_te, thr, te["trading_date"]) if len(te) else {},
                 "by_regime": by_regime,
                 "best_single_entry": best_single},
        "feature_importance": importance,
    }
    report["verdict"] = model_verdict(report)
    # Go/no-go: the threshold was chosen on validation. If the frozen model's gated trades
    # don't beat taking every candidate (and zero) out-of-sample, it must not issue live signals.
    tg = report["test"].get("gate", {}) or {}
    sel, allc = tg.get("selected", {}) or {}, tg.get("all_candidates", {}) or {}
    live_thr = thr
    if thr is not None and len(te):
        ok = (sel.get("n", 0) >= ic.min_gate_signals and (sel.get("mean_net") or -1) > 0
              and (sel.get("mean_net") or -1) > (allc.get("mean_net") or 0))
        if not ok:
            live_thr = None
            report["gate"]["closed_reason"] = "failed out-of-sample check: gated trades did not beat all candidates"
            report["verdict"].insert(0, "Live gate CLOSED: the model failed its out-of-sample check, so the app "
                                        "will show a watchlist only (no signals) until a retrained model passes.")
    report["gate"]["validation_threshold"] = thr
    report["gate"]["threshold"] = live_thr
    report["gate"]["open"] = live_thr is not None
    return ModelBundle(
        version=MODEL_VERSION, model_name=name, model=model, calibrator=cal, feature_cols=feature_cols,
        flag_cols=flag_cols, clusters=clusters, entry_ids=[c[2:] for c in flag_cols], threshold=live_thr,
        down_regime_extra=ic.down_regime_extra_prob, horizon_days=ic.horizon_days,
        trained_until=str(is_end.date()), config_hash=cfg.config_hash(), report=_json_ready(report),
    )


def _importance(name, model, cols, Xva, yva, seed) -> list[dict]:
    if name == "vote":
        items = [(k, v) for k, v in model.weights.items()]
    elif name == "logistic":
        coef = model[-1].coef_[0]
        items = list(zip(cols, coef))
    else:
        from sklearn.inspection import permutation_importance

        r = permutation_importance(model, Xva[cols], yva, n_repeats=3, random_state=seed, scoring="neg_log_loss")
        items = list(zip(cols, r.importances_mean))
    items.sort(key=lambda kv: -abs(kv[1]))
    return [{"feature": k[2:] if k.startswith("k_") else k, "weight": float(v)} for k, v in items[:15]]


def model_verdict(report: dict) -> list[str]:
    t = report["test"]
    lines = []
    pm = t.get("prob", {})
    if not pm.get("n"):
        return ["No out-of-sample candidates to evaluate."]
    if pm.get("brier") is not None:
        better = pm["brier"] < pm["brier_baseline"]
        lines.append(f"Out-of-sample Brier score {pm['brier']:.4f} vs {pm['brier_baseline']:.4f} for always predicting "
                     f"the base rate: probabilities are {'more' if better else 'NOT more'} informative than the base rate.")
    if pm.get("auc") is not None:
        lines.append(f"Ranking skill (AUC) {pm['auc']:.3f} (0.5 = coin flip).")
    g = t.get("gate", {})
    if not g.get("open"):
        lines.append("Confidence gate is CLOSED: on validation no probability level gave reliably better trades than "
                     "taking every candidate. The app will abstain and only show a watchlist.")
    elif g.get("threshold") is None:
        lines.append("Gate is closed.")
    else:
        s, a = g["selected"], g["all_candidates"]
        if s.get("n"):
            lines.append(f"Gate (p >= {g['threshold']:.2f}) selected {s['n']} of {a['n']} OOS candidates "
                         f"({s['coverage']:.1%}); win rate {s['precision']:.1%} vs {a['win_rate']:.1%}, mean net "
                         f"{s['mean_net']:+.2%} vs {a['mean_net']:+.2%} for all candidates.")
        else:
            lines.append("Gate is open but selected no out-of-sample candidates.")
    bs = t.get("best_single_entry")
    if bs and g.get("open") and g["selected"].get("mean_net") is not None:
        word = "beats" if g["selected"]["mean_net"] > bs["mean_net"] else "does NOT beat"
        lines.append(f"Combined model {word} the best single technique OOS ({bs['id']}: {bs['mean_net']:+.2%}).")
    lines.append("Probabilities are estimates from historical data; they are not guarantees.")
    return lines


def _json_ready(obj):
    if isinstance(obj, dict):
        return {str(k): _json_ready(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_ready(v) for v in obj]
    return _clean(obj)


# ----------------------------------------------------------- persistence
def save_bundle(bundle: ModelBundle, folder: str | Path = "data/state/model") -> Path:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    joblib.dump(bundle, folder / "swing_meta.joblib")
    (folder / "report.json").write_text(json.dumps(bundle.report, indent=2), encoding="utf-8")
    return folder


def load_bundle(folder: str | Path = "data/state/model") -> ModelBundle:
    # joblib/pickle: only load model files you created yourself on this PC.
    return joblib.load(Path(folder) / "swing_meta.joblib")
