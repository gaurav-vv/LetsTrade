"""Radar v2: realistic intraday trade plans on top of the radar's inputs.

Each decision moment can be traded as
  side:  long (buy) or short (sell futures)
  exit:  stop-loss / target (whichever is touched first) or the 15:15 square-off.
         If one 5-min candle touches both, we assume the STOP was hit first (conservative).
         If a candle opens beyond the stop/target, we exit at that open (gaps are not filled at the level).
  costs: stock futures intraday (lower than cash intraday per rupee traded), plus slippage.

For every (side, exit rule) "variant" a separate model learns P(trade makes money after costs).
The selection policy mirrors what a person can do live: scan in time order, take a stock when its score is
above the variant's line, at most MAX_PER_DAY trades a day, no stocks in the F&O ban, no new trade on a stock
that already has one that day.
Variant and line are chosen on the VALIDATION period only; the TEST period (never used for any choice) is the exam.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from sklearn.impute import SimpleImputer
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from backend.backtesting.stats import date_clustered_tstat
from backend.intraday.features import SQ_HM, feature_columns
from backend.intraday.model import split_dates

MAX_PER_DAY = 3
MIN_TRADES_VAL = 60
# (stop, target) as fractions of the entry price; None = hold to 15:15
EXITS: dict[str, tuple[float | None, float | None]] = {
    "close": (None, None),
    "s05_t10": (0.005, 0.010),
    "s07_t14": (0.007, 0.014),
    "s10_t20": (0.010, 0.020),
}
SIDES = ("long", "short")
FUT_POSITION = 500_000.0  # typical stock-futures lot value, Rs


@dataclass(frozen=True)
class FuturesCosts:
    brokerage_per_order: float = 20.0  # flat Rs 20 per executed order (discount broker)
    stt_sell: float = 0.0002            # STT 0.02% on the sell side (futures, from Oct 2024)
    exchange: float = 0.0000173         # NSE futures transaction charge, both sides
    sebi: float = 0.000001              # SEBI fee, both sides
    stamp_buy: float = 0.00002          # stamp duty 0.002% on the buy side
    gst: float = 0.18
    slippage: float = 0.0002            # 0.02% per side (1 tick on liquid stock futures)

    def round_trip(self, position: float = FUT_POSITION) -> float:
        per_side = self.brokerage_per_order / position + self.exchange + self.sebi
        return 2 * per_side * (1 + self.gst) + self.stt_sell + self.stamp_buy + 2 * self.slippage


def simulate(candles: dict[str, pd.DataFrame], samples: pd.DataFrame, hold_bars: int | None = None, exits=None) -> pd.DataFrame:
    """Gross trade return for every sample x side x exit rule. samples need symbol, date, hm (decision candle start).
    hold_bars=None holds to the 15:15 square-off; hold_bars=12 exits at the close of the 12th candle (1 hour) or 15:15.
    Returns samples' index-aligned columns g_{side}_{exit} (fraction, before costs)."""
    exits = EXITS if exits is None else exits
    out = {f"g_{s}_{e}": np.full(len(samples), np.nan) for s in SIDES for e in exits}
    idx_all = samples.reset_index(drop=True)
    for sym, rows in idx_all.groupby("symbol", sort=False):
        df = candles.get(sym)
        if df is None or df.empty:
            continue
        df = df.sort_values("t")
        t = df["t"]
        dkey = t.dt.normalize().to_numpy()
        hm = (t.dt.hour * 100 + t.dt.minute).to_numpy()
        O, H, L, C = (df[c].to_numpy(float) for c in ("open", "high", "low", "close"))
        # positions of each day's candles
        starts = np.flatnonzero(np.r_[True, dkey[1:] != dkey[:-1]])
        ends = np.r_[starts[1:], len(dkey)]
        day_pos = {pd.Timestamp(dkey[s]): (s, e) for s, e in zip(starts, ends)}
        for i, d, h in zip(rows.index, rows["date"], rows["hm"]):
            se = day_pos.get(pd.Timestamp(d))
            if se is None:
                continue
            s, e = se
            dh = hm[s:e]
            k = np.flatnonzero(dh == h)
            sq = np.flatnonzero(dh == SQ_HM)
            if not len(k) or not len(sq) or k[0] + 1 > sq[0]:
                continue
            a, b = s + k[0] + 1, s + sq[0] + 1  # entry candle .. square-off candle (inclusive)
            if hold_bars:
                b = min(b, a + hold_bars)
            entry = O[a]
            if not entry > 0:
                continue
            o, hh, ll, last = O[a:b] / entry, H[a:b] / entry, L[a:b] / entry, C[b - 1] / entry
            for ex, (stop, tgt) in exits.items():
                for side in SIDES:
                    if stop is None:
                        r = last - 1 if side == "long" else 1 - last
                    elif side == "long":
                        r = _first_exit(o, hh, ll, last, 1 - stop, 1 + tgt, long=True)
                    else:
                        r = _first_exit(o, hh, ll, last, 1 + stop, 1 - tgt, long=False)
                    out[f"g_{side}_{ex}"][i] = r
    return pd.DataFrame(out)


