import pandas as pd
import pytest

from backend.backtesting.costs import COST_FIELDS
from backend.backtesting.engine import run_backtest
from backend.core.config import CostConfig, RiskConfig
from backend.data.schema import IST
from tests.conftest import engine_bars, signals_for


def rising(n=12, base=100.0):
    """Day i: open = base + i, high = open + 1, low = open - 1, close = open."""
    return [(base + i, base + i + 1, base + i - 1, base + i) for i in range(n)]


def test_signal_executes_at_next_session_open(zero_costs, no_slip, risk_cfg):
    bars = engine_bars(rising())
    res = run_backtest(bars, signals_for(bars, entries=[2]), zero_costs, no_slip, risk_cfg)
    buy = res.fills.iloc[0]
    assert buy["signal_date"] == bars.loc[2, "trading_date"]
    assert buy["fill_date"] == bars.loc[3, "trading_date"]
    assert buy["price"] == pytest.approx(103.0)  # day-3 open, not day-2 close
    assert buy["qty"] == 500  # 1% of 1L risk / (2 x ATR 1)


def test_no_fill_before_data_is_available(zero_costs, no_slip, risk_cfg):
    bars = engine_bars(rising())
    # Pretend day-2 data only arrives at 10:00 IST on day 4 (after day 4's open).
    late = (bars.loc[4, "trading_date"] + pd.Timedelta(hours=10)).tz_localize(IST).tz_convert("UTC")
    bars.loc[2, "available_at"] = late
    res = run_backtest(bars, signals_for(bars, entries=[2]), zero_costs, no_slip, risk_cfg)
    assert res.fills.iloc[0]["fill_date"] == bars.loc[5, "trading_date"]
    assert (res.fills["fill_date"] > res.fills["signal_date"]).all()


def test_signal_on_last_bar_never_fills(zero_costs, no_slip, risk_cfg):
    bars = engine_bars(rising(6))
    res = run_backtest(bars, signals_for(bars, entries=[5]), zero_costs, no_slip, risk_cfg)
    assert res.fills.empty and res.trades.empty


def test_upper_circuit_blocks_buy(zero_costs, no_slip, risk_cfg):
    prices = rising()
    prices[3] = (110.0, 110.0, 110.0, 110.0)  # locked at upper band
    bars = engine_bars(prices)
    res = run_backtest(bars, signals_for(bars, entries=[2]), zero_costs, no_slip, risk_cfg)
    assert res.fills.empty
    assert "buy_blocked_upper_circuit" in res.events["event"].tolist()


def test_circuit_blocking_can_be_disabled(zero_costs, risk_cfg):
    from backend.core.config import ExecutionConfig

    prices = rising()
    prices[3] = (110.0, 110.0, 110.0, 110.0)
    bars = engine_bars(prices)
    ex = ExecutionConfig(slippage_bps=0, min_avg_turnover=0, block_circuit_locked=False)
    res = run_backtest(bars, signals_for(bars, entries=[2]), zero_costs, ex, risk_cfg)
    buys = res.fills[res.fills["side"] == "buy"]
    assert len(buys) == 1 and buys.iloc[0]["price"] == pytest.approx(110.0)


def test_lower_circuit_delays_sell(zero_costs, no_slip, risk_cfg):
    prices = rising()
    prices[6] = (104.5, 104.5, 104.5, 104.5)  # locked below previous close 105
    bars = engine_bars(prices)
    res = run_backtest(bars, signals_for(bars, entries=[2], exits=[5]), zero_costs, no_slip, risk_cfg)
    t = res.closed_trades.iloc[0]
    assert t["exit_date"] == bars.loc[7, "trading_date"]
    assert t["exit_price"] == pytest.approx(107.0)
    assert "sell_blocked_lower_circuit" in res.events["event"].tolist()


def test_signal_exit_at_next_open(zero_costs, no_slip, risk_cfg):
    bars = engine_bars(rising())
    res = run_backtest(bars, signals_for(bars, entries=[2], exits=[5]), zero_costs, no_slip, risk_cfg)
    t = res.closed_trades.iloc[0]
    assert t["exit_date"] == bars.loc[6, "trading_date"] and t["exit_price"] == pytest.approx(106.0)
    assert t["exit_reason"] == "signal_exit"
    assert t["net_pnl"] == pytest.approx((106 - 103) * 500)


