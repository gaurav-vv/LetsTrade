"""Training data for the meta-model.

A *candidate* is a (symbol, date) where at least one testable knowledge entry fired,
the stock is liquid and indicators are warmed up. Each candidate gets:

- one 0/1 column per knowledge entry (did it fire?)  -> `k_<id>`
- context features (trend, momentum, volatility, regime, breadth)
- the outcome of the exact trade plan the app would suggest:
    buy next session's open (+slippage); stop = entry - stop_atr_multiple * ATR;
    exit at the stop (or the gap open if it gaps through) or at the close after
    `horizon_days` sessions; net of Dhan delivery costs.
  label = 1 if that net return > 0.

`exit_date` is kept so training rows whose outcome is not yet known at a cutoff can
be purged (prevents leakage across the train/validation/test boundary).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from backend.backtesting.event_study import cost_rates
from backend.core.config import RunConfig
from backend.knowledge import KnowledgeEntry
from backend.knowledge.rules import RuleCompiler, RuleError

CONTEXT_FEATURES = [
    "rsi_14", "rsi_2", "atr_pct", "ret_5d", "ret_20d", "ret_60d", "ret_250d", "dist_52w_high", "vol_ratio_20",
    "adx", "plus_di", "minus_di", "bb_pctb", "bb_width", "macd_hist", "stoch_k", "rel_strength_60",
    "breadth_above_200", "market_uptrend", "market_ret_60d", "volatility_20",
]


def testable_entries(entries: list[KnowledgeEntry], features: pd.DataFrame) -> list[KnowledgeEntry]:
    out = []
    cols = set(features.columns)
    for e in entries:
        if any(c not in cols or features[c].notna().sum() == 0 for c in e.requires):
            continue
        try:
            RuleCompiler(e.rule, cols)
        except RuleError:
            continue
        out.append(e)
    return out


def knowledge_flags(features: pd.DataFrame, entries: list[KnowledgeEntry]) -> pd.DataFrame:
    cols = set(features.columns)
    flags = {f"k_{e.id}": RuleCompiler(e.rule, cols).evaluate(features).astype("int8") for e in entries}
    return pd.DataFrame(flags, index=features.index)


def trade_outcomes(features: pd.DataFrame, rows: pd.Index, cfg: RunConfig) -> pd.DataFrame:
    """Outcome of the suggested trade plan for each candidate row (index into features)."""
    ic = cfg.intelligence
    H = ic.horizon_days
    buy_rate, sell_rate = cost_rates(cfg.costs, 50_000.0)
    slip = cfg.execution.slippage_bps / 10_000.0
    records: dict = {}
    for sym, g in features.groupby("symbol", sort=False):
        idx = g.index.intersection(rows)
        if idx.empty:
            continue
        pos = {ix: k for k, ix in enumerate(g.index)}
        o, h, lo, c = (g[f"adj_{x}"].to_numpy() for x in ("open", "high", "low", "close"))
        atr = g["atr_14"].to_numpy()
        dates = g["trading_date"].to_numpy()
        n = len(g)
        for ix in idx:
            i = pos[ix]
            e = i + 1
            if e >= n:
                continue
            locked = (h[e] - lo[e]) <= 1e-9 * max(1.0, h[e]) and c[e] > c[i]
            if cfg.execution.block_circuit_locked and locked:
                records[ix] = (pd.NaT, pd.NaT, np.nan, np.nan, np.nan, "blocked_upper_circuit")
                continue
            entry = o[e] * (1 + slip)
            stop = entry - ic.stop_atr_multiple * atr[i]
            last = min(e + H - 1, n - 1)
            exit_price, reason, x = None, None, None
            hit = np.flatnonzero(lo[e : last + 1] <= stop)
            if len(hit):
                j = e + int(hit[0])
                exit_price, reason, x = min(o[j], stop) * (1 - slip), "stop", j
            else:
                if e + H - 1 > n - 1:
                    continue  # outcome not known yet
                x = e + H - 1
                exit_price, reason = c[x] * (1 - slip), "horizon"
            net = (exit_price * (1 - sell_rate) - entry * (1 + buy_rate)) / (entry * (1 + buy_rate))
            records[ix] = (dates[e], dates[x], entry, exit_price, net, reason)
    cols = ["entry_date", "exit_date", "entry_price", "exit_price", "net_return", "exit_reason"]
    res = pd.DataFrame.from_dict(records, orient="index", columns=cols).reindex(rows)
    res["net_return"] = pd.to_numeric(res["net_return"], errors="coerce")
    res["entry_date"] = pd.to_datetime(res["entry_date"])
    res["exit_date"] = pd.to_datetime(res["exit_date"])
    return res


def build_candidates(features: pd.DataFrame, entries: list[KnowledgeEntry], cfg: RunConfig,
                     with_outcomes: bool = True) -> pd.DataFrame:
    flags = knowledge_flags(features, entries)
    any_fire = flags.sum(axis=1) > 0
    liquid = features["avg_turnover_20"] >= cfg.execution.min_avg_turnover
    warm = features["ema_200"].notna() & features["atr_14"].notna()
    mask = any_fire & liquid & warm
    base_cols = [c for c in ("symbol", "trading_date", "adj_close", "adj_volume", "atr_14", "regime") if c in features]
    ctx = [c for c in CONTEXT_FEATURES if c in features.columns]
    cand = pd.concat([features.loc[mask, base_cols + ctx], flags.loc[mask]], axis=1)
    cand["n_fired"] = flags.loc[mask].sum(axis=1)
    if with_outcomes:
        out = trade_outcomes(features, cand.index, cfg)
        cand = cand.join(out)
        cand["label"] = (cand["net_return"] > 0).astype("float64").where(cand["net_return"].notna())
    return cand


def dedup_clusters(flags: pd.DataFrame, threshold: float) -> dict[str, list[str]]:
    """Greedy clustering of knowledge flags by co-firing (Jaccard similarity).

    Returns {representative: [members]}. Representatives are the most frequent signals.
    """
    cols = [c for c in flags.columns if flags[c].sum() > 0]
    order = sorted(cols, key=lambda c: -int(flags[c].sum()))
    arr = {c: flags[c].to_numpy().astype(bool) for c in order}
    clusters: dict[str, list[str]] = {}
    assigned: set[str] = set()
    for c in order:
        if c in assigned:
            continue
        clusters[c] = [c]
        assigned.add(c)
        for d in order:
            if d in assigned:
                continue
            inter = np.logical_and(arr[c], arr[d]).sum()
            union = np.logical_or(arr[c], arr[d]).sum()
            if union and inter / union >= threshold:
                clusters[c].append(d)
                assigned.add(d)
    return clusters
