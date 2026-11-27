"""Event study: what happens after a signal, net of Indian costs?

For every signal on day t (decided at t's close):
  - entry at the open of the next bar whose open is after `available_at` (normally t+1),
    with slippage; skipped if that bar is upper-circuit locked or the stock is illiquid;
  - exit at the close of the bar `hold_days` sessions after entry (slippage applied);
  - net return = (exit*(1-costs_sell) - entry*(1+costs_buy)) / entry, using the
    round-trip percentage costs of a typical position size.
Overlapping signals in the same stock are de-duplicated (a new event only after the
previous one has exited), so one long trend can't be counted 20 times.

This measures the raw edge of a rule; portfolio effects are handled by the backtester.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from backend.backtesting.costs import compute_costs
from backend.core.config import CostConfig, ExecutionConfig


def cost_rates(cfg: CostConfig, position_value: float) -> tuple[float, float]:
    """(buy_rate, sell_rate) as fractions of trade value for a typical position."""
    buy = compute_costs("buy", position_value, cfg).total / position_value
    sell = compute_costs("sell", position_value, cfg).total / position_value
    return buy, sell


def event_returns(
    features: pd.DataFrame,
    signal: pd.Series,
    hold_days: int,
    costs: CostConfig,
    execution: ExecutionConfig,
    position_value: float = 50_000.0,
    deoverlap: bool = True,
) -> pd.DataFrame:
    """Return one row per event: symbol, signal_date, entry_date, exit_date, gross/net return."""
    df = features[["symbol", "trading_date", "adj_open", "adj_high", "adj_low", "adj_close",
                   "avg_turnover_20", "available_at"]].copy()
    df["signal"] = signal.reindex(df.index).fillna(False).to_numpy()
    buy_rate, sell_rate = cost_rates(costs, position_value)
    slip = execution.slippage_bps / 10_000.0
    out = []
    for sym, g in df.groupby("symbol", sort=True):
        g = g.reset_index(drop=True)
        sig_idx = np.flatnonzero(g["signal"].to_numpy())
        if len(sig_idx) == 0:
            continue
        o = g["adj_open"].to_numpy()
        h = g["adj_high"].to_numpy()
        lo = g["adj_low"].to_numpy()
        c = g["adj_close"].to_numpy()
        turn = g["avg_turnover_20"].to_numpy()
        dates = g["trading_date"].to_numpy()
        n = len(g)
        busy_until = -1
        for i in sig_idx:
            if deoverlap and i <= busy_until:
                continue
            e = i + 1
            x = e + hold_days - 1
            if x >= n:
                continue
            if not (turn[i] >= execution.min_avg_turnover):
                continue
            locked_up = (h[e] - lo[e]) <= 1e-9 * max(1.0, h[e]) and c[e] > c[i]
            if execution.block_circuit_locked and locked_up:
                continue
            entry = o[e] * (1 + slip)
            exit_ = c[x] * (1 - slip)
            gross = exit_ / entry - 1
            net = (exit_ * (1 - sell_rate) - entry * (1 + buy_rate)) / (entry * (1 + buy_rate))
            mae = lo[e : x + 1].min() / entry - 1
            out.append((sym, dates[i], dates[e], dates[x], gross, net, mae))
            busy_until = x
    cols = ["symbol", "signal_date", "entry_date", "exit_date", "gross_return", "net_return", "max_adverse"]
    return pd.DataFrame(out, columns=cols)


def baseline_returns(features: pd.DataFrame, hold_days: int, costs: CostConfig, execution: ExecutionConfig,
                     warmup_col: str = "ema_200") -> pd.DataFrame:
    """Unconditional baseline: 'buy any eligible stock on any day' with the same holding period."""
    every = features[warmup_col].notna() if warmup_col in features.columns else pd.Series(True, index=features.index)
    return event_returns(features, every, hold_days, costs, execution, deoverlap=False)
