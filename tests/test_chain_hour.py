import io
import json
import zipfile
from datetime import datetime

import numpy as np
import pandas as pd

from backend.intraday import chain, strategy
from backend.live import chain_recorder


def _bhav(tmp_path, d="20261023"):
    """Tiny new-format NSE F&O bhavcopy: one stock, futures at 100, strikes 90..110."""
    rows = [{"TckrSymb": "ABC", "FinInstrmTp": "STF", "XpryDt": "2026-10-27", "StrkPric": "", "OptnTp": "", "ClsPric": 100,
             "OpnIntrst": 1000, "ChngInOpnIntrst": 0, "TtlTradgVol": 10, "UndrlygPric": 100}]
    for k in range(90, 111, 5):
        ce_oi = 5000 if k == 105 else 1000   # call wall at 105 (resistance)
        pe_oi = 6000 if k == 95 else 1000    # put wall at 95 (support)
        rows.append({"TckrSymb": "ABC", "FinInstrmTp": "STO", "XpryDt": "2026-10-27", "StrkPric": k, "OptnTp": "CE",
                     "ClsPric": max(100 - k, 0) + 1, "OpnIntrst": ce_oi, "ChngInOpnIntrst": 100, "TtlTradgVol": 50, "UndrlygPric": 100})
        rows.append({"TckrSymb": "ABC", "FinInstrmTp": "STO", "XpryDt": "2026-10-27", "StrkPric": k, "OptnTp": "PE",
                     "ClsPric": max(k - 100, 0) + 1, "OpnIntrst": pe_oi, "ChngInOpnIntrst": 300, "TtlTradgVol": 60, "UndrlygPric": 100})
    p = tmp_path / f"BhavCopy_NSE_FO_0_0_0_{d}_F_0000.csv.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("x.csv", pd.DataFrame(rows).to_csv(index=False))
    return p


def test_chain_patterns_walls_pcr_maxpain(tmp_path):
    r = chain.day_rows(str(_bhav(tmp_path)))
    assert len(r) == 1
    r = r[0]
    assert r["symbol"] == "ABC" and r["ch_spot"] == 100
    assert abs(r["ch_call_wall"] - 0.05) < 1e-9 and abs(r["ch_put_wall"] + 0.05) < 1e-9
    assert abs(r["ch_wall_pos"] - 0.5) < 1e-9
    assert r["ch_pcr"] == 10000 / 9000
    assert r["ch_oi_tilt"] > 0  # more puts written than calls
    assert chain.max_pain(np.array([90.0, 100, 110]), np.array([0, 100.0, 0]), np.array([0, 100.0, 0])) == 100


def test_chain_update_and_now_features(tmp_path):
    _bhav(tmp_path, "20261022")
    _bhav(tmp_path, "20261023")
    out = tmp_path / "chain.parquet"
    t = chain.update(tmp_path, out, workers=1, log=lambda *a: None)
    assert len(t) == 2 and "ch_pcr_chg" in t and t["ch_pcr_chg"].iloc[1] == 0
    assert len(chain.update(tmp_path, out, workers=1, log=lambda *a: None)) == 2  # nothing new
    stock, _ = chain.tables(out)
    X = stock.iloc[[1]].copy()
    X["close"] = 104.0  # price moved up to just below the 105 call wall
    X = chain.add_now(X)
    assert abs(X["ch_call_wall_now"].iloc[0] - (105 / 104 - 1)) < 1e-9 and "ch_spot" not in X


def test_simulate_one_hour_hold():
    t = pd.date_range("2026-10-26 09:15", "2026-10-26 15:25", freq="5min")
    px = np.linspace(100, 110, len(t))
    c = pd.DataFrame({"t": t, "open": px, "high": px, "low": px, "close": px})
    s = pd.DataFrame({"symbol": ["A"], "date": [pd.Timestamp("2026-10-26")], "hm": [1010]})
    full = strategy.simulate({"A": c}, s)
    h1 = strategy.simulate({"A": c}, s, hold_bars=12, exits={"close": (None, None)})
    entry = px[12]  # 10:15 candle open
    assert abs(h1["g_long_close"].iloc[0] - (px[23] / entry - 1)) < 1e-9  # close of the 11:10 candle
    assert full["g_long_close"].iloc[0] > h1["g_long_close"].iloc[0] > 0
    assert h1["g_short_close"].iloc[0] == -h1["g_long_close"].iloc[0]


class _Neo:
    def option_chain(self, key, expiry, n):
        return {"spot": 22600, "expiry": "2026-10-27", "pcr": 0.9, "max_pain": 22600,
                "strikes": [{"strike": 22600, "ce": {"ltp": 80, "oi": 10, "volume": 5}, "pe": {"ltp": 70, "oi": 12, "volume": 6}}]}


def test_chain_recorder_once_per_slot(tmp_path):
    done = set()
    now = datetime(2026, 10, 27, 10, 17)
    assert chain_recorder.record(_Neo(), tmp_path, now, done) == 2
    assert chain_recorder.record(_Neo(), tmp_path, datetime(2026, 10, 27, 10, 19), done) == 0  # same 5-min slot
    assert chain_recorder.record(_Neo(), tmp_path, datetime(2026, 10, 27, 10, 20), done) == 2
    lines = (tmp_path / "data/live/chain/2026-10-27/NIFTY.jsonl").read_text().splitlines()
    assert len(lines) == 2 and json.loads(lines[0])["rows"][0] == [22600, 80, 10, 5, 70, 12, 6]
