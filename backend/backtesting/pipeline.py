"""End-to-end research run: load -> validate -> adjust -> features -> signals ->
backtest -> metrics by segment -> benchmark -> random baselines -> cost stress."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from backend import __version__
from backend.backtesting.engine import BacktestResult, equity_series, run_backtest
from backend.backtesting.metrics import benchmark_metrics, equity_metrics, exposure, trade_metrics
from backend.backtesting.walk_forward import apply_cutoff, segment_equity, segments, slice_trades
from backend.core.config import RunConfig
from backend.core.hashing import hash_frame, hash_obj
from backend.core.logging import get_logger
from backend.data.calendar import TradingCalendar
from backend.data.corporate_actions import adjust_for_corporate_actions, load_corporate_actions
from backend.data.storage import load_bars, load_series
from backend.data.validation import ValidationReport, validate_bars
from backend.features import add_features
from backend.strategies import build_strategy

log = get_logger(__name__)


@dataclass
class ResearchOutput:
    config: RunConfig
    result: BacktestResult
    features: pd.DataFrame
    validation: ValidationReport
    benchmark: pd.Series
    summary: dict = field(default_factory=dict)


def load_universe(path) -> set[str]:
    from pathlib import Path

    p = Path(path)
    if p.suffix.lower() == ".csv":
        df = pd.read_csv(p)
        col = next((c for c in df.columns if c.strip().lower() == "symbol"), df.columns[0])
        vals = df[col]
    else:
        vals = pd.Series([ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")])
    return {str(v).strip().upper() for v in vals}


def prepare_data(cfg: RunConfig, apply_holdout: bool = True) -> tuple[pd.DataFrame, ValidationReport, pd.DataFrame | None]:
    """Load + validate. `apply_holdout=False` is only for scanning the latest sessions
    with an already-frozen model; research (training, testing, tuning) must keep it True."""
    bars = load_bars(cfg.data.prices)
    if cfg.data.symbols:
        bars = bars[bars["symbol"].isin([s.upper() for s in cfg.data.symbols])]
    if cfg.data.universe_file:
        bars = bars[bars["symbol"].isin(load_universe(cfg.data.universe_file))]
    if cfg.start:
        bars = bars[bars["trading_date"] >= pd.Timestamp(cfg.start)]
    bars = bars.reset_index(drop=True)
    if bars.empty:
        raise ValueError("no price data after filtering")

    actions = load_corporate_actions(cfg.data.corporate_actions) if cfg.data.corporate_actions else None
    if cfg.data.holidays:
        cal = TradingCalendar.from_holiday_file(cfg.data.holidays, bars["trading_date"].min(), bars["trading_date"].max())
    else:
        cal = TradingCalendar.from_observed(bars)
    clean, report = validate_bars(bars, calendar=cal, corporate_action_dates=actions)
    clean = apply_cutoff(clean, cfg.split) if apply_holdout else clean
    return clean, report, actions


def build_features(clean: pd.DataFrame, actions: pd.DataFrame | None) -> pd.DataFrame:
    return add_features(adjust_for_corporate_actions(clean, actions))


def equal_weight_benchmark(features: pd.DataFrame, initial: float) -> pd.Series:
    rets = features.pivot_table(index="trading_date", columns="symbol", values="ret_1d", aggfunc="first")
    daily = rets.mean(axis=1, skipna=True).fillna(0.0)
    return (1 + daily).cumprod() * initial


def run_strategy(cfg: RunConfig, features: pd.DataFrame, name: str | None = None, params: dict | None = None,
                 cost_multiplier: float | None = None, max_hold_days: int | None = None) -> BacktestResult:
    strat = build_strategy(name or cfg.strategy.name, params if params is not None else cfg.strategy.params)
    signals = strat.generate(features)
    costs = cfg.costs if cost_multiplier is None else cfg.costs.model_copy(update={"multiplier": cost_multiplier})
    risk = cfg.risk if max_hold_days is None else cfg.risk.model_copy(update={"max_hold_days": max_hold_days})
    return run_backtest(features, signals, costs, cfg.execution, risk)


def _segment_summary(cfg: RunConfig, result: BacktestResult, bench: pd.Series) -> dict:
    eq = equity_series(result)
    out = {}
    for seg in [*segments(cfg.split), None]:
        name = seg.name if seg else "full"
        seg_eq = segment_equity(eq, seg) if seg else eq
        seg_tr = slice_trades(result.trades, seg) if seg else result.trades
        seg_bench = segment_equity(bench, seg) if seg else bench
        eq_df = result.equity
        if seg is not None:
            m = pd.Series(True, index=eq_df.index)
            if seg.start is not None:
                m &= eq_df["trading_date"] >= seg.start
            if seg.end is not None:
                m &= eq_df["trading_date"] <= seg.end
            eq_df = eq_df[m]
        out[name] = {
            "equity": equity_metrics(seg_eq, cfg.risk_free_rate),
            "trades": trade_metrics(seg_tr, seed=cfg.seed),
            "exposure": exposure(eq_df),
            "vs_benchmark": benchmark_metrics(seg_eq, seg_bench, cfg.risk_free_rate),
        }
    return out


def _random_baselines(cfg: RunConfig, features: pd.DataFrame, bench: pd.Series, strat_summary: dict) -> dict:
    n = cfg.baseline.random_runs
    if n == 0:
        return {"runs": 0}
    seg_names = [s.name for s in segments(cfg.split)]
    stats: dict[str, dict[str, list]] = {s: {"cagr": [], "sharpe": [], "expectancy_pct": []} for s in seg_names}
    for i in range(n):
        res = run_strategy(
            cfg,
            features,
            name="random_entry",
            params={"entry_prob": cfg.baseline.random_entry_prob, "seed": cfg.seed + 1000 + i},
            max_hold_days=cfg.baseline.random_hold_days,
        )
        summ = _segment_summary(cfg, res, bench)
        for s in seg_names:
            stats[s]["cagr"].append(summ[s]["equity"].get("cagr"))
            stats[s]["sharpe"].append(summ[s]["equity"].get("sharpe"))
            stats[s]["expectancy_pct"].append(summ[s]["trades"].get("expectancy_pct"))

    out: dict = {"runs": n, "hold_days": cfg.baseline.random_hold_days, "entry_prob": cfg.baseline.random_entry_prob}
    for s in seg_names:
        out[s] = {}
        for metric, vals in stats[s].items():
            arr = np.array([v for v in vals if v is not None], dtype=float)
            strat_val = (
                strat_summary[s]["equity"].get(metric)
                if metric != "expectancy_pct"
                else strat_summary[s]["trades"].get(metric)
            )
            out[s][metric] = {
                "median": float(np.median(arr)) if len(arr) else None,
                "p05": float(np.percentile(arr, 5)) if len(arr) else None,
                "p95": float(np.percentile(arr, 95)) if len(arr) else None,
                "strategy": strat_val,
                "strategy_beats_pct_of_random": float((strat_val > arr).mean()) if len(arr) and strat_val is not None else None,
            }
    return out


def verdict(summary: dict) -> list[str]:
    """Plain-language conclusions. Deliberately conservative."""
    lines = []
    oos = summary["segments"].get("out_of_sample", {})
    tm, em, vb = oos.get("trades", {}), oos.get("equity", {}), oos.get("vs_benchmark", {})
    n = tm.get("trades", 0)
    if n == 0:
        return ["Out-of-sample: no closed trades. No conclusion possible."]
    if n < 100:
        lines.append(f"Out-of-sample has only {n} closed trades (<100): results are statistically weak.")
    exp = tm.get("expectancy_pct")
    ci = tm.get("expectancy_pct_ci95")
    if exp is not None:
        lines.append(f"Out-of-sample net expectancy per trade: {exp:.2%}.")
        if ci and ci[0] is not None:
            if ci[0] > 0:
                lines.append("The 95% CI of expectancy is above zero (positive, but check costs x2 and the random baseline).")
            else:
                lines.append(f"The 95% CI of expectancy [{ci[0]:.2%}, {ci[1]:.2%}] includes zero or below: no demonstrated edge.")
    if vb.get("available") and vb.get("excess_cagr") is not None:
        word = "beat" if vb["excess_cagr"] > 0 else "lagged"
        lines.append(f"Out-of-sample the strategy {word} the benchmark by {vb['excess_cagr']:+.2%} CAGR.")
    rb = summary.get("random_baseline", {}).get("out_of_sample", {}).get("cagr", {})
    pct = rb.get("strategy_beats_pct_of_random")
    if pct is not None:
        lines.append(f"It beat {pct:.0%} of random-entry runs on out-of-sample CAGR (needs > 95% to be convincing).")
    stress = summary.get("cost_stress_x2", {}).get("out_of_sample", {}).get("trades", {})
    if stress.get("expectancy_pct") is not None:
        lines.append(f"With costs doubled, out-of-sample expectancy becomes {stress['expectancy_pct']:.2%}.")
    if em.get("max_drawdown") is not None:
        lines.append(f"Out-of-sample max drawdown: {em['max_drawdown']:.1%}.")
    lines.append("This is a historical simulation under stated assumptions, not a forecast or a recommendation.")
    return lines


def run_research(cfg: RunConfig) -> ResearchOutput:
    clean, report, actions = prepare_data(cfg)
    log.info("validated rows_in=%s rows_out=%s", report.rows_in, report.rows_out)
    feats = build_features(clean, actions)
    result = run_strategy(cfg, feats)

    if cfg.data.benchmark:
        bench_raw = load_series(cfg.data.benchmark)
        bench = bench_raw / bench_raw.iloc[0] * cfg.risk.initial_capital
        bench_name = cfg.data.benchmark_name
    else:
        bench = equal_weight_benchmark(feats, cfg.risk.initial_capital)
        bench_name = "equal_weight_universe"

    seg_summary = _segment_summary(cfg, result, bench)
    stress = run_strategy(cfg, feats, cost_multiplier=cfg.costs.multiplier * 2)
    summary = {
        "marketmind_version": __version__,
        "run_name": cfg.name,
        "config_hash": cfg.config_hash(),
        "data_hash": hash_frame(clean),
        "result_hash": hash_obj([hash_frame(result.trades), hash_frame(result.equity)]),
        "strategy": build_strategy(cfg.strategy.name, cfg.strategy.params).describe(),
        "benchmark": bench_name,
        "holdout_locked": not cfg.split.unlock_holdout,
        "data": {
            "symbols": sorted(clean["symbol"].unique().tolist()),
            "first_date": str(clean["trading_date"].min().date()),
            "last_date": str(clean["trading_date"].max().date()),
            "validation": report.summary(),
            "dividends_adjusted": False,
        },
        "segments": seg_summary,
        "cost_stress_x2": {
            k: {"trades": v["trades"], "equity": v["equity"]}
            for k, v in _segment_summary(cfg, stress, bench).items()
        },
        "events": {k: int(v) for k, v in result.events["event"].value_counts().sort_index().items()},
    }
    summary["random_baseline"] = _random_baselines(cfg, feats, bench, seg_summary)
    summary["verdict"] = verdict(summary)
    return ResearchOutput(cfg, result, feats, report, bench, summary)
