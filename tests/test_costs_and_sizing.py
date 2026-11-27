import pytest

from backend.backtesting.costs import compute_costs, estimate_round_trip_pct
from backend.core.config import CostConfig
from backend.risk.position_sizing import size_position

DHAN = CostConfig()


def test_buy_costs_hand_computed():
    # Rs 1,00,000 delivery buy on NSE with Dhan defaults
    cb = compute_costs("buy", 100_000, DHAN)
    assert cb.brokerage == 0
    assert cb.stt == 100            # 0.1%
    assert cb.exchange_txn == 3.07  # 0.0030699%
    assert cb.sebi_fee == 0.10      # 0.0001%
    assert cb.stamp_duty == 15      # 0.015% buy only
    assert cb.dp_charge == 0
    assert cb.gst == 0.57           # 18% of (0 + 3.07 + 0.10 + 0)
    assert cb.total == pytest.approx(118.74)


def test_sell_costs_hand_computed():
    cb = compute_costs("sell", 100_000, DHAN)
    assert cb.stt == 100
    assert cb.stamp_duty == 0
    assert cb.dp_charge == 12.5
    assert cb.gst == 2.82  # 18% of (3.07 + 0.10 + 12.5)
    assert cb.total == pytest.approx(118.49)


def test_round_trip_about_quarter_percent():
    assert estimate_round_trip_pct(100_000, DHAN) == pytest.approx(237.23 / 100_000)


def test_stt_rounded_to_rupee():
    assert compute_costs("buy", 10_450, DHAN).stt == 10   # 10.45 -> 10
    assert compute_costs("buy", 10_550, DHAN).stt == 11   # 10.55 -> 11


def test_multiplier_scales_costs():
    base = compute_costs("buy", 1_000_000, DHAN).total
    double = compute_costs("buy", 1_000_000, DHAN.model_copy(update={"multiplier": 2.0})).total
    assert double == pytest.approx(2 * base, rel=0.01)


def test_brokerage_cap():
    cfg = CostConfig(brokerage_pct=0.0003, brokerage_max_per_order=20)
    assert compute_costs("buy", 1_000_000, cfg).brokerage == 20
    assert compute_costs("buy", 10_000, cfg).brokerage == 3


def test_invalid_inputs():
    assert compute_costs("buy", 0, DHAN).total == 0
    with pytest.raises(ValueError):
        compute_costs("short", 100, DHAN)
    with pytest.raises(ValueError):
        compute_costs("buy", -1, DHAN)


def _size(**kw):
    args = dict(equity=100_000, cash=100_000, price=100, stop_distance=2, risk_per_trade_pct=0.01,
                max_position_pct=1.0, last_volume=1e9, max_volume_participation=1.0, cost_cfg=DHAN)
    args.update(kw)
    return size_position(**args)


def test_sizing_risk_based():
    assert _size() == 500  # 1% of 1L = 1000 risk / 2 per share


def test_sizing_caps():
    assert _size(max_position_pct=0.2) == 200          # 20,000 / 100
    assert _size(last_volume=1000, max_volume_participation=0.1) == 100
    q = _size(cash=10_000)
    assert q * 100 + compute_costs("buy", q * 100, DHAN).total <= 10_000
    assert _size(stop_distance=0) == 0
    assert _size(last_volume=0) == 0
