"""End-to-end workflows used by the CLI, the scheduler and the dashboard.

    train   : features -> knowledge tests -> candidates -> meta-model -> save state
    daily   : (after market close) features on latest data -> scan latest session ->
              append predictions to the immutable ledger -> score expired predictions
    replay  : walk forward through the out-of-sample period day by day with the frozen
              model, recording 'replay' predictions (a paper track record), then score
    paper   : portfolio simulation of the app's signals + 'app vs me' journal report

State lives in data/state/ (git-ignored):
    model/swing_meta.joblib, model/report.json, knowledge.json, features.parquet,
    regimes.parquet, scan.json, paper.json, ledger.db
"""

from __future__ import annotations

import json
from collections import defaultdict, deque
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from backend.backtesting.engine import run_backtest
from backend.backtesting.metrics import equity_metrics, trade_metrics
from backend.backtesting.pipeline import build_features, prepare_data
from backend.core.config import RunConfig
from backend.core.logging import get_logger
from backend.data.storage import load_series
from backend.intelligence.dataset import build_candidates, testable_entries, trade_outcomes
from backend.intelligence.hypothesis_tester import run_knowledge_tests, write_knowledge_report
from backend.intelligence.meta_model import ModelBundle, design_matrix, load_bundle, save_bundle, train_meta_model
from backend.intelligence.regime import attach_regime, market_regimes
from backend.intelligence.scanner import scan, to_prediction_rows
from backend.knowledge import load_library
from backend.ledger import Ledger

log = get_logger(__name__)

SNAPSHOT_COLS = [
    "symbol", "trading_date", "open", "high", "low", "close", "volume", "adj_open", "adj_high", "adj_low",
    "adj_close", "adj_volume", "ret_1d", "ret_5d", "ret_20d", "ret_60d", "ret_250d", "ema_20", "ema_50", "ema_200",
    "sma_200", "rsi_14", "atr_14", "atr_pct", "vol_ratio_20", "avg_turnover_20", "high_252", "low_252",
    "dist_52w_high", "macd", "macd_signal", "bb_upper", "bb_lower", "adx", "delivery_pct", "regime",
]


class State:
    def __init__(self, folder: str | Path = "data/state"):
        self.dir = Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)

    @property
    def model_dir(self) -> Path:
        return self.dir / "model"

    def path(self, name: str) -> Path:
        return self.dir / name

    def write_json(self, name: str, obj) -> Path:
        p = self.path(name)
        p.write_text(json.dumps(obj, indent=2, default=str), encoding="utf-8")
        return p

    def read_json(self, name: str, default=None):
        p = self.path(name)
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default

    def ledger(self) -> Ledger:
        return Ledger(self.path("ledger.db"))


def features_for(cfg: RunConfig, apply_holdout: bool = True) -> pd.DataFrame:
    clean, _, actions = prepare_data(cfg, apply_holdout=apply_holdout)
    return attach_regime(build_features(clean, actions))


def write_snapshot(state: State, feats: pd.DataFrame) -> None:
    cols = [c for c in SNAPSHOT_COLS if c in feats.columns]
    feats[cols].to_parquet(state.path("features.parquet"), index=False)
    market_regimes(feats).reset_index().to_parquet(state.path("regimes.parquet"), index=False)


# ------------------------------------------------------------------- train
def train(cfg: RunConfig, state: State | None = None) -> dict:
    state = state or State()
    feats = features_for(cfg, apply_holdout=True)
    entries = load_library()
    kreport = run_knowledge_tests(cfg, feats, entries)
    write_knowledge_report(kreport, state.dir / "knowledge", state.dir / "experiment_log.jsonl")
    state.write_json("knowledge.json", {k: v for k, v in kreport.items() if not k.startswith("_")})

    usable = testable_entries(entries, feats)
    cand = build_candidates(feats, usable, cfg)
    bundle = train_meta_model(cand, cfg, kreport)
    save_bundle(bundle, state.model_dir)
    log.info("trained model=%s gate=%s", bundle.model_name, bundle.threshold)
    return {"knowledge": kreport["verdict_counts"], "model": bundle.report}


