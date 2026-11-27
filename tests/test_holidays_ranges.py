import json
from datetime import datetime
from pathlib import Path

import pandas as pd

from backend.data import holidays as hol
from backend.intraday import range_score
from backend.live.kotak_neo import IST, market_open


def test_parse_official_and_load(tmp_path):
    js = {"CM": [{"tradingDate": "24-Nov-2026", "description": "Guru Nanak"}, {"tradingDate": "25-Dec-2026", "description": "Christmas"}],
          "FO": [{"tradingDate": "24-Nov-2026", "description": "Guru Nanak"}]}
    df = hol.parse_official(js)
    assert list(df["date"]) == ["2026-11-24", "2026-12-25"]
    (tmp_path / "data/nse").mkdir(parents=True)
    df.to_csv(tmp_path / hol.OFFICIAL, index=False)
    pd.DataFrame({"date": ["2026-10-20"], "note": ["found"]}).to_csv(tmp_path / hol.FOUND, index=False)
    got = hol.load(tmp_path)
    assert {"2026-11-24", "2026-12-25", "2026-10-20"} <= got
    assert not market_open(datetime(2026, 11, 24, 11, 0, tzinfo=IST), got)
    assert market_open(datetime(2026, 11, 25, 11, 0, tzinfo=IST), got)


def test_range_save_and_score(tmp_path):
    snap = {"mode": "live", "date": "2026-11-26", "times": ["9:45", "14:15"], "by_time": {
        "9:45": [{"symbol": "AAA", "price": 100, "range": {"hour": {"50": [99, 101], "80": [98, 102], "90": [97, 103]},
                                                           "close": {"50": [99, 101], "80": [95, 105], "90": [90, 110]}}}],
        "14:15": [{"symbol": "AAA", "price": 104, "range": {"hour": {"50": [103.5, 104.5], "80": [103, 105], "90": [102, 106]},
                                                            "close": {"50": [103.5, 104.5], "80": [103, 105], "90": [102, 106]}}}]}}
    p = range_score.save_day(snap, tmp_path)
    assert p and json.loads(p.read_text())["by_time"]["9:45"][0]["s"] == "AAA"
    # candles: 10:40 close 101.5 (hour after 9:45), 15:10 close 104 (by 15:15)
    t = pd.to_datetime(["2026-11-26 10:40", "2026-11-26 15:10"])
    d = tmp_path / "data/intraday/5min"
    d.mkdir(parents=True)
    pd.DataFrame({"t": t, "close": [101.5, 104.0]}).to_parquet(d / "AAA.parquet")
    out = range_score.score(tmp_path, tmp_path / "state")
    r = out["days"]["2026-11-26"]
    # 9:45 "next hour" is checked on the 10:40 candle (101.5); 14:15 "next hour" on the 15:10 candle (104)
    assert r["hour"]["50"] == [1, 2] and r["hour"]["80"] == [2, 2]
    assert r["close"]["80"] == [2, 2] and r["close"]["50"] == [1, 2]
    s = range_score.summary(out)
    assert s["all"]["days"] == 1 and s["months"][0]["month"] == "2026-11"


def test_range_waits_for_candles(tmp_path):
    snap = {"mode": "live", "date": "2026-11-27", "times": ["9:45"], "by_time": {"9:45": [{"symbol": "BBB", "price": 1, "range": {"close": {"80": [0, 2]}}}]}}
    range_score.save_day(snap, tmp_path)
    assert range_score.score(tmp_path, tmp_path / "state")["days"] == {}
