from __future__ import annotations

from typing import Any

from backend.strategies.base import SIGNAL_COLUMNS, Strategy
from backend.strategies.random_entry import RandomEntryStrategy
from backend.strategies.trend_following import EmaTrendStrategy

REGISTRY: dict[str, type[Strategy]] = {
    EmaTrendStrategy.name: EmaTrendStrategy,
    RandomEntryStrategy.name: RandomEntryStrategy,
}


def build_strategy(name: str, params: dict[str, Any] | None = None) -> Strategy:
    if name not in REGISTRY:
        raise ValueError(f"unknown strategy '{name}'; available: {sorted(REGISTRY)}")
    return REGISTRY[name](**(params or {}))


__all__ = ["REGISTRY", "SIGNAL_COLUMNS", "Strategy", "build_strategy", "EmaTrendStrategy", "RandomEntryStrategy"]