# ------------------------------------------------------------------- score
def score_predictions(cfg: RunConfig, ledger: Ledger, feats: pd.DataFrame) -> int:
    pending = ledger.unscored()
    if not pending:
        return 0
    key = pd.MultiIndex.from_frame(feats[["symbol", "trading_date"]])
    pos = pd.Series(feats.index, index=key)
    rows, ids = [], []
    for p in pending:
        k = (p["symbol"], pd.Timestamp(p["decision_date"]))
        if k in pos.index:
            rows.append(pos[k])
            ids.append(p["id"])
    if not rows:
        return 0
    out = trade_outcomes(feats, pd.Index(rows), cfg)
    records = []
    for pid, ix in zip(ids, rows):
        r = out.loc[ix]
        if pd.isna(r["net_return"]):
            continue  # horizon not finished yet (or blocked)
        records.append({"prediction_id": pid, "entry_date": str(r["entry_date"].date()),
                        "entry_price": float(r["entry_price"]), "exit_date": str(r["exit_date"].date()),
                        "exit_price": float(r["exit_price"]), "exit_reason": r["exit_reason"],
                        "net_return": float(r["net_return"]), "hit": int(r["net_return"] > 0)})
    return ledger.add_outcomes(records)


# ------------------------------------------------------------------- daily
def _open_positions(ledger: Ledger, today: pd.Timestamp, horizon: int, sessions: pd.DatetimeIndex) -> int:
    n = 0
    for p in ledger.predictions(mode="live", kind="signal"):
        if p.get("decision") != "taken" or p.get("exit_date"):
            continue
        d = pd.Timestamp(p["decision_date"])
        held = ((sessions > d) & (sessions <= today)).sum()
        if held < horizon:
            n += 1
    return n


def daily(cfg: RunConfig, state: State | None = None) -> dict:
    state = state or State()
    bundle = load_bundle(state.model_dir)
    feats = features_for(cfg, apply_holdout=False)  # scanning the latest data with a frozen model
    write_snapshot(state, feats)
    kreport = state.read_json("knowledge.json")
    ledger = state.ledger()
    today = feats["trading_date"].max()
    latest = feats.groupby("symbol")["trading_date"].max().to_dict()
    entries = [e for e in load_library() if e.id in set(bundle.entry_ids)]
    cand = build_candidates(feats, entries, cfg, with_outcomes=False)
    cand_today = cand[cand["trading_date"] == today]
    sessions = pd.DatetimeIndex(sorted(feats["trading_date"].unique()))
    open_pos = _open_positions(ledger, today, bundle.horizon_days, sessions)
    result = scan(cand_today, bundle, cfg, today, kreport, open_positions=open_pos, latest_dates=latest, mode="live")
    flag_cols = [c for c in cand_today.columns if c.startswith("k_")]
    result["fired_today"] = {r["symbol"]: [c[2:] for c in flag_cols if r[c] == 1] for _, r in cand_today.iterrows()}
    inserted = ledger.add_predictions(to_prediction_rows(result, bundle, cfg))
    scored = score_predictions(cfg, ledger, feats)
    result.update(generated_at=datetime.now().isoformat(timespec="seconds"), inserted=inserted, scored=scored)
    state.write_json("scan.json", result)
    paper(cfg, state, feats)
    return result


