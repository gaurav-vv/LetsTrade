from datetime import date, datetime

import numpy as np
import pandas as pd

from backend.intraday import paper, paper_extra as px


def _day(d, o920, c1520, base=100.0):
    t = pd.date_range(f"{d} 09:15", f"{d} 15:25", freq="5min")
    v = np.full(len(t), base)
    df = pd.DataFrame({"t": t, "open": v, "high": v, "low": v, "close": v, "volume": 1})
    df.loc[df["t"].dt.strftime("%H%M") == "0920", "open"] = o920
    df.loc[df["t"].dt.strftime("%H%M") == "1520", "close"] = c1520
    return df


def test_nights_and_signal():
    a = pd.concat([_day("2026-10-20", 100, 100), _day("2026-10-21", 102, 100), _day("2026-10-22", 99, 100)])
    r = px.nights(a)
    assert np.isnan(r.iloc[0]) and abs(r.iloc[1] - 0.02) < 1e-12 and abs(r.iloc[2] + 0.01) < 1e-12
    days = pd.bdate_range("2026-09-01", periods=25)
    up = pd.concat([_day(d.date(), 101, 100) for d in days])
    dn = pd.concat([_day(d.date(), 99, 100) for d in days])
    s = px.overnight_signal({"UP": up, "DN": dn})
    assert list(s.index) == ["UP", "DN"] and s["UP"] > 0 > s["DN"]


def test_sessions_and_strikes():
    hol = {date(2026, 10, 26)}
    assert px.sessions_until(date(2026, 10, 23), date(2026, 10, 27), hol) == 1  # Fri -> (Mon holiday) -> Tue
    assert px.sessions_until(date(2026, 10, 22), date(2026, 10, 27), set()) == 3
    assert px.next_session(date(2026, 10, 23), hol) == date(2026, 10, 27)
    rows = [{"strike": k, "ce": {"ltp": max(1.0, 100 - (k - 22600) / 2), "neo": f"nse_fo|{k}1"}, "pe": {"ltp": max(1.0, 100 + (k - 22600) / 2), "neo": f"nse_fo|{k}2"}}
            for k in range(22000, 23250, 50)]
    pk = px.pick_strikes({"spot": 22600, "strikes": rows}, k=1.5)
    assert pk["straddle"] == 200 and pk["ce"]["strike"] == 22900 and pk["pe"]["strike"] == 22300


def test_strangle_and_overnight_results():
    t = {"date": "2026-10-23", "lot": 75, "spot": 22600.0, "legs": {"ce": {"strike": 22900, "entry": 10.0}, "pe": {"strike": 22300, "entry": 12.0}}}
    win = px.strangle_result(t, 22650)
    assert win["status"] == "closed" and 0 < win["rs"] < 22 * 75
    loss = px.strangle_result(t, 23100)  # call 200 in the money
    assert loss["rs"] < -(200 - 22) * 75
    o = {"lot": 100}
    r = px.overnight_result(o, _day("2026-10-23", 100, 200), _day("2026-10-26", 202, 100))
    assert r["entry"] == 200 and r["exit"] == 202 and 0 < r["net"] < 0.01


def test_paper_settle_skips_extra_kinds(tmp_path):
    book = paper.load_book(tmp_path)
    book["trades"] = [{"id": "x", "date": "2026-10-01", "rule": "overnight", "kind": "overnight", "symbol": "A", "status": "open", "lot": 1}]
    paper.save_book(tmp_path, book)

    class N:
        def clock(self):
            return datetime(2026, 10, 27, 16, 0)

    assert paper.settle(N(), tmp_path) == 0
    assert paper.load_book(tmp_path)["trades"][0]["status"] == "open"  # not voided by the intraday settler
    assert "overnight" in paper.report(tmp_path, tmp_path)["by_rule"]


def test_isell_open_stop_and_exit(tmp_path):
    from backend.intraday import paper_extra as px

    rows = [{"strike": k, "ce": {"ltp": max(1.0, 100 - (k - 22600) / 2), "neo": f"nse_fo|{k}1"}, "pe": {"ltp": max(1.0, 100 + (k - 22600) / 2), "neo": f"nse_fo|{k}2"}}
            for k in range(22000, 23250, 50)]

    class N:
        px = {}

        def option_chain(self, key, e, n):
            return {"spot": 22600, "expiry": "2026-10-29", "lot_size": 65, "strikes": rows}

        def contract_quote(self, neo):
            return {"ltp": self.px.get(neo)}

    n = N()
    new = px.open_isell(n, tmp_path, datetime(2026, 10, 28, 10, 16))
    assert len(new) == 2 and new[0]["legs"]["ce"]["strike"] == 22800 and new[0]["entry"] == 2.0 and new[0]["stop_px"] == 2.8  # 1x straddle (200) away
    assert px.open_isell(n, tmp_path, datetime(2026, 10, 28, 10, 17)) == []
    n.px = {"nse_fo|228001": 1.5, "nse_fo|224002": 1.5}  # pair 3.0 >= stop 2.8
    px.manage_isell(n, tmp_path, datetime(2026, 10, 28, 11, 0))
    t = [x for x in paper.load_book(tmp_path)["trades"] if x["kind"] == "isell"]
    assert all(x["status"] == "closed" and x["exit_reason"].startswith("stop") and x["rs"] < -1.0 * 65 for x in t)
