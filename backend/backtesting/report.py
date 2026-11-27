"""Writes a reproducible run folder:

runs/<name>_<YYYYmmdd-HHMMSS>_<confighash8>/
    run.json               full summary: config, hashes, validation, metrics, baselines, verdict
    config.yaml            exact config used
    trades.csv             trade ledger (one row per round trip, open trades marked)
    fills.csv              every fill with itemized Indian costs
    equity.csv             daily cash / positions / equity + benchmark
    events.csv             skipped/blocked orders with reasons
    validation_issues.csv  data problems found
    equity.png             equity vs benchmark + drawdown
    report.md              human-readable summary
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import yaml  # noqa: E402

from backend.backtesting.metrics import drawdown  # noqa: E402
from backend.backtesting.pipeline import ResearchOutput  # noqa: E402


def _pct(x) -> str:
    return "n/a" if x is None else f"{x:.2%}"


def _num(x, nd=2) -> str:
    return "n/a" if x is None else f"{x:,.{nd}f}"


def _plot(out: ResearchOutput, path: Path) -> None:
    eq = out.result.equity.set_index("trading_date")["equity"]
    bench = out.benchmark.reindex(eq.index).ffill()
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(11, 7), sharex=True, gridspec_kw={"height_ratios": [3, 1]})
    ax1.plot(eq.index, eq.to_numpy(), label=f"Strategy ({out.config.strategy.name})", lw=1.4)
    ax1.plot(bench.index, bench.to_numpy(), label=out.summary["benchmark"], lw=1.0, alpha=0.8)
    ax1.axvline(out.config.split.in_sample_end, color="grey", ls="--", lw=0.8)
    ax1.text(out.config.split.in_sample_end, ax1.get_ylim()[1], " out-of-sample ->", va="top", fontsize=8, color="grey")
    ax1.set_ylabel("Equity (Rs)")
    ax1.legend(loc="upper left")
    ax1.grid(alpha=0.3)
    ax1.set_title(f"MarketMind backtest: {out.config.name} (net of costs)")
    dd = drawdown(eq)
    ax2.fill_between(dd.index, dd.to_numpy(), 0, color="tab:red", alpha=0.4)
    ax2.set_ylabel("Drawdown")
    ax2.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)


def _markdown(out: ResearchOutput) -> str:
    s = out.summary
    lines = [
        f"# Backtest report: {s['run_name']}",
        "",
        "> Historical simulation under the stated assumptions. Not a forecast, not investment advice.",
        "",
        f"- Strategy: `{s['strategy']['name']}` params `{s['strategy']['params']}`",
        f"- Data: {len(s['data']['symbols'])} symbols, {s['data']['first_date']} to {s['data']['last_date']}",
        f"- Benchmark: {s['benchmark']}",
        f"- Holdout locked: {s['holdout_locked']}",
        f"- Config hash: `{s['config_hash'][:12]}`  Data hash: `{s['data_hash'][:12]}`  Result hash: `{s['result_hash'][:12]}`",
        "",
        "## Verdict",
        "",
        *[f"- {v}" for v in s["verdict"]],
        "",
        "## Results by segment",
        "",
        "| Segment | CAGR | Bench CAGR | Sharpe | Max DD | Trades | Win rate | Expectancy/trade | 95% CI | Profit factor | Costs |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, seg in s["segments"].items():
        e, t, b = seg["equity"], seg["trades"], seg["vs_benchmark"]
        bc = b.get("benchmark", {}).get("cagr") if b.get("available") else None
        ci = t.get("expectancy_pct_ci95")
        ci_s = f"[{_pct(ci[0])}, {_pct(ci[1])}]" if ci else "n/a"
        lines.append(
            f"| {name} | {_pct(e.get('cagr'))} | {_pct(bc)} | {_num(e.get('sharpe'))} | {_pct(e.get('max_drawdown'))} | "
            f"{t.get('trades', 0)} | {_pct(t.get('win_rate'))} | {_pct(t.get('expectancy_pct'))} | {ci_s} | "
            f"{_num(t.get('profit_factor'))} | Rs {_num(t.get('total_costs'), 0)} |"
        )
    rb = s.get("random_baseline", {})
    if rb.get("runs"):
        lines += [
            "",
            f"## Random-entry baseline ({rb['runs']} runs, hold {rb['hold_days']} sessions, same sizing/stops/costs)",
            "",
            "| Segment | Metric | Strategy | Random median | Random 5-95% | Strategy beats |",
            "|---|---|---|---|---|---|",
        ]
        for seg in [k for k in rb if k in s["segments"]]:
            for metric, v in rb[seg].items():
                fmt = _num if metric == "sharpe" else _pct
                lines.append(
                    f"| {seg} | {metric} | {fmt(v['strategy'])} | {fmt(v['median'])} | {fmt(v['p05'])} to {fmt(v['p95'])} | "
                    f"{_pct(v['strategy_beats_pct_of_random'])} |"
                )
    lines += ["", "## Cost stress (all costs x2)", "", "| Segment | CAGR | Expectancy/trade |", "|---|---|---|"]
    for name, seg in s["cost_stress_x2"].items():
        lines.append(f"| {name} | {_pct(seg['equity'].get('cagr'))} | {_pct(seg['trades'].get('expectancy_pct'))} |")
    v = s["data"]["validation"]
    lines += [
        "",
        "## Data quality",
        "",
        f"- Rows in: {v['rows_in']}, rows used: {v['rows_out']}, dropped: {v['rows_dropped']}",
        *[f"- {k}: {n}" for k, n in v["issues"].items()],
        "- Dividends are not price-adjusted in v0.1 (returns slightly understated).",
        "",
        "## Order events",
        "",
        *([f"- {k}: {n}" for k, n in s["events"].items()] or ["- none"]),
        "",
        "## Assumptions",
        "",
        "- Signals use the close of day T; orders fill at the open of the first session after the bar's `available_at`.",
        f"- Slippage {out.config.execution.slippage_bps} bps per fill; circuit-locked bars block fills: "
        f"{out.config.execution.block_circuit_locked}.",
        f"- Costs: {out.config.costs.broker} equity-delivery tariff (brokerage, STT, exchange, SEBI, IPFT, stamp, DP, GST).",
        f"- Sizing: {out.config.risk.risk_per_trade_pct:.1%} of equity risked per trade to a "
        f"{out.config.risk.stop_atr_multiple}xATR stop, max {out.config.risk.max_positions} positions, "
        f"max {out.config.risk.max_position_pct:.0%} per position.",
        "",
        "![equity](equity.png)",
        "",
    ]
    return "\n".join(lines)


def write_report(out: ResearchOutput, runs_dir: str | Path = "runs") -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    folder = Path(runs_dir) / f"{out.config.name}_{stamp}_{out.summary['config_hash'][:8]}"
    folder.mkdir(parents=True, exist_ok=False)

    record = {"generated_at": datetime.now().isoformat(timespec="seconds"), **out.summary,
              "config": out.config.model_dump(mode="json")}
    (folder / "run.json").write_text(json.dumps(record, indent=2, default=str), encoding="utf-8")
    (folder / "config.yaml").write_text(yaml.safe_dump(out.config.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
    out.result.trades.to_csv(folder / "trades.csv", index=False)
    out.result.fills.to_csv(folder / "fills.csv", index=False)
    eq = out.result.equity.copy()
    eq["benchmark"] = out.benchmark.reindex(eq["trading_date"]).ffill().to_numpy()
    eq.to_csv(folder / "equity.csv", index=False)
    out.result.events.to_csv(folder / "events.csv", index=False)
    out.validation.issues.to_csv(folder / "validation_issues.csv", index=False)
    _plot(out, folder / "equity.png")
    (folder / "report.md").write_text(_markdown(out), encoding="utf-8")
    return folder