def test_stop_fills_at_gap_open(zero_costs, no_slip, risk_cfg):
    prices = rising()
    prices[5] = (95.0, 96.0, 94.0, 95.5)  # gaps below stop (103 - 2 = 101)
    bars = engine_bars(prices)
    res = run_backtest(bars, signals_for(bars, entries=[2]), zero_costs, no_slip, risk_cfg)
    t = res.closed_trades.iloc[0]
    assert t["exit_reason"] == "stop"
    assert t["exit_price"] == pytest.approx(95.0)
    assert t["r_multiple"] == pytest.approx((95 - 103) / 2)


def test_stop_fills_at_stop_price_intraday(zero_costs, no_slip, risk_cfg):
    prices = rising()
    prices[5] = (104.0, 105.0, 100.0, 104.0)  # low pierces stop 101
    bars = engine_bars(prices)
    res = run_backtest(bars, signals_for(bars, entries=[2]), zero_costs, no_slip, risk_cfg)
    assert res.closed_trades.iloc[0]["exit_price"] == pytest.approx(101.0)


def test_slippage_against_trader(zero_costs, risk_cfg):
    from backend.core.config import ExecutionConfig

    bars = engine_bars(rising())
    ex = ExecutionConfig(slippage_bps=50, min_avg_turnover=0)
    res = run_backtest(bars, signals_for(bars, entries=[2], exits=[5]), zero_costs, ex, risk_cfg)
    buy, sell = res.fills.iloc[0], res.fills.iloc[1]
    assert buy["price"] == pytest.approx(103 * 1.005)
    assert sell["price"] == pytest.approx(106 * 0.995)


def test_max_positions_and_ranking(zero_costs, no_slip):
    a, b = engine_bars(rising(), "AAA"), engine_bars(rising(), "BBB")
    bars = pd.concat([a, b], ignore_index=True)
    sig = signals_for(bars, entries=[2, 12 + 2])
    sig.loc[sig["symbol"] == "BBB", "score"] = 5.0  # BBB ranked first
    risk = RiskConfig(initial_capital=100_000, max_positions=1, max_position_pct=0.5)
    res = run_backtest(bars, sig, zero_costs, no_slip, risk)
    assert res.fills["symbol"].tolist() == ["BBB"]
    assert "buy_dropped_max_positions" in res.events["event"].tolist()


def test_illiquid_entry_skipped(zero_costs, risk_cfg):
    from backend.core.config import ExecutionConfig

    bars = engine_bars(rising())
    bars["avg_turnover_20"] = 1e6
    res = run_backtest(bars, signals_for(bars, entries=[2]), zero_costs, ExecutionConfig(min_avg_turnover=5e7), risk_cfg)
    assert res.fills.empty
    assert "entry_skipped_illiquid" in res.events["event"].tolist()


def test_ledger_reconciles_with_real_costs(no_slip, risk_cfg):
    bars = engine_bars(rising(30))
    sig = signals_for(bars, entries=[2, 12], exits=[8, 20])
    res = run_backtest(bars, sig, CostConfig(), no_slip, risk_cfg)
    closed = res.closed_trades
    assert len(closed) == 2
    # Every fill's itemized costs sum to its total.
    assert (res.fills[COST_FIELDS].sum(axis=1).round(2) - res.fills["total_cost"]).abs().max() < 0.011
    # Trade costs == fill costs.
    assert closed["total_cost"].sum() == pytest.approx(res.fills["total_cost"].sum(), abs=0.02)
    # Final cash == initial + net P&L (no open positions).
    assert res.equity["cash"].iloc[-1] == pytest.approx(risk_cfg.initial_capital + closed["net_pnl"].sum(), abs=0.05)
    assert (closed["net_pnl"] == closed["gross_pnl"] - closed["total_cost"]).all()


def test_open_position_reported_not_closed(zero_costs, no_slip, risk_cfg):
    bars = engine_bars(rising())
    res = run_backtest(bars, signals_for(bars, entries=[2]), zero_costs, no_slip, risk_cfg)
    assert res.trades.iloc[0]["status"] == "open"
    assert res.closed_trades.empty
    assert res.equity["equity"].iloc[-1] == pytest.approx(100_000 + (111 - 103) * 500)


def test_max_hold_exit(zero_costs, no_slip):
    bars = engine_bars(rising())
    risk = RiskConfig(initial_capital=100_000, max_position_pct=0.5, max_hold_days=3)
    res = run_backtest(bars, signals_for(bars, entries=[2]), zero_costs, no_slip, risk)
    t = res.closed_trades.iloc[0]
    assert t["exit_reason"] == "max_hold" and t["hold_sessions"] == 3
    assert t["exit_date"] == bars.loc[6, "trading_date"]
