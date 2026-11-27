"""Position sizing: fixed-fractional risk with hard caps.

qty = floor(equity * risk_per_trade / stop_distance), then capped by:
- max position value (max_position_pct * equity)
- available cash after estimated buy costs
- liquidity (max_volume_participation * last known volume)
"""

from __future__ import annotations

import math

from backend.backtesting.costs import compute_costs
from backend.core.config import CostConfig


def size_position(
    equity: float,
    cash: float,
    price: float,
    stop_distance: float,
    risk_per_trade_pct: float,
    max_position_pct: float,
    last_volume: float,
    max_volume_participation: float,
    cost_cfg: CostConfig,
) -> int:
    if price <= 0 or equity <= 0 or cash <= 0:
        return 0
    if not (stop_distance > 0) or math.isnan(stop_distance):
        return 0
    qty = math.floor(equity * risk_per_trade_pct / stop_distance)
    qty = min(qty, math.floor(equity * max_position_pct / price))
    if last_volume > 0 and not math.isnan(last_volume):
        qty = min(qty, math.floor(last_volume * max_volume_participation))
    else:
        return 0
    # Cash constraint including buy-side costs.
    while qty > 0 and qty * price + compute_costs("buy", qty * price, cost_cfg).total > cash:
        qty = math.floor(qty * 0.99) if qty > 100 else qty - 1
    return max(qty, 0)
