import numpy as np
import pandas as pd

from backend.intraday.data import clean
from backend.intraday.tester import Costs, evaluate, make_days, run, run_days, simulate


def _day_frame(date: str, opens: list[float], drift: float = 0.0) -> pd.DataFrame:
    t = pd.date_range(f"{date} 09:15", f"{date} 15:25", freq="5min")
    n = len(t)
    o = np.array(opens + [opens[-1]] * (n - len(opens)), float) * (1 + drift * np.arange(n))
    return pd.DataFrame({"t": t, "open": o, "high": o * 1.001, "low": o * 0.999, "close": o, "volume": 1000.0})


def test_costs_round_trip_is_realistic():
    c = Costs()
    rt = c.round_trip()
    assert 0.0010 < rt < 0.0020  # ~0.14% on Rs 1 lakh incl. slippage
    b = c.breakdown()
    assert abs(b["total"] - rt * 100_000) < 1e-6 and b["brokerage"] == 40


def test_clean_keeps_session_only():
    df = pd.DataFrame({"t": pd.to_datetime(["2026-01-05 09:10", "2026-01-05 09:15", "2026-01-05 15:25", "2026-01-05 15:30"]),
                       "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1})
    assert clean(df)["t"].dt.strftime("%H:%M").tolist() == ["09:15", "15:25"]


def test_simulate_stop_first_and_square_off():
    df = pd.concat([_day_frame("2026-01-05", [100]), _day_frame("2026-01-06", [100])])
    d = make_days("X", df)[0]
    # long, stop touched on entry candle (low 99.9 <= 99.95) and target above -> stop wins
    g, _, why = simulate(d, 1, 3, 99.95, 100.05)
    assert why == "stop" and g < 0
    # no stop/target -> squared off at 15:15 (close of 15:10 candle)
    g, j, why = simulate(d, 1, 3, None, None)
    assert why == "15:15 square-off" and d.hm[j] == 1510 and abs(g) < 1e-12


def test_no_lookahead_entry_is_next_open():
    # day 2 breaks above the opening range at 9:30 close; entry must be the 9:35 open
    d1 = _day_frame("2026-01-05", [100])
    d2 = _day_frame("2026-01-06", [100, 100, 100, 101, 102])
    trades = run_days(make_days("X", pd.concat([d1, d2])))
    orb = trades[trades["strategy"] == "orb15_long"]
    assert len(orb) == 1 and orb["entry_hm"].iloc[0] == 935
    assert (trades["net"] < trades["gross"]).all()  # costs always deducted


def test_full_run_and_verdicts_on_random_walk():
    rng = np.random.default_rng(1)
    frames = []
    for k, dt in enumerate(pd.bdate_range("2025-01-01", periods=120)):
        t = pd.date_range(f"{dt.date()} 09:15", f"{dt.date()} 15:25", freq="5min")
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.002, len(t))))
        o = np.r_[c[0], c[:-1]]
        frames.append(pd.DataFrame({"t": t, "open": o, "high": np.maximum(o, c) * 1.0005, "low": np.minimum(o, c) * 0.9995,
                                    "close": c, "volume": rng.integers(500, 5000, len(t)).astype(float)}))
    data = {"AAA": pd.concat(frames), "BBB": pd.concat(frames).assign(close=lambda x: x["close"] * 1.0)}
    trades, rep = run(data)
    assert len(trades) > 100 and rep["split_date"] and len(rep["results"]) == 19
    # random walk + costs: nothing should be validated
    assert rep["counts"]["validated"] == 0
    assert all(r["verdict"] in {"validated", "promising", "no_edge", "negative", "insufficient_data"} for r in rep["results"])
    again = evaluate(trades)
    assert again["counts"] == rep["counts"]