# ------------------------------------------------------------------ replay
def replay(cfg: RunConfig, state: State | None = None, start: str | None = None, end: str | None = None) -> dict:
    """Walk forward through [start, end] (default: the out-of-sample period) with the frozen model."""
    state = state or State()
    bundle = load_bundle(state.model_dir)
    feats = features_for(cfg, apply_holdout=True)
    kreport = state.read_json("knowledge.json")
    ledger = state.ledger()
    start_ts = pd.Timestamp(start) if start else pd.Timestamp(cfg.split.in_sample_end) + pd.Timedelta(days=1)
    end_ts = pd.Timestamp(end) if end else pd.Timestamp(cfg.split.out_of_sample_end)
    if start_ts <= pd.Timestamp(bundle.trained_until):
        raise ValueError(f"replay must start after the model's training cutoff ({bundle.trained_until})")
    entries = [e for e in load_library() if e.id in set(bundle.entry_ids)]
    cand = build_candidates(feats, entries, cfg, with_outcomes=False)
    cand = cand[(cand["trading_date"] >= start_ts) & (cand["trading_date"] <= end_ts)]
    if len(cand):
        X = design_matrix(cand, bundle.clusters).reindex(columns=bundle.feature_cols, fill_value=0.0)
        cand = cand.assign(probability=bundle.proba(X))
    done = ledger.mode_dates("replay")
    sessions = pd.DatetimeIndex(sorted(feats["trading_date"].unique()))
    active: list[pd.Timestamp] = []
    batch: list[dict] = []
    for d, g in cand.groupby("trading_date", sort=True):
        active = [a for a in active if ((sessions > a) & (sessions <= d)).sum() < bundle.horizon_days]
        res = scan(g, bundle, cfg, d, kreport, open_positions=len(active), mode="replay")
        active += [d] * len(res["signals"])
        if str(d.date()) in done:
            continue
        batch += to_prediction_rows(res, bundle, cfg)
    total = ledger.add_predictions(batch)
    scored = score_predictions(cfg, ledger, feats)
    p = paper(cfg, state, feats)
    return {"inserted": total, "scored": scored, "from": str(start_ts.date()), "to": str(end_ts.date()),
            "paper": p.get("summary", {})}


# ------------------------------------------------------------------- paper
def _fifo_round_trips(journal: list[dict]) -> list[dict]:
    lots: dict[str, deque] = defaultdict(deque)
    trips = []
    for j in sorted(journal, key=lambda r: (r["trade_date"], r["id"])):
        if j["side"] == "buy":
            lots[j["symbol"]].append(dict(j, remaining=j["qty"]))
            continue
        qty = j["qty"]
        while qty > 0 and lots[j["symbol"]]:
            lot = lots[j["symbol"]][0]
            q = min(qty, lot["remaining"])
            buy_fee = lot["fees"] * q / lot["qty"]
            sell_fee = j["fees"] * q / j["qty"]
            pnl = (j["price"] - lot["price"]) * q - buy_fee - sell_fee
            trips.append({"symbol": j["symbol"], "buy_date": lot["trade_date"], "sell_date": j["trade_date"],
                          "qty": q, "buy_price": lot["price"], "sell_price": j["price"], "fees": round(buy_fee + sell_fee, 2),
                          "net_pnl": round(pnl, 2), "net_return": pnl / (lot["price"] * q + buy_fee),
                          "prediction_id": lot.get("prediction_id")})
            lot["remaining"] -= q
            qty -= q
            if lot["remaining"] == 0:
                lots[j["symbol"]].popleft()
    open_lots = [{"symbol": s, "qty": lot["remaining"], "buy_price": lot["price"], "buy_date": lot["trade_date"]}
                 for s, q in lots.items() for lot in q]
    return trips, open_lots


def _outcome_stats(rows: list[dict]) -> dict:
    r = [x["net_return"] for x in rows if x.get("net_return") is not None]
    if not r:
        return {"n": len(rows), "scored": 0}
    a = np.array(r)
    return {"n": len(rows), "scored": len(a), "hit_rate": float((a > 0).mean()), "mean_net": float(a.mean())}


