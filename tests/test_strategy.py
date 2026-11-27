import numpy as np
import pandas as pd

from backend.data.providers.nse_events import event_features, parse_ban, parse_board_meetings
from backend.intraday.strategy import FuturesCosts, _first_exit, select, simulate
from backend.intraday.tester import Costs


def _day(prices, start="2026-01-05 09:15"):
    t = pd.date_range(start, periods=len(prices), freq="5min")
    o = np.array([p[0] for p in prices], float)
    return pd.DataFrame({"t": t, "open": o, "high": [p[1] for p in prices], "low": [p[2] for p in prices],
                         "close": [p[3] for p in prices], "volume": 1000})


def test_futures_costs_cheaper_than_cash_intraday():
    assert 0.0005 < FuturesCosts().round_trip() < Costs().round_trip()


def test_first_exit_long_stop_target_and_ties():
    o = np.array([1.0, 1.0, 1.0]); last = 1.003
    # target touched on candle 1
    assert abs(_first_exit(o, np.array([1.002, 1.012, 1.0]), np.array([0.999, 0.998, 0.99]), last, 0.995, 1.01, True) - 0.01) < 1e-12
    # same candle touches both -> stop (conservative)
    assert abs(_first_exit(o, np.array([1.02, 1.0, 1.0]), np.array([0.99, 1.0, 1.0]), last, 0.995, 1.01, True) + 0.005) < 1e-12
    # nothing touched -> 15:15 close
    assert abs(_first_exit(o, np.full(3, 1.004), np.full(3, 0.997), last, 0.995, 1.01, True) - 0.003) < 1e-12
    # gap through the stop -> exit at the (worse) open
    assert abs(_first_exit(np.array([1.0, 0.98]), np.array([1.0, 0.985]), np.array([0.999, 0.97]), 0.98, 0.995, 1.01, True) + 0.02) < 1e-12


def test_first_exit_short_mirror():
    o = np.ones(2)
    r = _first_exit(o, np.array([1.001, 1.0]), np.array([0.999, 0.985]), 0.99, 1.005, 0.99, False)
    assert abs(r - 0.01) < 1e-12


def test_simulate_uses_next_candle_open_and_squareoff():
    n = 72  # 09:15 .. 15:10
    prices = [(100.0, 100.2, 99.9, 100.0)] * n
    prices[6] = (101.0, 101.1, 100.9, 101.0)  # 09:45 candle (entry for decision 09:40)
    df = _day(prices)
    assert df["t"].iloc[-1].strftime("%H%M") == "1510"
    s = pd.DataFrame({"symbol": ["X"], "date": [pd.Timestamp("2026-01-05")], "hm": [940]})
    g = simulate({"X": df}, s)
    assert abs(g.loc[0, "g_long_close"] - (100.0 / 101.0 - 1)) < 1e-12  # entry at 101 open, exit 100 close
    assert g.loc[0, "g_short_close"] > 0


def test_select_respects_cap_ban_and_one_per_stock():
    d = pd.DataFrame({"date": pd.Timestamp("2026-01-05"), "hm": [940, 940, 940, 1010, 1010, 1040],
                      "symbol": ["A", "B", "C", "A", "D", "E"], "ev_ban": [0, 1, 0, 0, 0, 0]})
    p = np.array([0.9, 0.95, 0.8, 0.99, 0.7, 0.9])
    t = select(d, p, 0.75, max_per_day=3)
    assert list(t["symbol"]) == ["A", "C", "E"]  # B banned, A only once, D below line, cap 3


def test_board_meetings_and_ban_parsing():
    bm = parse_board_meetings([{"bm_symbol": "abc", "bm_date": "10-Jan-2026", "bm_purpose": "To consider Financial Results",
                                "bm_desc": "", "bm_timestamp": "02-Jan-2026 18:00:00"}])
    assert bm.iloc[0]["symbol"] == "ABC" and bool(bm.iloc[0]["results"])
    assert parse_ban(b"Securities in Ban For Trade Date 23-OCT-2026:\n1,AMBUJACEM\n2,SAIL\n", None) == ["AMBUJACEM", "SAIL"]


def test_event_features_point_in_time(tmp_path):
    ev = tmp_path / "data/nse/events"
    ev.mkdir(parents=True)
    pd.DataFrame({"symbol": ["A", "A"], "date": pd.to_datetime(["2026-01-10", "2026-01-20"]),
                  "announced": pd.to_datetime(["2026-01-02 18:00", "2026-01-20 12:00"]),  # 2nd announced intraday -> unknown
                  "results": [True, True]}).to_parquet(ev / "board_meetings.parquet")
    s = pd.DataFrame({"symbol": "A", "date": pd.to_datetime(["2026-01-08", "2026-01-10", "2026-01-12", "2026-01-20"])})
    f = event_features(s, tmp_path).set_index("date")
    assert f.loc["2026-01-08", "ev_days_to_results"] == 2
    assert f.loc["2026-01-10", "ev_results_today"] == 1
    assert f.loc["2026-01-12", "ev_results_prev"] == 1
    assert f.loc["2026-01-20", "ev_results_today"] == 0
