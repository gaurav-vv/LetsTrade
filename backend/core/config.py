"""Typed run configuration.

Every backtest is fully described by a RunConfig. The config is hashed and stored
with the results so any run can be reproduced exactly.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.core.hashing import hash_obj


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DataConfig(_Strict):
    prices: Path = Field(description="CSV or Parquet file of daily bars in the normalized schema")
    corporate_actions: Path | None = None
    holidays: Path | None = Field(
        default=None,
        description="CSV with column `date` (NSE holiday list). If omitted, sessions are "
        "inferred from the union of dates in the data.",
    )
    benchmark: Path | None = Field(
        default=None,
        description="CSV/Parquet with trading_date + close for the benchmark index. "
        "If omitted, an equal-weight buy-and-hold of the universe is used.",
    )
    benchmark_name: str = "BENCHMARK"
    symbols: list[str] | None = Field(default=None, description="Restrict to these symbols")
    universe_file: Path | None = Field(default=None, description="Text/CSV file with one symbol per line (or a Symbol column)")


class CostConfig(_Strict):
    """Indian equity delivery cost model.

    Defaults follow Dhan's published equity-delivery tariff (dhan.co/pricing, checked 2026-10).
    Statutory rates change; re-verify against your contract notes before trusting results.
    All *_pct fields are fractions (0.001 = 0.1%).
    """

    broker: str = "dhan"
    brokerage_pct: float = 0.0          # Dhan delivery: zero brokerage
    brokerage_max_per_order: float = 0.0
    stt_buy_pct: float = 0.001          # 0.1% delivery, buy side
    stt_sell_pct: float = 0.001         # 0.1% delivery, sell side
    exchange_txn_pct: float = 0.000030699  # NSE 0.0030699%
    sebi_fee_pct: float = 0.000001      # 0.0001% (Rs 10 / crore)
    ipft_pct: float = 0.000000001       # 0.0000001%
    stamp_duty_buy_pct: float = 0.00015  # 0.015% on buy
    gst_pct: float = 0.18               # on brokerage + exchange + SEBI + IPFT (+ DP)
    dp_charge_per_sell: float = 12.5    # per ISIN per sell day, + GST
    round_stt_stamp_to_rupee: bool = True
    multiplier: float = Field(default=1.0, ge=0, description="Stress test: scale all costs")


class ExecutionConfig(_Strict):
    slippage_bps: float = Field(default=10.0, ge=0, description="Applied against you on every fill")
    block_circuit_locked: bool = True
    max_volume_participation: float = Field(default=0.02, gt=0, le=1)
    min_avg_turnover: float = Field(default=5e7, ge=0, description="20-day avg traded value (Rs)")


class RiskConfig(_Strict):
    initial_capital: float = Field(default=300_000.0, gt=0)
    risk_per_trade_pct: float = Field(default=0.01, gt=0, le=0.1)
    max_position_pct: float = Field(default=0.20, gt=0, le=1)
    max_positions: int = Field(default=5, ge=1)
    stop_atr_multiple: float = Field(default=2.0, gt=0)
    max_hold_days: int | None = Field(default=None, ge=1)


class StrategyConfig(_Strict):
    name: Literal["ema_trend", "random_entry"] = "ema_trend"
    params: dict[str, Any] = Field(default_factory=dict)


class SplitConfig(_Strict):
    """Chronological split. The holdout is excluded unless explicitly unlocked."""

    in_sample_end: date
    out_of_sample_end: date
    unlock_holdout: bool = False


class BaselineConfig(_Strict):
    random_runs: int = Field(default=20, ge=0)
    random_entry_prob: float = Field(default=0.02, gt=0, lt=1)
    random_hold_days: int = Field(default=10, ge=1)


class IntelligenceConfig(_Strict):
    """Meta-model + confidence gate settings (swing horizon)."""

    horizon_days: int = Field(default=10, ge=1, le=60, description="Sessions held after next-open entry")
    stop_atr_multiple: float = Field(default=2.0, gt=0)
    target_r_multiple: float = Field(default=2.0, gt=0, description="Suggested target as a multiple of risk")
    model: Literal["auto", "vote", "logistic", "gbm"] = "auto"
    validation_months: int = Field(default=18, ge=3, description="Last N months of in-sample used for calibration/gate")
    min_gate_coverage: float = Field(default=0.03, gt=0, lt=1)
    min_gate_signals: int = Field(default=20, ge=1)
    max_signals_per_day: int = Field(default=5, ge=1)
    down_regime_extra_prob: float = Field(default=0.05, ge=0, le=0.5)
    dedup_threshold: float = Field(default=0.7, gt=0, le=1)


class RunConfig(_Strict):
    name: str = "baseline"
    seed: int = 42
    start: date | None = None
    data: DataConfig
    costs: CostConfig = CostConfig()
    execution: ExecutionConfig = ExecutionConfig()
    risk: RiskConfig = RiskConfig()
    strategy: StrategyConfig = StrategyConfig()
    split: SplitConfig
    baseline: BaselineConfig = BaselineConfig()
    intelligence: IntelligenceConfig = IntelligenceConfig()
    risk_free_rate: float = Field(default=0.0, ge=0, description="Annual, for Sharpe/Sortino")

    @model_validator(mode="after")
    def _check_split(self) -> "RunConfig":
        if self.split.out_of_sample_end <= self.split.in_sample_end:
            raise ValueError("split.out_of_sample_end must be after split.in_sample_end")
        if self.start and self.start >= self.split.in_sample_end:
            raise ValueError("start must be before split.in_sample_end")
        return self

    def config_hash(self) -> str:
        return hash_obj(self.model_dump(mode="json"))

    def with_updates(self, **changes: Any) -> "RunConfig":
        data = self.model_dump()
        data.update(changes)
        return RunConfig.model_validate(data)


def load_config(path: str | Path) -> RunConfig:
    path = Path(path)
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    # Resolve data paths relative to the project root (cwd), as written in the YAML.
    return RunConfig.model_validate(raw)
