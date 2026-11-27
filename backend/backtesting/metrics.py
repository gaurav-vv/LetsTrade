"""Performance metrics. All returns are net of the modelled costs."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

TRADING_DAYS = 252


def _clean(x: float) -> float | None:
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return float(x)


def drawdown(equity: pd.Series) -> pd.Series:
    peak = equity.cummax()
    return equity / peak - 1.0


def max_drawdown_duration(equity: pd.Series) -> int:
    """Longest run of sessions spent below a previous peak."""
    under = (equity < equity.cummax()).to_numpy()
    longest = run = 0
    for u in under:
        run = run + 1 if u else 0
        longest = max(longest, run)
    return int(longest)


def equity_metrics(equity: pd.Series, risk_free_rate: float = 0.0) -> dict:
    equity = equity.dropna()
    if len(equity) < 2 or equity.iloc[0] <= 0:
        return {"sessions": int(len(equity))}
    rets = equity.pct_change().dropna()
    years = len(rets) / TRADING_DAYS
    total = equity.iloc[-1] / equity.iloc[0] - 1
    cagr = (1 + total) ** (1 / years) - 1 if years > 0 and total > -1 else float("nan")
    rf_daily = (1 + risk_free_rate) ** (1 / TRADING_DAYS) - 1
    excess = rets - rf_daily
    vol = rets.std(ddof=1) * math.sqrt(TRADING_DAYS)
    sharpe = excess.mean() / rets.std(ddof=1) * math.sqrt(TRADING_DAYS) if rets.std(ddof=1) > 0 else float("nan")
    downside = np.sqrt((np.minimum(excess, 0) ** 2).mean()) * math.sqrt(TRADING_DAYS)
    sortino = excess.mean() * TRADING_DAYS / downside if downside > 0 else float("nan")
    dd = drawdown(equity)
    return {
        "sessions": int(len(equity)),
        "start": str(equity.index[0].date()),
        "end": str(equity.index[-1].date()),
        "total_return": _clean(total),
        "cagr": _clean(cagr),
        "ann_volatility": _clean(vol),
        "sharpe": _clean(sharpe),
        "sortino": _clean(sortino),
        "max_drawdown": _clean(dd.min()),
        "max_drawdown_sessions": max_drawdown_duration(equity),
        "calmar": _clean(cagr / abs(dd.min())) if dd.min() < 0 else None,
    }


def trade_metrics(trades: pd.DataFrame, seed: int = 0, n_boot: int = 2000) -> dict:
    closed = trades[trades["status"] == "closed"] if "status" in trades.columns else trades
    n = len(closed)
    if n == 0:
        return {"trades": 0}
    pnl = closed["net_pnl"]
    rets = closed["net_return_pct"]
    wins, losses = pnl[pnl > 0], pnl[pnl <= 0]
    gross_win, gross_loss = wins.sum(), -losses.sum()
    out = {
        "trades": int(n),
        "win_rate": _clean(len(wins) / n),
        "avg_win": _clean(wins.mean()) if len(wins) else None,
        "avg_loss": _clean(losses.mean()) if len(losses) else None,
        "expectancy_rupees": _clean(pnl.mean()),
        "expectancy_pct": _clean(rets.mean()),
        "expectancy_r": _clean(closed["r_multiple"].mean()),
        "profit_factor": _clean(gross_win / gross_loss) if gross_loss > 0 else None,
        "net_pnl": _clean(pnl.sum()),
        "total_costs": _clean(closed["total_cost"].sum()),
        "costs_pct_of_gross_profit": _clean(closed["total_cost"].sum() / gross_win) if gross_win > 0 else None,
        "avg_hold_sessions": _clean(closed["hold_sessions"].mean()),
        "turnover": _clean((closed["entry_value"] + closed["exit_value"]).sum()),
        "exit_reasons": {k: int(v) for k, v in closed["exit_reason"].value_counts().sort_index().items()},
    }
    # Bootstrap 95% CI of mean net return per trade.
    if n >= 10:
        rng = np.random.default_rng(seed)
        arr = rets.to_numpy()
        boots = arr[rng.integers(0, n, size=(n_boot, n))].mean(axis=1)
        out["expectancy_pct_ci95"] = [_clean(np.percentile(boots, 2.5)), _clean(np.percentile(boots, 97.5))]
    else:
        out["expectancy_pct_ci95"] = None
    out["low_sample_warning"] = n < 100
    return out


def exposure(equity_df: pd.DataFrame) -> float | None:
    if not len(equity_df):
        return None
    return _clean((equity_df["n_positions"] > 0).mean())


def benchmark_metrics(strategy_equity: pd.Series, benchmark_close: pd.Series, risk_free_rate: float = 0.0) -> dict:
    bench = benchmark_close.reindex(strategy_equity.index).ffill().dropna()
    if len(bench) < 2:
        return {"available": False}
    strat = strategy_equity.reindex(bench.index)
    bm = equity_metrics(bench, risk_free_rate)
    sm = equity_metrics(strat, risk_free_rate)
    sr, br = strat.pct_change().dropna(), bench.pct_change().dropna()
    beta = sr.cov(br) / br.var() if br.var() > 0 else float("nan")
    return {
        "available": True,
        "benchmark": bm,
        "excess_total_return": _clean((sm.get("total_return") or 0) - (bm.get("total_return") or 0)),
        "excess_cagr": _clean((sm.get("cagr") or 0) - (bm.get("cagr") or 0))
        if sm.get("cagr") is not None and bm.get("cagr") is not None
        else None,
        "beta": _clean(beta),
        "correlation": _clean(sr.corr(br)),
    }
