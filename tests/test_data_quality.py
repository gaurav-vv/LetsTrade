import pandas as pd
import pytest

from backend.data.calendar import TradingCalendar
from backend.data.corporate_actions import adjust_for_corporate_actions, normalize_corporate_actions
from backend.data.schema import SchemaError, normalize_bars
from backend.data.validation import validate_bars
from tests.conftest import make_bars

GOOD = [(100, 102, 99, 101), (101, 103, 100, 102), (102, 104, 101, 103), (103, 105, 102, 104)]


def test_clean_data_has_no_issues():
    clean, rep = validate_bars(make_bars(GOOD))
    assert len(clean) == 4 and rep.issues.empty


def test_duplicate_bars_dropped():
    bars = make_bars(GOOD)
    bars = pd.concat([bars, bars.iloc[[1]]], ignore_index=True)
    clean, rep = validate_bars(bars)
    assert rep.count("duplicate_bar") == 2
    assert len(clean) == 3  # both copies removed


def test_ohlc_violation_and_invalid_prices():
    bad = [(100, 98, 99, 101), (0, 1, 0, 1), (101, 103, 100, 102), (float("nan"), 104, 101, 103)]
    clean, rep = validate_bars(make_bars(bad))
    assert rep.count("ohlc_invariant") == 1
    assert rep.count("invalid_price") == 2
    assert len(clean) == 1


def test_volume_checks():
    bars = make_bars(GOOD)
    bars.loc[0, "volume"] = -5
    bars.loc[1, "volume"] = 0
    clean, rep = validate_bars(bars)
    assert rep.count("invalid_volume") == 1
    assert rep.count("zero_volume") == 1
    assert len(clean) == 3  # zero volume is only a warning


def test_missing_sessions_against_calendar():
    bars = make_bars(GOOD).drop(index=[1, 2])
    cal = TradingCalendar.from_holidays("2024-01-01", "2024-01-31")
    _, rep = validate_bars(bars, calendar=cal)
    assert rep.count("missing_session") == 2


def test_holiday_is_not_missing():
    bars = make_bars(GOOD).drop(index=[1])  # 2024-01-02 removed
    cal = TradingCalendar.from_holidays("2024-01-01", "2024-01-31", holidays=["2024-01-02"])
    _, rep = validate_bars(bars, calendar=cal)
    assert rep.count("missing_session") == 0


def test_price_jump_flagged_unless_corporate_action():
    prices = [(100, 101, 99, 100), (100, 101, 99, 100), (20, 21, 19, 20)]
    bars = make_bars(prices)
    _, rep = validate_bars(bars)
    assert rep.count("price_jump") == 1
    ca = normalize_corporate_actions(pd.DataFrame([{"symbol": "AAA", "ex_date": bars.loc[2, "trading_date"],
                                                    "action": "split", "ratio_from": 10, "ratio_to": 2}]))
    _, rep2 = validate_bars(bars, corporate_action_dates=ca)
    assert rep2.count("price_jump") == 0


def test_schema_requires_columns():
    with pytest.raises(SchemaError):
        normalize_bars(pd.DataFrame({"symbol": ["A"], "close": [1.0]}))


def test_available_at_default_is_evening_ist():
    bars = make_bars(GOOD)
    # 18:30 IST == 13:00 UTC on the trading date
    assert bars.loc[0, "available_at"] == pd.Timestamp("2024-01-01 13:00", tz="UTC")


def test_split_adjustment_makes_series_continuous():
    prices = [(500, 505, 495, 500), (500, 505, 495, 500), (100, 101, 99, 100), (101, 102, 100, 101)]
    bars = make_bars(prices)
    ca = normalize_corporate_actions(pd.DataFrame([{"symbol": "AAA", "ex_date": bars.loc[2, "trading_date"],
                                                    "action": "split", "ratio_from": 10, "ratio_to": 2}]))
    adj = adjust_for_corporate_actions(bars, ca)
    assert adj["adj_close"].tolist() == pytest.approx([100, 100, 100, 101])
    assert adj["close"].tolist() == [500, 500, 100, 101]  # raw untouched
    assert adj.loc[0, "adj_volume"] == pytest.approx(bars.loc[0, "volume"] * 5)
    # traded value preserved
    assert adj.loc[0, "adj_close"] * adj.loc[0, "adj_volume"] == pytest.approx(500 * bars.loc[0, "volume"])


def test_bonus_adjustment():
    prices = [(200, 201, 199, 200), (100, 101, 99, 100)]
    bars = make_bars(prices)
    ca = normalize_corporate_actions(pd.DataFrame([{"symbol": "AAA", "ex_date": bars.loc[1, "trading_date"],
                                                    "action": "bonus", "ratio_from": 1, "ratio_to": 1}]))
    adj = adjust_for_corporate_actions(bars, ca)
    assert adj.loc[0, "adj_close"] == pytest.approx(100)  # 1:1 bonus halves history


def test_dividend_not_price_adjusted_and_unknown_action_rejected():
    bars = make_bars(GOOD)
    ca = normalize_corporate_actions(pd.DataFrame([{"symbol": "AAA", "ex_date": bars.loc[2, "trading_date"],
                                                    "action": "dividend", "amount": 5}]))
    assert adjust_for_corporate_actions(bars, ca)["adj_factor"].eq(1).all()
    with pytest.raises(ValueError):
        normalize_corporate_actions(pd.DataFrame([{"symbol": "AAA", "ex_date": "2024-01-01", "action": "merger"}]))


def test_calendar_next_session():
    cal = TradingCalendar.from_holidays("2024-01-01", "2024-01-10", holidays=["2024-01-08"])
    assert cal.next_session(pd.Timestamp("2024-01-05")) == pd.Timestamp("2024-01-09")  # Fri -> skip Mon holiday
