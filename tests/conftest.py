from __future__ import annotations

import pandas as pd
import pytest

from backend.core.config import CostConfig, ExecutionConfig, RiskConfig
from backend.data.corporate_actions import adjust_for_corporate_actions
from backend.data.schema import normalize_bars


def make_bars(prices, symbol="AAA", start="2024-01-01", volume=1_000_000.0) -> pd.DataFrame:
    """prices: list of (open, high, low, close). Returns normalized bars on business days."""
    dates = pd.bdate_range(start, periods=len(prices))
    df = pd.DataFrame(prices, columns=["open", "high", "low", "close"])
    df.insert(0, "symbol", symbol)
    df.insert(1, "trading_date", dates)
    df["volume"] = volume
    return normalize_bars(df, source="test")


def engine_bars(prices, symbol="AAA", start="2024-01-01", atr=1.0, volume=1_000_000.0) -> pd.DataFrame:
    """Bars ready for the engine: adjusted columns + the features the engine needs."""
    bars = adjust_for_corporate_actions(make_bars(prices, symbol, start, volume), None)
    bars["atr_14"] = atr
    bars["avg_turnover_20"] = 1e10
    return bars


def signals_for(bars: pd.DataFrame, entries=(), exits=()) -> pd.DataFrame:
    """Signals by positional day index."""
    sig = bars[["symbol", "trading_date"]].copy()
    sig["entry"] = False
    sig["exit"] = False
    sig["score"] = 1.0
    sig.loc[sig.index[list(entries)], "entry"] = True
    sig.loc[sig.index[list(exits)], "exit"] = True
    return sig


@pytest.fixture
def zero_costs() -> CostConfig:
    return CostConfig(stt_buy_pct=0, stt_sell_pct=0, exchange_txn_pct=0, sebi_fee_pct=0, ipft_pct=0,
                      stamp_duty_buy_pct=0, dp_charge_per_sell=0)


@pytest.fixture
def no_slip() -> ExecutionConfig:
    return ExecutionConfig(slippage_bps=0, min_avg_turnover=0)


@pytest.fixture
def risk_cfg() -> RiskConfig:
    return RiskConfig(initial_capital=100_000, risk_per_trade_pct=0.01, max_position_pct=1.0,
                      max_positions=3, stop_atr_multiple=2.0)


@pytest.fixture(scope="session")
def sample_dir(tmp_path_factory):
    from backend.data.synthetic import write_sample

    folder = tmp_path_factory.mktemp("sample_data")
    return write_sample(folder)


@pytest.fixture(scope="session")
def sample_cfg(sample_dir):
    from backend.core.config import load_config

    cfg = load_config("configs/sample.yaml")
    data = cfg.data.model_copy(update={"prices": sample_dir["prices"], "corporate_actions": sample_dir["corporate_actions"],
                                       "holidays": sample_dir["holidays"], "benchmark": sample_dir["benchmark"]})
    return cfg.model_copy(update={"data": data, "baseline": cfg.baseline.model_copy(update={"random_runs": 2})})


@pytest.fixture(scope="session")
def sample_features(sample_cfg):
    from backend.intelligence.workflow import features_for

    return features_for(sample_cfg)
