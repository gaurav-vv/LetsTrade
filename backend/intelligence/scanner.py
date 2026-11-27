"""Evening scanner: turns today's candidates into (a) high-confidence setups or (b) watchlist
items with the exact reason the app abstained.

Order of checks (each can veto; the model never overrides the risk engine):
  1. data: today's bar must exist and be the latest session (no stale data)
  2. model: calibrated probability vs the confidence-gate threshold (stricter in down regimes)
  3. risk: max signals per day, max open positions, position size > 0 within risk rules
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from backend.backtesting.costs import estimate_round_trip_pct
from backend.core.config import RunConfig
from backend.intelligence.meta_model import ModelBundle, design_matrix
from backend.risk.position_sizing import size_position


def knowledge_index(knowledge_report: dict | None) -> dict[str, dict]:
    if not knowledge_report:
        return {}
    return {r["id"]: r for r in knowledge_report.get("results", [])}


def _fired(row: pd.Series, flag_cols: list[str], kidx: dict) -> list[dict]:
    out = []
    for c in flag_cols:
        if row.get(c, 0) == 1:
            kid = c[2:]
            k = kidx.get(kid, {})
            out.append({
                "id": kid,
                "name": k.get("name", kid),
                "category": k.get("category"),
                "verdict": k.get("verdict", "untested"),
                "is_mean_net": k.get("in_sample", {}).get("mean_net"),
                "oos_mean_net": k.get("out_of_sample", {}).get("mean_net"),
                "oos_events": k.get("out_of_sample", {}).get("events"),
            })
    order = {"validated": 0, "promising": 1, "no_edge": 2, "insufficient_data": 3, "negative": 4}
    out.sort(key=lambda f: (order.get(f["verdict"], 5), -(f["oos_mean_net"] or -1)))
    return out


def _risk_notes(row: pd.Series, fired: list[dict], regime: str) -> list[str]:
    notes = []
    if not any(f["verdict"] == "validated" for f in fired):
        notes.append("None of the techniques that fired has a validated edge on its own.")
    if any(f["verdict"] == "negative" for f in fired):
        notes.append("At least one firing technique has a historically negative net return.")
    if str(regime).startswith("down"):
        notes.append("Market is in a downtrend regime (gate is stricter).")
    if str(regime).endswith("volatile"):
        notes.append("Market volatility is above its 1-year median.")
    atr_pct = row.get("atr_pct")
    if atr_pct is not None and not pd.isna(atr_pct) and atr_pct > 0.04:
        notes.append(f"High daily volatility (ATR {atr_pct:.1%} of price) - wide stop, smaller size.")
    rsi = row.get("rsi_14")
    if rsi is not None and not pd.isna(rsi) and rsi > 75:
        notes.append(f"RSI {rsi:.0f}: short-term overbought; entries may chase.")
    notes.append("Next-day gap risk: the actual entry is tomorrow's open, not today's close.")
    return notes


def scan(candidates_today: pd.DataFrame, bundle: ModelBundle, cfg: RunConfig, decision_date: pd.Timestamp,
         knowledge_report: dict | None = None, open_positions: int = 0, latest_dates: dict | None = None,
         mode: str = "live") -> dict:
    ic, risk = cfg.intelligence, cfg.risk
    kidx = knowledge_index(knowledge_report)
    result = {"decision_date": str(pd.Timestamp(decision_date).date()), "mode": mode, "gate_open": bundle.threshold is not None,
              "threshold": bundle.threshold, "model": bundle.model_name, "model_version": bundle.version,
              "candidates": int(len(candidates_today)), "signals": [], "watch": [], "open_positions": open_positions}
    if candidates_today.empty:
        return result

    if "probability" in candidates_today.columns:
        probs = candidates_today["probability"].to_numpy()
    else:
        X = design_matrix(candidates_today, bundle.clusters)
        for c in bundle.feature_cols:
            if c not in X:
                X[c] = 0.0
        probs = bundle.proba(X)
    cand = candidates_today.assign(probability=probs).sort_values("probability", ascending=False)
    slots = max(0, min(ic.max_signals_per_day, risk.max_positions - open_positions))

    for _, row in cand.iterrows():
        sym = row["symbol"]
        regime = str(row.get("regime", "unknown"))
        thr = bundle.effective_threshold(regime)
        close, atr = float(row["adj_close"]), float(row["atr_14"])
        stop_dist = ic.stop_atr_multiple * atr
        qty = size_position(equity=risk.initial_capital, cash=risk.initial_capital, price=close,
                            stop_distance=stop_dist, risk_per_trade_pct=risk.risk_per_trade_pct,
                            max_position_pct=risk.max_position_pct, last_volume=float(row.get("adj_volume", 0) or 0),
                            max_volume_participation=cfg.execution.max_volume_participation, cost_cfg=cfg.costs)
        fired = _fired(row, bundle.flag_cols, kidx)
        reasons = []
        if latest_dates is not None and latest_dates.get(sym) != pd.Timestamp(decision_date):
            reasons.append("No price data for this session yet.")
        if thr is None:
            reasons.append("The AI is in no-trade mode: in past testing its picks did not beat the market, so it suggests no buys.")
        elif row["probability"] < thr:
            extra = " (the line is higher when the market is falling)" if regime.startswith("down") else ""
            reasons.append(f"Confidence {row['probability']*100:.0f}/100 is below the buy line {thr*100:.0f}/100{extra}.")
        if not reasons and slots <= 0:
            reasons.append("You already have the maximum number of trades allowed by your risk settings.")
        if not reasons and qty <= 0:
            reasons.append("Your risk settings would allow 0 shares (price or stop distance too large).")
        kind = "watch" if reasons else "signal"
        if kind == "signal":
            slots -= 1
        item = {
            "symbol": sym,
            "kind": kind,
            "probability": float(row["probability"]),
            "threshold": thr,
            "regime": regime,
            "last_close": round(close, 2),
            "stop": round(close - stop_dist, 2),
            "target": round(close + ic.target_r_multiple * stop_dist, 2),
            "qty": int(qty),
            "risk_rupees": round(qty * stop_dist, 2),
            "position_value": round(qty * close, 2),
            "est_round_trip_cost_pct": estimate_round_trip_pct(max(qty * close, 1.0), cfg.costs),
            "horizon_days": ic.horizon_days,
            "fired": [f["id"] for f in fired],
            "explanation": {
                "summary": _summary(sym, row, fired, regime, kind),
                "fired": fired,
                "context": {k: (None if pd.isna(row.get(k)) else round(float(row.get(k)), 4))
                            for k in ("rsi_14", "atr_pct", "ret_20d", "ret_60d", "dist_52w_high", "vol_ratio_20", "adx")
                            if k in row},
                "risks": _risk_notes(row, fired, regime),
                "abstain_reasons": reasons,
                "invalidation": [f"Daily low at or below stop Rs {close - stop_dist:,.2f} (exit at stop or gap open)",
                                 f"Exit after {ic.horizon_days} sessions if neither stop nor target is reached"],
                "plan": f"Buy at next session's open (~Rs {close:,.2f}), stop Rs {close - stop_dist:,.2f}, "
                        f"target Rs {close + ic.target_r_multiple * stop_dist:,.2f}, qty {int(qty)}.",
            },
        }
        (result["signals"] if kind == "signal" else result["watch"]).append(item)
    result["watch"] = result["watch"][:25]
    return result


def _summary(sym, row, fired, regime, kind) -> str:
    names = ", ".join(f["name"] for f in fired[:3]) + ("..." if len(fired) > 3 else "")
    p = row["probability"]
    head = f"{sym}: {len(fired)} technique(s) fired ({names})."
    tail = (f" Calibrated probability {p:.0%} that the trade plan ends with a net profit; regime {regime}."
            if kind == "signal" else f" Probability {p:.0%}; not strong enough for a signal.")
    return head + tail


def to_prediction_rows(scan_result: dict, bundle: ModelBundle, cfg: RunConfig) -> list[dict]:
    rows = []
    for item in scan_result["signals"] + scan_result["watch"]:
        rows.append({
            "mode": scan_result["mode"],
            "decision_date": scan_result["decision_date"],
            "symbol": item["symbol"],
            "kind": item["kind"],
            "model_version": bundle.version,
            "model_trained_until": bundle.trained_until,
            "config_hash": cfg.config_hash(),
            "horizon_days": item["horizon_days"],
            "predicted_event": f"net return > 0 after costs: buy next open, stop {cfg.intelligence.stop_atr_multiple}xATR, "
                               f"exit after {item['horizon_days']} sessions",
            "probability": round(item["probability"], 6),
            "threshold": item["threshold"],
            "regime": item["regime"],
            "last_close": item["last_close"],
            "stop": item["stop"],
            "target": item["target"],
            "qty": item["qty"],
            "risk_rupees": item["risk_rupees"],
            "est_round_trip_cost_pct": item["est_round_trip_cost_pct"],
            "fired": item["fired"],
            "explanation": item["explanation"],
        })
    return rows


_ = (math, np)
