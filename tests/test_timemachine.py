from datetime import datetime

import numpy as np
import pandas as pd

from backend.data.providers import news
from backend.live import papertrade as pt
from backend.live import timemachine as tm


def _candles(drift: float, days: int = 62, noise: float = 0.0005, seed: int = 1):
    rng = np.random.default_rng(seed)
    rows, px = [], 100.0
    for d in pd.bdate_range("2026-07-01", periods=days):
        for t in pd.date_range(f"{d.date()} 09:15", f"{d.date()} 15:25", freq="5min"):
            o = px
            c = o * (1 + drift + rng.normal(0, noise))
            rows.append((t, o, max(o, c) * 1.0002, min(o, c) * 0.9998, c))
            px = c
    return pd.DataFrame(rows, columns=["t", "open", "high", "low", "close"])


def test_odds_follow_the_stocks_own_behaviour():
    up = _candles(0.0004)
    last = up["t"].max().date()
    now = datetime.combine(last, datetime.min.time()).replace(hour=10, minute=12) + pd.Timedelta(days=1).to_pytimedelta()
    o = tm.odds(up, now, "BUY", 100.0, 99.0, 101.0, n=2000)
    assert o["available"] and o["sessions"] == 59 and o["from"] == "10:15"
    assert o["raw"]["target_first"] > 0.9 and o["stop_first"] < 0.05 and o["calibrated"]
    assert abs(o["target_first"] - (0.2 + 0.7 * (o["raw"]["target_first"] - 0.2))) < 1e-9
    assert abs(o["target_first"] + o["stop_first"] + o["neither"] - 1) < 1e-9
    assert o["history"]["days"] == 59 and o["history"]["target"] >= 55
    short = tm.odds(up, now, "SELL", 100.0, 101.0, 99.0, n=2000)
    assert short["raw"]["stop_first"] > 0.9
    s = tm.suggest(tm.odds(_candles(0.0, noise=0.002), now, "BUY", 100.0, None, None, n=2000), 100.0, True)
    assert s["stop"] < 100 < s["target"] and abs((s["target"] - 100) - 2 * (100 - s["stop"])) < 0.02


def test_odds_option_and_next_slot():
    c = _candles(0.0, noise=0.001)
    now = datetime.combine(c["t"].max().date(), datetime.min.time()) + pd.Timedelta(days=1, hours=11, minutes=2).to_pytimedelta()
    o = tm.odds_option(c, now, "BUY", "CE", 100.0, 1.2, 100.0, 3, 0.6, 2.4, n=2000)
    assert o["available"] and 0 < o["target_first"] < 1 and 0 < o["stop_first"] < 1 and o["iv"] > 0
    assert tm.next_slot(datetime(2026, 10, 28, 9, 0)) == 915 and tm.next_slot(datetime(2026, 10, 28, 9, 47)) == 950
    assert tm.next_slot(datetime(2026, 10, 28, 15, 12)) == 915
    assert tm.sessions_after(datetime(2026, 10, 28).date(), "2026-11-03") == 4


def test_risk_limits_block_and_pass(tmp_path):
    pt.reset(tmp_path, 1_000_000)
    pt.set_limits(tmp_path, {"max_loss_trade": 1000, "daily_loss": 5000, "max_trades": 2})
    now = datetime(2026, 10, 28, 10, 0)
    base = {"kind": "equity", "symbol": "INFY", "product": "MIS", "side": "BUY", "qty": 100, "order_type": "MARKET"}
    r = pt.submit(tmp_path, base, 1000.0, True, now, preview=True)
    assert r["risk"]["status"] == "BLOCK" and "add a stop loss" in r["risk"]["checks"][0]["msg"]
    r = pt.submit(tmp_path, base | {"sl": 980, "target": 1040}, 1000.0, True, now, preview=True)
    assert r["risk"]["status"] == "BLOCK" and "max qty 50" in r["risk"]["checks"][0]["msg"]  # 100 x 20 = 2000 > 1000
    ok = pt.submit(tmp_path, base | {"qty": 50, "sl": 980, "target": 1040}, 1000.0, True, now)
    assert ok["status"] == "filled" and ok["risk"]["rr"] == 2.0 and ok["risk"]["loss_at_stop"] == 1000
    assert pt.submit(tmp_path, base | {"qty": 40, "sl": 990}, 1000.0, True, now, day_pnl=-6000, preview=True)["risk"]["status"] == "BLOCK"
    pt.submit(tmp_path, base | {"symbol": "TCS", "qty": 10, "sl": 990}, 1000.0, True, now)
    third = pt.submit(tmp_path, base | {"symbol": "WIPRO", "qty": 10, "sl": 990}, 1000.0, True, now, preview=True)
    assert third["risk"]["status"] == "BLOCK" and "2 of 2" in third["risk"]["checks"][-1]["msg"]
    exit_ = pt.submit(tmp_path, base | {"side": "SELL", "qty": 50}, 1010.0, True, now, day_pnl=-9999)  # exits always allowed
    assert exit_["status"] == "filled"


def test_stop_fill_and_square_off_make_events(tmp_path):
    pt.reset(tmp_path, 1_000_000)
    now = datetime(2026, 10, 28, 10, 0)
    pt.submit(tmp_path, {"kind": "equity", "symbol": "INFY", "product": "MIS", "side": "BUY", "qty": 10, "order_type": "MARKET", "sl": 990, "target": 1030},
              1000.0, True, now)
    pt.process(tmp_path, lambda items: {pt.inst_key(i): 989.0 for i in items}, datetime(2026, 10, 28, 11, 0), True)
    ev = pt.load(tmp_path)["events"]
    assert ev[-1]["kind"] == "stop" and "Stop loss hit" in ev[-1]["text"] and "−₹110" in ev[-1]["text"]
    pt.submit(tmp_path, {"kind": "equity", "symbol": "TCS", "product": "MIS", "side": "BUY", "qty": 5, "order_type": "MARKET"}, 3000.0, True, now)
    pt.square_off(tmp_path, lambda p: 3010.0, datetime(2026, 10, 28, 15, 21))
    assert pt.load(tmp_path)["events"][-1]["kind"] == "squareoff"


def test_news_tags():
    assert news.tag("EPACK bags Rs 200 crore order from Voltas") == ["order win"]
    assert "results" in news.tag("Outcome of Board Meeting - Financial Results for the quarter ended Sep 2026")
    assert news.ROUTINE.search("Trading Window closure") and not news.ROUTINE.search("Acquisition of stake")
