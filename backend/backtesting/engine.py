"""Daily event-driven backtester (long-only, cash equity delivery).

Daily cycle for session d:
  1. Pending SELL orders fill at d's open (unless lower-circuit locked / data not yet available).
  2. Pending BUY orders fill at d's open, ranked by score, subject to max positions,
     upper-circuit locks, liquidity and position sizing.
  3. Intraday ATR stops are checked against d's low (including positions opened today).
  4. Positions are marked to market at d's close.
  5. Decisions at d's close (exits, then new entries) become pending orders, which may
     only execute at a session whose open is at/after the signal bar's `available_at`.

The engine works in corporate-action-adjusted prices/quantities. Traded VALUE is the
same in adjusted and raw terms, so percentage costs and P&L are correct; share counts
before a split are expressed in post-split units.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from backend.backtesting.costs import COST_FIELDS, CostBreakdown, compute_costs
from backend.backtesting.execution import (
    buy_price,
    is_lower_circuit_locked,
    is_upper_circuit_locked,
    sell_price,
    stop_fill,
)
from backend.core.config import CostConfig, ExecutionConfig, RiskConfig
from backend.data.schema import MARKET_OPEN_TIME, ist_time_on
from backend.risk.position_sizing import size_position

P = "adj_"


@dataclass
class _Position:
    trade_id: int
    symbol: str
    qty: int
    entry_price: float
    entry_date: pd.Timestamp
    entry_signal_date: pd.Timestamp
    entry_cost: float
    stop: float
    stop_distance: float
    sessions_held: int = 0


@dataclass
class _Order:
    symbol: str
    signal_date: pd.Timestamp
    not_before: pd.Timestamp
    reason: str = ""
    score: float = 0.0
    atr: float = float("nan")
    last_volume: float = float("nan")


@dataclass
class BacktestResult:
    trades: pd.DataFrame
    fills: pd.DataFrame
    equity: pd.DataFrame
    events: pd.DataFrame
    initial_capital: float
    meta: dict = field(default_factory=dict)

    @property
    def closed_trades(self) -> pd.DataFrame:
        return self.trades[self.trades["status"] == "closed"]


def run_backtest(
    bars: pd.DataFrame,
    signals: pd.DataFrame,
    costs: CostConfig,
    execution: ExecutionConfig,
    risk: RiskConfig,
) -> BacktestResult:
    required = [f"{P}open", f"{P}high", f"{P}low", f"{P}close", f"{P}volume", "atr_14", "avg_turnover_20", "available_at"]
    missing = [c for c in required if c not in bars.columns]
    if missing:
        raise KeyError(f"backtest needs columns {missing} (run adjustment + add_features first)")

    df = bars.merge(signals[["symbol", "trading_date", "entry", "exit", "score"]], on=["symbol", "trading_date"], how="left")
    df["entry"] = df["entry"].fillna(False).astype(bool)
    df["exit"] = df["exit"].fillna(False).astype(bool)
    df["score"] = df["score"].fillna(0.0)
    for col in (f"{P}upper_band", f"{P}lower_band"):
        if col not in df.columns:
            df[col] = float("nan")

    by_date: dict[pd.Timestamp, dict[str, pd.Series]] = {}
    for d, g in df.sort_values(["trading_date", "symbol"]).groupby("trading_date", sort=True):
        by_date[d] = {row["symbol"]: row for _, row in g.iterrows()}
    dates = sorted(by_date)

    cash = float(risk.initial_capital)
    positions: dict[str, _Position] = {}
    pending_sells: dict[str, _Order] = {}
    pending_buys: list[_Order] = []
    last_close: dict[str, float] = {}

    trades: list[dict] = []
    fills: list[dict] = []
    equity_rows: list[dict] = []
    events: list[dict] = []
    next_trade_id = 1
    next_fill_id = 1

    def event(sym, d, kind, detail=""):
        events.append({"symbol": sym, "trading_date": d, "event": kind, "detail": detail})

    def record_fill(trade_id, sym, side, signal_date, fill_date, price, qty, cb: CostBreakdown, reason):
        nonlocal next_fill_id
        row = {
            "fill_id": next_fill_id,
            "trade_id": trade_id,
            "symbol": sym,
            "side": side,
            "signal_date": signal_date,
            "fill_date": fill_date,
            "price": round(price, 4),
            "qty": qty,
            "value": round(price * qty, 2),
            **{k: getattr(cb, k) for k in COST_FIELDS},
            "total_cost": cb.total,
            "reason": reason,
        }
        fills.append(row)
        next_fill_id += 1

    def close_position(pos: _Position, d, price, signal_date, reason):
        nonlocal cash
        value = price * pos.qty
        cb = compute_costs("sell", value, costs)
        cash += value - cb.total
        record_fill(pos.trade_id, pos.symbol, "sell", signal_date, d, price, pos.qty, cb, reason)
        entry_value = pos.entry_price * pos.qty
        gross = value - entry_value
        total_cost = pos.entry_cost + cb.total
        net = gross - total_cost
        trades.append(
            {
                "trade_id": pos.trade_id,
                "symbol": pos.symbol,
                "status": "closed",
                "entry_signal_date": pos.entry_signal_date,
                "entry_date": pos.entry_date,
                "entry_price": round(pos.entry_price, 4),
                "qty": pos.qty,
                "entry_value": round(entry_value, 2),
                "entry_cost": round(pos.entry_cost, 2),
                "stop_price": round(pos.stop, 4),
                "exit_signal_date": signal_date,
                "exit_date": d,
                "exit_price": round(price, 4),
                "exit_value": round(value, 2),
                "exit_cost": round(cb.total, 2),
                "exit_reason": reason,
                "gross_pnl": round(gross, 2),
                "total_cost": round(total_cost, 2),
                "net_pnl": round(net, 2),
                "net_return_pct": net / (entry_value + pos.entry_cost),
                "r_multiple": net / (pos.qty * pos.stop_distance) if pos.stop_distance > 0 else float("nan"),
                "hold_sessions": pos.sessions_held,
            }
        )
        del positions[pos.symbol]
        pending_sells.pop(pos.symbol, None)

    for d in dates:
        day = by_date[d]
        open_time = ist_time_on(d, MARKET_OPEN_TIME)

        # 1. Sells at the open.
        for sym, order in list(pending_sells.items()):
            bar = day.get(sym)
            if bar is None or open_time < order.not_before:
                continue
            if execution.block_circuit_locked and is_lower_circuit_locked(bar, last_close.get(sym)):
                event(sym, d, "sell_blocked_lower_circuit", "retry next session")
                continue
            close_position(positions[sym], d, sell_price(bar[f"{P}open"], execution.slippage_bps), order.signal_date, order.reason)

        # 2. Buys at the open, best score first.
        still_pending: list[_Order] = []
        for order in sorted(pending_buys, key=lambda o: (-o.score, o.symbol)):
            sym = order.symbol
            bar = day.get(sym)
            if bar is None:
                event(sym, d, "buy_dropped_no_bar", "no bar on execution session")
                continue
            if open_time < order.not_before:
                still_pending.append(order)
                continue
            if sym in positions:
                event(sym, d, "buy_dropped_already_held")
                continue
            if len(positions) >= risk.max_positions:
                event(sym, d, "buy_dropped_max_positions")
                continue
            if execution.block_circuit_locked and is_upper_circuit_locked(bar, last_close.get(sym)):
                event(sym, d, "buy_blocked_upper_circuit")
                continue
            price = buy_price(bar[f"{P}open"], execution.slippage_bps)
            equity_now = cash + sum(p.qty * last_close.get(s, p.entry_price) for s, p in positions.items())
            stop_distance = risk.stop_atr_multiple * order.atr
            qty = size_position(
                equity=equity_now,
                cash=cash,
                price=price,
                stop_distance=stop_distance,
                risk_per_trade_pct=risk.risk_per_trade_pct,
                max_position_pct=risk.max_position_pct,
                last_volume=order.last_volume,
                max_volume_participation=execution.max_volume_participation,
                cost_cfg=costs,
            )
            if qty <= 0:
                event(sym, d, "buy_dropped_size_zero", "insufficient cash/risk budget/liquidity")
                continue
            value = price * qty
            cb = compute_costs("buy", value, costs)
            cash -= value + cb.total
            tid = next_trade_id
            next_trade_id += 1
            positions[sym] = _Position(
                trade_id=tid,
                symbol=sym,
                qty=qty,
                entry_price=price,
                entry_date=d,
                entry_signal_date=order.signal_date,
                entry_cost=cb.total,
                stop=price - stop_distance,
                stop_distance=stop_distance,
            )
            record_fill(tid, sym, "buy", order.signal_date, d, price, qty, cb, "entry")
        pending_buys = still_pending

        # 3. Intraday stops.
        for sym, pos in list(positions.items()):
            bar = day.get(sym)
            if bar is None:
                continue
            fill = stop_fill(bar[f"{P}open"], bar[f"{P}low"], pos.stop, execution.slippage_bps)
            if fill is None:
                continue
            if execution.block_circuit_locked and is_lower_circuit_locked(bar, last_close.get(sym)):
                event(sym, d, "stop_blocked_lower_circuit")
                continue
            close_position(pos, d, fill, d, "stop")

        # 4. Mark to market.
        for sym, bar in day.items():
            last_close[sym] = float(bar[f"{P}close"])
        for sym, pos in positions.items():
            if sym in day:
                pos.sessions_held += 1
        pos_value = sum(p.qty * last_close[s] for s, p in positions.items())
        equity_rows.append(
            {
                "trading_date": d,
                "cash": round(cash, 2),
                "positions_value": round(pos_value, 2),
                "equity": round(cash + pos_value, 2),
                "n_positions": len(positions),
            }
        )

        # 5. Decisions at the close.
        for sym, pos in positions.items():
            bar = day.get(sym)
            if bar is None or sym in pending_sells:
                continue
            reason = ""
            if bar["exit"]:
                reason = "signal_exit"
            elif risk.max_hold_days is not None and pos.sessions_held >= risk.max_hold_days:
                reason = "max_hold"
            if reason:
                pending_sells[sym] = _Order(sym, d, bar["available_at"], reason=reason)

        queued = {o.symbol for o in pending_buys}
        for sym, bar in day.items():
            if not bar["entry"] or sym in positions or sym in queued:
                continue
            atr_v = bar["atr_14"]
            if pd.isna(atr_v) or atr_v <= 0:
                event(sym, d, "entry_skipped_no_atr")
                continue
            turnover = bar["avg_turnover_20"]
            if pd.isna(turnover) or turnover < execution.min_avg_turnover:
                event(sym, d, "entry_skipped_illiquid", f"avg_turnover_20={turnover}")
                continue
            pending_buys.append(
                _Order(
                    sym,
                    d,
                    bar["available_at"],
                    reason="entry",
                    score=float(bar["score"]),
                    atr=float(atr_v),
                    last_volume=float(bar[f"{P}volume"]),
                )
            )

    # Open positions at the end are reported, not force-closed.
    for sym, pos in positions.items():
        mark = last_close.get(sym, pos.entry_price)
        entry_value = pos.entry_price * pos.qty
        gross = (mark - pos.entry_price) * pos.qty
        trades.append(
            {
                "trade_id": pos.trade_id,
                "symbol": sym,
                "status": "open",
                "entry_signal_date": pos.entry_signal_date,
                "entry_date": pos.entry_date,
                "entry_price": round(pos.entry_price, 4),
                "qty": pos.qty,
                "entry_value": round(entry_value, 2),
                "entry_cost": round(pos.entry_cost, 2),
                "stop_price": round(pos.stop, 4),
                "exit_signal_date": pd.NaT,
                "exit_date": pd.NaT,
                "exit_price": round(mark, 4),
                "exit_value": round(mark * pos.qty, 2),
                "exit_cost": 0.0,
                "exit_reason": "open_at_end",
                "gross_pnl": round(gross, 2),
                "total_cost": round(pos.entry_cost, 2),
                "net_pnl": round(gross - pos.entry_cost, 2),
                "net_return_pct": (gross - pos.entry_cost) / (entry_value + pos.entry_cost),
                "r_multiple": (gross - pos.entry_cost) / (pos.qty * pos.stop_distance) if pos.stop_distance > 0 else float("nan"),
                "hold_sessions": pos.sessions_held,
            }
        )

    trade_cols = [
        "trade_id", "symbol", "status", "entry_signal_date", "entry_date", "entry_price", "qty", "entry_value",
        "entry_cost", "stop_price", "exit_signal_date", "exit_date", "exit_price", "exit_value", "exit_cost",
        "exit_reason", "gross_pnl", "total_cost", "net_pnl", "net_return_pct", "r_multiple", "hold_sessions",
    ]
    fill_cols = ["fill_id", "trade_id", "symbol", "side", "signal_date", "fill_date", "price", "qty", "value",
                 *COST_FIELDS, "total_cost", "reason"]
    trades_df = pd.DataFrame(trades, columns=trade_cols).sort_values("trade_id").reset_index(drop=True)
    fills_df = pd.DataFrame(fills, columns=fill_cols)
    equity_df = pd.DataFrame(equity_rows, columns=["trading_date", "cash", "positions_value", "equity", "n_positions"])
    events_df = pd.DataFrame(events, columns=["symbol", "trading_date", "event", "detail"])
    return BacktestResult(trades_df, fills_df, equity_df, events_df, float(risk.initial_capital))


def equity_series(result: BacktestResult) -> pd.Series:
    return result.equity.set_index("trading_date")["equity"]