def _first_exit(o, hh, ll, last, stop_px, tgt_px, long: bool) -> float:
    if long:
        hit_s = ll <= stop_px
        hit_t = hh >= tgt_px
    else:
        hit_s = hh >= stop_px
        hit_t = ll <= tgt_px
    js = int(np.argmax(hit_s)) if hit_s.any() else len(o)
    jt = int(np.argmax(hit_t)) if hit_t.any() else len(o)
    if js == len(o) and jt == len(o):
        px = last
    elif js <= jt:  # stop first (ties -> stop, conservative)
        px = min(o[js], stop_px) if long else max(o[js], stop_px)
    else:
        px = max(o[jt], tgt_px) if long else min(o[jt], tgt_px)
    return px - 1 if long else 1 - px


def select(df: pd.DataFrame, score: np.ndarray, thr: float, max_per_day: int = MAX_PER_DAY) -> pd.DataFrame:
    """Live-feasible picks: in time order, score >= thr, not banned, one trade per stock per day, max N a day."""
    d = df.assign(score=score)
    d = d[d["score"] >= thr]
    if "ev_ban" in d:
        d = d[d["ev_ban"].fillna(0) < 1]
    d = d.sort_values(["date", "hm", "score"], ascending=[True, True, False])
    d = d.groupby(["date", "symbol"]).head(1)
    return d.groupby("date").head(max_per_day)


def stats(t: pd.DataFrame, net_col: str, position: float = FUT_POSITION) -> dict:
    if t.empty:
        return {"trades": 0}
    net = t[net_col]
    st = date_clustered_tstat(net, t["date"])
    daily = (net * position).groupby(t["date"]).sum()
    return {"trades": int(len(t)), "days": int(t["date"].nunique()), "win_rate": float((net > 0).mean()),
            "mean_net": float(net.mean()), "t": st["t"], "p": st["p_one_sided"], "rs_per_trade": float(net.mean() * position),
            "rs_total": float(daily.sum()), "avg_rs_per_trade_day": float(daily.mean()),
            "worst_day_rs": float(daily.min()), "best_day_rs": float(daily.max()), "pct_days_positive": float((daily > 0).mean())}


def _model():
    return make_pipeline(SimpleImputer(strategy="median"), StandardScaler(), LogisticRegression(max_iter=500, C=0.05))


