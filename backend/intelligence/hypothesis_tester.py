"""Hypothesis Tester: runs every knowledge entry through the event study and grades it.

For each entry:
  1. Evaluate its rule on the feature frame (holdout already removed).
  2. Event study with costs -> net returns per event.
  3. Split by entry date into in-sample / out-of-sample.
  4. Stats: mean net return, win rate, date-clustered t-test (one-sided), bootstrap CI,
     excess over the unconditional baseline, per-regime results, Deflated Sharpe.
  5. Benjamini-Hochberg across ALL entries tested (in-sample p-values).
  6. Verdict:
       validated  - IS q < 0.10, OOS mean > 0 and > baseline, OOS events >= min, DSR > 0.9
       promising  - IS significant but OOS weak or too few events
       no_edge    - enough events, nothing significant
       negative   - significantly negative net return
       insufficient_data - fewer than min_events events
Every run is appended to the experiment log so failed ideas are never forgotten.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from backend.backtesting.event_study import baseline_returns, event_returns
from backend.backtesting.stats import benjamini_hochberg, bootstrap_ci, date_clustered_tstat, deflated_sharpe, sharpe_per_trade
from backend.core.config import RunConfig
from backend.core.hashing import hash_obj
from backend.knowledge import KnowledgeEntry, load_library
from backend.knowledge.rules import RuleCompiler, RuleError

VERDICTS = ["validated", "promising", "no_edge", "negative", "insufficient_data", "not_testable"]


@dataclass
class TesterSettings:
    min_events: int = 30
    min_oos_events: int = 15
    fdr_q: float = 0.10
    dsr_min: float = 0.90


def regime_labels(features: pd.DataFrame) -> pd.Series:
    up = features.get("market_uptrend")
    if up is None:
        return pd.Series("unknown", index=features.index)
    return up.map({1.0: "market_up", 0.0: "market_down"}).fillna("unknown")


def _summ(r: pd.Series) -> dict:
    r = r.dropna()
    if r.empty:
        return {"events": 0}
    return {
        "events": int(len(r)),
        "mean_net": float(r.mean()),
        "median_net": float(r.median()),
        "win_rate": float((r > 0).mean()),
    }


def test_entry(entry: KnowledgeEntry, features: pd.DataFrame, cfg: RunConfig, base_cache: dict,
               regimes: pd.Series, settings: TesterSettings) -> dict:
    res: dict = {
        "id": entry.id, "name": entry.name, "category": entry.category, "rule": entry.rule,
        "source": entry.source, "description": entry.description, "hold_days": entry.hold_days,
        "predicted_event": entry.predicted_event,
    }
    missing = [c for c in entry.requires if c not in features.columns or features[c].notna().sum() == 0]
    if missing:
        res.update(verdict="not_testable", reason=f"data not available: {missing}", events=0)
        return res
    try:
        signal = RuleCompiler(entry.rule, set(features.columns)).evaluate(features)
    except RuleError as exc:
        res.update(verdict="not_testable", reason=str(exc), events=0)
        return res

    ev = event_returns(features, signal, entry.hold_days, cfg.costs, cfg.execution)
    res["signals"] = int(signal.sum())
    res["events"] = int(len(ev))
    if len(ev) < settings.min_events:
        res.update(verdict="insufficient_data", reason=f"only {len(ev)} events (< {settings.min_events})")
        if len(ev):
            res["all"] = _summ(ev["net_return"])
        return res

    is_end = pd.Timestamp(cfg.split.in_sample_end)
    ev["segment"] = np.where(ev["entry_date"] <= is_end, "in_sample", "out_of_sample")
    reg = pd.Series(regimes.to_numpy(), index=pd.MultiIndex.from_frame(features[["symbol", "trading_date"]]))
    ev["regime"] = reg.reindex(pd.MultiIndex.from_frame(ev[["symbol", "signal_date"]])).to_numpy()

    if entry.hold_days not in base_cache:
        b = baseline_returns(features, entry.hold_days, cfg.costs, cfg.execution)
        b["segment"] = np.where(b["entry_date"] <= is_end, "in_sample", "out_of_sample")
        base_cache[entry.hold_days] = b
    base = base_cache[entry.hold_days]

    for seg in ("in_sample", "out_of_sample"):
        e = ev[ev["segment"] == seg]
        s = _summ(e["net_return"])
        if s["events"]:
            s.update(date_clustered_tstat(e["net_return"], e["signal_date"]))
            ci = bootstrap_ci(e["net_return"].to_numpy(), seed=cfg.seed)
            s["ci95"] = list(ci) if ci else None
            bmean = base.loc[base["segment"] == seg, "net_return"].mean()
            s["baseline_mean_net"] = float(bmean) if pd.notna(bmean) else None
            s["excess_vs_baseline"] = s["mean_net"] - s["baseline_mean_net"] if s["baseline_mean_net"] is not None else None
            s["sharpe_per_trade"] = sharpe_per_trade(e["net_return"])
        res[seg] = s
    res["all"] = _summ(ev["net_return"])
    res["by_regime"] = {k: _summ(g["net_return"]) for k, g in ev.groupby("regime")}
    res["_is_returns"] = ev.loc[ev["segment"] == "in_sample", "net_return"]
    res["_events"] = ev
    return res


def _verdict(r: dict, s: TesterSettings) -> tuple[str, str]:
    is_, oos = r.get("in_sample", {}), r.get("out_of_sample", {})
    q, dsr = r.get("q_value"), r.get("deflated_sharpe")
    if is_.get("events", 0) == 0:
        return "insufficient_data", "no in-sample events"
    if is_.get("t") is not None and is_["t"] < -2:
        return "negative", "significantly negative net return in-sample"
    sig = q is not None and q < s.fdr_q
    oos_ok = (
        oos.get("events", 0) >= s.min_oos_events
        and (oos.get("mean_net") or 0) > 0
        and (oos.get("excess_vs_baseline") or 0) > 0
    )
    if sig and oos_ok and dsr is not None and dsr >= s.dsr_min:
        return "validated", "significant after FDR, holds out-of-sample, beats baseline, survives Deflated Sharpe"
    if sig:
        why = []
        if not oos_ok:
            why.append("out-of-sample weak or too few events")
        if dsr is None or dsr < s.dsr_min:
            why.append(f"Deflated Sharpe {dsr if dsr is None else round(dsr, 2)} < {s.dsr_min}")
        return "promising", "in-sample significant but " + "; ".join(why)
    return "no_edge", "not significant after multiple-testing correction"


def run_knowledge_tests(cfg: RunConfig, features: pd.DataFrame, entries: list[KnowledgeEntry] | None = None,
                        settings: TesterSettings | None = None) -> dict:
    settings = settings or TesterSettings()
    entries = entries if entries is not None else load_library()
    regimes = regime_labels(features)
    base_cache: dict = {}
    results = [test_entry(e, features, cfg, base_cache, regimes, settings) for e in entries]

    tested = [r for r in results if "in_sample" in r]
    qs = benjamini_hochberg([r["in_sample"].get("p_one_sided") for r in tested])
    trial_sharpes = [r["in_sample"].get("sharpe_per_trade") for r in tested]
    for r, q in zip(tested, qs):
        r["q_value"] = q
        r["deflated_sharpe"] = deflated_sharpe(r["_is_returns"], trial_sharpes)
        r["verdict"], r["reason"] = _verdict(r, settings)

    events = {r["id"]: r.pop("_events") for r in results if "_events" in r}
    for r in results:
        r.pop("_is_returns", None)

    order = {v: i for i, v in enumerate(VERDICTS)}
    results.sort(key=lambda r: (order[r["verdict"]], -(r.get("out_of_sample", {}).get("mean_net") or -1)))
    counts = {v: sum(r["verdict"] == v for r in results) for v in VERDICTS}
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "config_hash": cfg.config_hash(),
        "library_hash": hash_obj([e.model_dump() for e in entries]),
        "settings": settings.__dict__,
        "split": {"in_sample_end": str(cfg.split.in_sample_end), "out_of_sample_end": str(cfg.split.out_of_sample_end)},
        "entries_tested": len(results),
        "verdict_counts": counts,
        "results": results,
        "_events": events,
    }


def _pct(x) -> str:
    return "n/a" if x is None else f"{x:+.2%}"


def leaderboard_markdown(report: dict) -> str:
    c = report["verdict_counts"]
    lines = [
        "# Knowledge leaderboard",
        "",
        "> Each technique is a hypothesis. Returns are net of Dhan delivery costs and slippage, entering at the next "
        "open and holding a fixed number of sessions. Not investment advice.",
        "",
        f"Tested {report['entries_tested']} techniques. " + ", ".join(f"{k}: {v}" for k, v in c.items() if v),
        "",
        "| # | Technique | Verdict | IS events | IS mean | q-value | OOS events | OOS mean | OOS vs baseline | DSR |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for i, r in enumerate(report["results"], 1):
        is_, oos = r.get("in_sample", {}), r.get("out_of_sample", {})
        q = r.get("q_value")
        dsr = r.get("deflated_sharpe")
        lines.append(
            f"| {i} | {r['name']} | {r['verdict']} | {is_.get('events', 0)} | {_pct(is_.get('mean_net'))} | "
            f"{'n/a' if q is None else f'{q:.3f}'} | {oos.get('events', 0)} | {_pct(oos.get('mean_net'))} | "
            f"{_pct(oos.get('excess_vs_baseline'))} | {'n/a' if dsr is None else f'{dsr:.2f}'} |"
        )
    lines += ["", "## Why each verdict", ""]
    for r in report["results"]:
        lines.append(f"- **{r['name']}** (`{r['rule']}`): {r['verdict']} - {r.get('reason', '')}. Source: {r['source']}")
    return "\n".join(lines) + "\n"


def write_knowledge_report(report: dict, out_dir: str | Path = "runs/knowledge", log_path: str | Path = "runs/experiment_log.jsonl") -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    public = {k: v for k, v in report.items() if not k.startswith("_")}
    (out_dir / "latest.json").write_text(json.dumps(public, indent=2, default=str), encoding="utf-8")
    (out_dir / "leaderboard.md").write_text(leaderboard_markdown(public), encoding="utf-8")
    events = report.get("_events", {})
    if events:
        allev = pd.concat([e.assign(knowledge_id=k) for k, e in events.items()], ignore_index=True)
        allev.to_csv(out_dir / "events.csv", index=False)
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as f:
        for r in public["results"]:
            f.write(json.dumps({
                "ts": public["generated_at"], "type": "knowledge_test", "id": r["id"], "verdict": r["verdict"],
                "config_hash": public["config_hash"], "library_hash": public["library_hash"],
                "is_mean": r.get("in_sample", {}).get("mean_net"), "oos_mean": r.get("out_of_sample", {}).get("mean_net"),
                "q": r.get("q_value"),
            }, default=str) + "\n")
    return out_dir
