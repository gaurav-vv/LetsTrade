"""NSE trading calendar.

Sessions are weekdays minus exchange holidays. Holidays come from a user-supplied
CSV (column `date`, optional `description`) downloaded from the NSE holiday list,
because the list changes every year. Special sessions (e.g. Muhurat trading on a
weekend) can be added via `extra_sessions`.

If no holiday file is given, `from_observed` builds the calendar from the dates
present in the data itself (the union across all symbols), which is the safest
default for detecting per-symbol gaps.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

import pandas as pd


class TradingCalendar:
    def __init__(self, sessions: Iterable[pd.Timestamp]):
        idx = pd.DatetimeIndex(pd.to_datetime(list(sessions))).normalize().unique().sort_values()
        self._sessions = idx

    @classmethod
    def from_holidays(
        cls,
        start: str | pd.Timestamp,
        end: str | pd.Timestamp,
        holidays: Iterable[str | pd.Timestamp] = (),
        extra_sessions: Iterable[str | pd.Timestamp] = (),
    ) -> "TradingCalendar":
        days = pd.bdate_range(start, end)
        hol = pd.DatetimeIndex(pd.to_datetime(list(holidays))).normalize()
        extra = pd.DatetimeIndex(pd.to_datetime(list(extra_sessions))).normalize()
        return cls(days.difference(hol).union(extra))

    @classmethod
    def from_holiday_file(
        cls, path: str | Path, start: str | pd.Timestamp, end: str | pd.Timestamp
    ) -> "TradingCalendar":
        hol = pd.read_csv(path)
        return cls.from_holidays(start, end, hol["date"])

    @classmethod
    def from_observed(cls, bars: pd.DataFrame) -> "TradingCalendar":
        return cls(bars["trading_date"].unique())

    @property
    def sessions(self) -> pd.DatetimeIndex:
        return self._sessions

    def between(self, start: pd.Timestamp, end: pd.Timestamp) -> pd.DatetimeIndex:
        s = self._sessions
        return s[(s >= pd.Timestamp(start)) & (s <= pd.Timestamp(end))]

    def is_session(self, day: pd.Timestamp) -> bool:
        return pd.Timestamp(day).normalize() in self._sessions

    def next_session(self, day: pd.Timestamp) -> pd.Timestamp | None:
        pos = self._sessions.searchsorted(pd.Timestamp(day).normalize(), side="right")
        return self._sessions[pos] if pos < len(self._sessions) else None

    def __len__(self) -> int:
        return len(self._sessions)
