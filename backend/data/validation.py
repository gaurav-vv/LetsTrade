"""Validation of normalized daily bars.

Principle: invalid data is reported and excluded, never silently "fixed".
Every issue is recorded with symbol, date and reason so it shows up in the run report.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from backend.data.calendar import TradingCalendar

# A move larger than this (close-to-close) with no corporate action is flagged.
DEFAULT_JUMP_THRESHOLD = 0.35


@dataclass
class ValidationReport:
    issues: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(columns=["symbol", "trading_date", "check", "severity", "detail"])
    )
    rows_in: int = 0
    rows_out: int = 0

    @property
    def errors(self) -> pd.DataFrame:
        return self.issues[self.issues["severity"] == "error"]

    @property
    def warnings(self) -> pd.DataFrame:
        return self.issues[self.issues["severity"] == "warning"]

    def count(self, check: str) -> int:
        return int((self.issues["check"] == check).sum())

    def summary(self) -> dict:
        by_check = self.issues.groupby(["check", "severity"]).size()
        return {
            "rows_in": self.rows_in,
            "rows_out": self.rows_out,
            "rows_dropped": self.rows_in - self.rows_out,
            "issues": {f"{c}:{s}": int(n) for (c, s), n in by_check.items()},
        }


def _issue(frame: pd.DataFrame, check: str, severity: str, detail) -> pd.DataFrame:
    out = frame[["symbol", "trading_date"]].copy()
    out["check"] = check
    out["severity"] = severity
    out["detail"] = detail if isinstance(detail, str) else detail.astype("str").to_numpy()
    return out


def validate_bars(
    bars: pd.DataFrame,
    calendar: TradingCalendar | None = None,
    corporate_action_dates: pd.DataFrame | None = None,
    jump_threshold: float = DEFAULT_JUMP_THRESHOLD,
) -> tuple[pd.DataFrame, ValidationReport]:
    """Validate bars. Returns (clean_bars, report).

    Errors drop the row: duplicates (all copies), non-finite/non-positive prices,
    OHLC invariant violations, negative volume.
    Warnings keep the row: zero volume, missing sessions, unexplained price jumps.
    """
    report = ValidationReport(rows_in=len(bars))
    parts: list[pd.DataFrame] = []
    df = bars.reset_index(drop=True)
    bad = pd.Series(False, index=df.index)

    # 1. Duplicate (symbol, date): ambiguous, drop all copies.
    dup = df.duplicated(["symbol", "trading_date"], keep=False)
    if dup.any():
        parts.append(_issue(df[dup], "duplicate_bar", "error", "duplicate symbol/date"))
        bad |= dup

    # 2. Non-finite or non-positive prices.
    prices = df[["open", "high", "low", "close"]]
    nonpos = ~np.isfinite(prices).all(axis=1) | (prices <= 0).any(axis=1)
    if nonpos.any():
        parts.append(_issue(df[nonpos], "invalid_price", "error", "missing, non-finite or <= 0 price"))
        bad |= nonpos

    # 3. OHLC invariants: low <= open, close <= high and low <= high.
    ok = nonpos == False  # noqa: E712 - elementwise
    viol = ok & (
        (df["low"] > df["high"])
        | (df["open"] > df["high"])
        | (df["open"] < df["low"])
        | (df["close"] > df["high"])
        | (df["close"] < df["low"])
    )
    if viol.any():
        parts.append(_issue(df[viol], "ohlc_invariant", "error", "OHLC outside low/high range"))
        bad |= viol

    # 4. Volume.
    vol_bad = ~np.isfinite(df["volume"]) | (df["volume"] < 0)
    if vol_bad.any():
        parts.append(_issue(df[vol_bad], "invalid_volume", "error", "missing or negative volume"))
        bad |= vol_bad
    zero_vol = (df["volume"] == 0) & ~bad
    if zero_vol.any():
        parts.append(_issue(df[zero_vol], "zero_volume", "warning", "no trades recorded"))

    clean = df[~bad].sort_values(["symbol", "trading_date"]).reset_index(drop=True)

    # 5. Missing sessions within each symbol's own first..last range.
    if calendar is not None and len(clean):
        rows = []
        for sym, g in clean.groupby("symbol", sort=True):
            expected = calendar.between(g["trading_date"].min(), g["trading_date"].max())
            missing = expected.difference(pd.DatetimeIndex(g["trading_date"]))
            rows.extend((sym, d) for d in missing)
        if rows:
            miss = pd.DataFrame(rows, columns=["symbol", "trading_date"])
            parts.append(_issue(miss, "missing_session", "warning", "no bar on a trading session"))

    # 6. Unexplained close-to-close jumps (likely an unadjusted split/bonus or bad tick).
    if len(clean):
        prev = clean.groupby("symbol")["close"].shift(1)
        ret = clean["close"] / prev - 1
        jump = ret.abs() > jump_threshold
        if corporate_action_dates is not None and len(corporate_action_dates):
            ca = corporate_action_dates[["symbol", "ex_date"]].rename(columns={"ex_date": "trading_date"})
            ca = ca.assign(_ca=True)
            m = clean[["symbol", "trading_date"]].merge(ca, on=["symbol", "trading_date"], how="left")
            jump &= ~m["_ca"].fillna(False).astype(bool).to_numpy()
        if jump.any():
            parts.append(
                _issue(clean[jump], "price_jump", "warning", (ret[jump] * 100).round(1).astype(str) + "%")
            )

    if parts:
        report.issues = pd.concat(parts, ignore_index=True).sort_values(
            ["symbol", "trading_date", "check"], kind="mergesort"
        ).reset_index(drop=True)
    report.rows_out = len(clean)
    return clean, report