def search(X: pd.DataFrame, sims: pd.DataFrame, costs: FuturesCosts = FuturesCosts(), log=print, exits=None, model_fn=None,
           drop_features: tuple[str, ...] = ()) -> tuple[dict, dict]:
    """Train one model per variant, choose variant + line on validation, examine once on test.
    exits: exit rules matching the sims columns; model_fn: classifier factory; drop_features: input prefixes to leave out."""
    exits = EXITS if exits is None else exits
    model_fn = model_fn or _model
    rt = costs.round_trip()
    X = X.reset_index(drop=True).replace([np.inf, -np.inf], np.nan)
    X = pd.concat([X, sims.reset_index(drop=True)], axis=1)
    cols = feature_columns(X.drop(columns=[c for c in X.columns if c.startswith(("g_", "n_"))]))
    cols = [c for c in cols if c != "ev_ban" and not c.startswith(drop_features or ("\0",))]  # ban is a trading rule, not an input
    d1, d2 = split_dates(X["date"])
    parts = {"train": X[X["date"] < d1].copy(), "validation": X[(X["date"] >= d1) & (X["date"] < d2)].copy(), "test": X[X["date"] >= d2].copy()}
    A = {k: v[cols].to_numpy(np.float32) for k, v in parts.items()}
    variants = {}
    for side in SIDES:
        for ex in exits:
            g = f"g_{side}_{ex}"
            n = f"n_{side}_{ex}"
            for v in parts.values():
                v[n] = v[g] - rt
            tr = parts["train"][g].notna().to_numpy()
            y_tr = (parts["train"][n] > 0).to_numpy()[tr]
            m = model_fn().fit(A["train"][tr], y_tr)
            raw = {k: m.predict_proba(A[k])[:, 1] for k in ("validation", "test")}
            va, te = parts["validation"], parts["test"]
            ok_va, ok_te = va[g].notna().to_numpy(), te[g].notna().to_numpy()
            y_va = (va[n] > 0).to_numpy()
            iso = IsotonicRegression(out_of_bounds="clip", y_min=0, y_max=1).fit(raw["validation"][ok_va], y_va[ok_va])
            p_va = iso.predict(raw["validation"])
            p_lo, p_hi = float(np.quantile(p_va[ok_va], 0.005)), float(np.quantile(p_va[ok_va], 0.995))
            p_va, p_te = np.clip(p_va, p_lo, p_hi), np.clip(iso.predict(raw["test"]), p_lo, p_hi)
            # line search on validation
            best = None
            grid = np.unique(np.round(np.quantile(p_va[ok_va], np.linspace(0.90, 0.999, 30)), 4))
            for thr in grid:
                s = stats(select(va[ok_va], p_va[ok_va], thr), n)
                if s["trades"] >= MIN_TRADES_VAL and (best is None or s["mean_net"] > best[1]["mean_net"]):
                    best = (float(thr), s)
            y_te = (te[n] > 0).to_numpy()
            auc_te = float(roc_auc_score(y_te[ok_te], raw["test"][ok_te])) if len(np.unique(y_te[ok_te])) > 1 else None
            auc_va = float(roc_auc_score(y_va[ok_va], raw["validation"][ok_va])) if len(np.unique(y_va[ok_va])) > 1 else None
            key = f"{side}_{ex}"
            variants[key] = {"side": side, "exit": ex, "stop": exits[ex][0], "target": exits[ex][1],
                             "model": m, "calibrator": iso, "p_lo": p_lo, "p_hi": p_hi,
                             "base_rate_validation": float(y_va[ok_va].mean()), "base_rate_test": float(y_te[ok_te].mean()),
                             "auc_validation": auc_va, "auc_test": auc_te,
                             "line": best[0] if best else None, "validation": best[1] if best else {"trades": 0},
                             "_p_te": p_te, "_ok_te": ok_te, "_n": n}
            log(f"  {key:16s} AUC val {auc_va or 0:.3f} test {auc_te or 0:.3f} | val line {best[0] if best else '-'} "
                f"-> {(best[1]['mean_net'] * 100 if best else 0):+.3f}%/trade ({best[1]['trades'] if best else 0} trades)")
    # choose ONE variant on validation: best average net per trade, positive, enough trades
    ranked = sorted((k for k, v in variants.items() if v["line"] is not None and v["validation"].get("mean_net", -1) > 0),
                    key=lambda k: -variants[k]["validation"]["mean_net"])
    chosen = ranked[0] if ranked else None
    te = parts["test"]
    # exam: report every variant at its validation line (so nothing is hidden), but only the chosen one can open the gate
    for k, v in variants.items():
        if v["line"] is not None:
            ok = v["_ok_te"]
            v["test"] = stats(select(te[ok], v["_p_te"][ok], v["line"]), v["_n"])
        else:
            v["test"] = {"trades": 0}
    reasons = []
    if chosen is None:
        reasons.append("On the validation period no trade plan made money after futures costs.")
    else:
        t = variants[chosen]["test"]
        if t.get("trades", 0) < 60:
            reasons.append(f"Too few exam trades ({t.get('trades', 0)}; needs 60+).")
        if (t.get("mean_net") or -1) <= 0:
            reasons.append("On the unseen exam months the chosen plan did not make money after costs.")
        if (t.get("t") or 0) <= 2:
            reasons.append("The exam profit is not statistically reliable (t-stat by day ≤ 2).")
    gate_open = not reasons
    periods = {k: [str(v["date"].min().date()), str(v["date"].max().date())] for k, v in parts.items()}
    report = {
        "periods": periods, "samples": {k: int(len(v)) for k, v in parts.items()}, "features": cols, "n_features": len(cols),
        "costs_round_trip": rt, "position": FUT_POSITION, "max_per_day": MAX_PER_DAY, "instrument": "stock futures (intraday)",
        "variants": {k: {kk: vv for kk, vv in v.items() if kk not in ("model", "calibrator") and not kk.startswith("_")}
                     for k, v in variants.items()},
        "chosen": chosen,
        "gate": {"open": gate_open, "reasons": reasons, "variant": chosen,
                 "line": variants[chosen]["line"] if chosen else None},
    }
    bundle = {"features": cols, "costs_round_trip": rt, "gate_open": gate_open, "chosen": chosen,
              "variants": {k: {kk: v[kk] for kk in ("side", "exit", "stop", "target", "model", "calibrator", "p_lo", "p_hi", "line",
                                                   "base_rate_test")} for k, v in variants.items()}}
    return bundle, report


def score_variant(bundle: dict, key: str, X: pd.DataFrame) -> np.ndarray:
    v = bundle["variants"][key]
    A = X.reindex(columns=bundle["features"]).replace([np.inf, -np.inf], np.nan).to_numpy(np.float32)
    return np.clip(v["calibrator"].predict(v["model"].predict_proba(A)[:, 1]), v["p_lo"], v["p_hi"])