def paper(cfg: RunConfig, state: State | None = None, feats: pd.DataFrame | None = None) -> dict:
    state = state or State()
    ledger = state.ledger()
    preds = ledger.predictions()
    if feats is None:
        feats = features_for(cfg, apply_holdout=False)
    out: dict = {"generated_at": datetime.now().isoformat(timespec="seconds")}

    for mode in ("replay", "live"):
        sig = [p for p in preds if p["mode"] == mode and p["kind"] == "signal"]
        watch = [p for p in preds if p["mode"] == mode and p["kind"] == "watch"]
        block = {"signals": _outcome_stats(sig), "watch": _outcome_stats(watch)}
        # calibration of recorded probabilities
        scored = [p for p in sig + watch if p.get("hit") is not None]
        if scored:
            pr = np.array([p["probability"] for p in scored])
            hit = np.array([p["hit"] for p in scored])
            bins = []
            for lo in np.arange(0, 1, 0.1):
                m = (pr >= lo) & (pr < lo + 0.1)
                if m.sum():
                    bins.append({"bin": f"{lo:.1f}", "predicted": float(pr[m].mean()), "observed": float(hit[m].mean()),
                                 "count": int(m.sum())})
            block["calibration"] = bins
            block["brier"] = float(((pr - hit) ** 2).mean())
        if sig:
            s = pd.DataFrame(sig)
            s["trading_date"] = pd.to_datetime(s["decision_date"])
            signals = feats[["symbol", "trading_date"]].merge(
                s[["symbol", "trading_date", "probability"]], on=["symbol", "trading_date"], how="left")
            signals["entry"] = signals["probability"].notna()
            signals["exit"] = False
            signals["score"] = signals["probability"].fillna(0)
            first = s["trading_date"].min()
            last = s["trading_date"].max() + pd.Timedelta(days=int(cfg.intelligence.horizon_days * 2))
            bars = feats[(feats["trading_date"] >= first) & (feats["trading_date"] <= last)]
            signals = signals[(signals["trading_date"] >= first) & (signals["trading_date"] <= last)]
            risk = cfg.risk.model_copy(update={"max_hold_days": cfg.intelligence.horizon_days,
                                               "stop_atr_multiple": cfg.intelligence.stop_atr_multiple})
            res = run_backtest(bars, signals, cfg.costs, cfg.execution, risk)
            eq = res.equity.set_index("trading_date")["equity"]
            if cfg.data.benchmark:
                b = load_series(cfg.data.benchmark).reindex(eq.index).ffill()
                bench = (b / b.dropna().iloc[0] * cfg.risk.initial_capital) if b.notna().any() else None
            else:
                bench = None
            block["portfolio"] = {
                "equity": [{"date": str(d.date()), "equity": float(v),
                            "benchmark": (None if bench is None or pd.isna(bench.get(d)) else float(bench.get(d)))}
                           for d, v in eq.items()],
                "metrics": equity_metrics(eq, cfg.risk_free_rate),
                "trades": trade_metrics(res.trades, seed=cfg.seed),
            }
        out[mode] = block

    out["app_vs_me"] = app_vs_me(ledger, preds)
    rp = out.get("replay", {}).get("portfolio", {})
    out["summary"] = {"replay_signals": out.get("replay", {}).get("signals"),
                      "replay_cagr": rp.get("metrics", {}).get("cagr"),
                      "live_signals": out.get("live", {}).get("signals")}
    state.write_json("paper.json", out)
    return out


def app_vs_me(ledger: Ledger, preds: list[dict] | None = None) -> dict:
    """Compare the app's predictions with what I actually did (decisions + journal)."""
    preds = preds if preds is not None else ledger.predictions()
    decided = defaultdict(list)
    for p in preds:
        if p.get("decision"):
            decided[p["decision"]].append(p)
    trips, open_lots = _fifo_round_trips(ledger.journal())
    by_id = {p["id"]: p for p in preds}
    linked = []
    for t in trips:
        p = by_id.get(t.get("prediction_id"))
        if p and p.get("net_return") is not None:
            linked.append({"symbol": t["symbol"], "my_return": t["net_return"], "app_return": p["net_return"]})
    return {
        "taken": _outcome_stats(decided.get("taken", [])),
        "skipped": _outcome_stats(decided.get("skipped", [])),
        "my_round_trips": trips,
        "my_open_lots": open_lots,
        "my_summary": {"trades": len(trips), "net_pnl": round(sum(t["net_pnl"] for t in trips), 2),
                       "hit_rate": (sum(t["net_pnl"] > 0 for t in trips) / len(trips)) if trips else None},
        "linked": linked,
        "execution_gap": (float(np.mean([x["my_return"] - x["app_return"] for x in linked])) if linked else None),
    }


def bundle_info(state: State) -> ModelBundle | None:
    try:
        return load_bundle(state.model_dir)
    except FileNotFoundError:
        return None
