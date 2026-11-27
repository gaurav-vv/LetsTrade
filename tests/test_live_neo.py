from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from backend.api import create_app
from backend.live.kotak_neo import IST, NeoData, NeoError, market_open, max_pain, normalize_chain


class FakeSDK:
    def __init__(self):
        self.calls = []

    def quotes(self, instrument_tokens, quote_type):
        self.calls.append(("quotes", len(instrument_tokens)))
        return [{"exchange_token": t["instrument_token"], "exchange": t["exchange_segment"], "ltp": "100",
                 "change": "2", "per_change": "2.0408", "ohlc": {"open": "99", "high": "101", "low": "97", "close": "100"}}
                for t in instrument_tokens]

    def historical_data(self, neosymbol, interval, from_date, to_date):
        self.calls.append(("hist", from_date, to_date))
        return {"status": "SUCCESS", "data": {"candles": [[f"{to_date}T09:15:00+0530", 1, 2, 0.5, 1.5, 0],
                                                          [f"{to_date}T09:16:00+0530", 1.5, 2, 1, 1.8, 0]]}}

    def expiries(self, exchange, underlying, instrument_type):
        return {"expiries": ["2020-01-01", "2026-10-27", "2026-11-03"]}

    def option_chain(self, exchange, underlying, expiry=None, instrument_type=None, count=None):
        leg = lambda k, t, ltp, oi: {"inst": {"strkPrc": str(k), "symbol": f"N{k}{t}"},  # noqa: E731
                                     "quote": {"ltp": str(ltp), "pc": str(ltp - 1), "vol": "0"}, "oi": {"cur": str(oi), "prev": str(oi - 10)}}
        return {"common_data": {"mktLot": "65", "expiryDt": "2026-10-27", "unlSymbol": "NIFTY"},
                "call": [leg(100, "CE", 12, 100), leg(110, "CE", 5, 300)],
                "put": [leg(100, "PE", 3, 400), leg(110, "PE", 9, 50)],
                "spot": {"ltp": "104", "prevClose": "103"}, "future": {"symbol": "NFUT", "ltp": "105"}}

    def place_order(self, **kw):  # must never be reachable
        raise AssertionError("order placed")


def neo(clock=datetime(2026, 10, 23, 11, 0, tzinfo=IST)):
    return NeoData(client=FakeSDK(), min_gap_s=0, clock=lambda: clock)


def test_read_only_guard():
    n = neo()
    for name in ("place_order", "modify_order", "cancel_order", "totp_login", "positions"):
        with pytest.raises(PermissionError):
            getattr(n._api, name)


def test_market_hours():
    assert market_open(datetime(2026, 10, 23, 9, 15, tzinfo=IST))
    assert not market_open(datetime(2026, 10, 23, 15, 30, tzinfo=IST))
    assert not market_open(datetime(2026, 10, 24, 11, 0, tzinfo=IST))  # Saturday
    assert not market_open(datetime(2026, 10, 23, 11, 0, tzinfo=IST), {"2026-10-23"})


def test_indices_and_candles_stitching():
    n = neo()
    idx = n.indices()
    assert idx[0]["key"] == "NIFTY" and idx[0]["prev_close"] == 98 and abs(idx[0]["change_pct"] - 0.020408) < 1e-9
    c = n.index_candles("NIFTY", "1Y")  # daily, 366 days > 180-day limit -> 3 requests
    assert sum(1 for x in n._api._c.calls if x[0] == "hist") == 3 and c["points"]
    with pytest.raises(NeoError):
        n.index_candles("NOPE")


def test_chain_normalisation_and_expiries():
    n = neo()
    assert n.expiries("NIFTY") == ["2026-10-27", "2026-11-03"]
    c = n.option_chain("NIFTY")
    assert [s["strike"] for s in c["strikes"]] == [100, 110]
    assert c["pcr"] == pytest.approx(450 / 400) and c["lot_size"] == 65 and c["spot"] == 104
    assert c["strikes"][0]["ce"]["oi_change"] == 10
    with pytest.raises(NeoError):
        n.option_chain("INDIAVIX")


def test_max_pain():
    strikes = normalize_chain(FakeSDK().option_chain("nse_fo", "NIFTY"))["strikes"]
    assert max_pain(strikes) == 100  # writers pay 300*0 + 50*0 at 100 vs 100*10 + 400*10 at 110


def test_sdk_errors_are_redacted():
    class Bad(FakeSDK):
        def quotes(self, **kw):
            return {"fault": {"code": "400", "message": "bad", "description": "key SECRETKEY wrong"}}

    n = NeoData(consumer_key="SECRETKEY", client=Bad(), min_gap_s=0)
    with pytest.raises(NeoError) as e:
        n.indices()
    assert "SECRETKEY" not in str(e.value)


def test_live_api(tmp_path):
    c = TestClient(create_app(tmp_path, neo=neo()))
    assert c.get("/api/live/status").json()["enabled"] is True
    assert c.get("/api/live/indices").json()["indices"][1]["key"] == "SENSEX"
    assert c.get("/api/live/chain/NIFTY").json()["max_pain"] == 100
    assert c.get("/api/live/index/NIFTY?range=1D").status_code == 200
    assert c.get("/api/live/chain/NIFTY?expiry=bad").status_code == 400
    assert c.get("/api/live/chain/INDIAVIX").status_code == 502
    off = TestClient(create_app(tmp_path, neo=None))
    assert off.get("/api/live/status").json()["enabled"] is False
    assert off.get("/api/live/indices").status_code == 503



def test_companies_and_logos(tmp_path):
    (tmp_path / "data" / "nse").mkdir(parents=True)
    (tmp_path / "data" / "nse" / "companies.csv").write_text(
        "Company Name,Industry,Symbol,Series,ISIN Code\nReliance Industries Ltd.,Oil Gas,RELIANCE,EQ,INE002A01018\n", encoding="utf-8")
    (tmp_path / "data" / "logos").mkdir()
    (tmp_path / "data" / "logos" / "TCS.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    c = TestClient(create_app(tmp_path, neo=None))
    co = c.get("/api/companies").json()
    assert co["RELIANCE"] == {"name": "Reliance Industries Ltd.", "industry": "Oil Gas", "n200": True} and co["TCS"]["logo"] is True
    r = c.get("/api/logo/tcs")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
    assert c.get("/api/logo/INFY").status_code == 404
    assert c.get("/api/logo/..%2F..%2Fsecret").status_code in (400, 404)


def test_live_stock_candles(tmp_path):
    n = neo()
    n._tokens = {"RELIANCE": "2885"}
    c = TestClient(create_app(tmp_path, neo=n))
    d = c.get("/api/live/stock/RELIANCE?range=1D").json()
    assert d["quote"]["ltp"] == 100 and len(d["candles"]["points"]) == 2
    assert c.get("/api/live/stock/UNKNOWN").status_code == 502



def test_weekend_uses_last_real_session():
    n = neo(clock=datetime(2026, 10, 24, 11, 0, tzinfo=IST))  # Saturday (NSE mock sessions)
    q = n.indices()[0]
    # Fake daily candles: last two rows are (1.5) and (1.8) closes on the same 'to_date' -> dedup keeps both times
    assert q["ltp"] == 1.8 and q["prev_close"] == 1.5 and "session" in q


def test_contract_chart(tmp_path):
    c = TestClient(create_app(tmp_path, neo=neo()))
    chain = c.get("/api/live/chain/NIFTY").json()
    assert "neo" in chain["strikes"][0]["ce"]
    d = c.get("/api/live/contract", params={"neo": "nse_fo|51312", "range": "1D"}).json()
    assert d["quote"]["ltp"] == 100 and d["candles"]["points"]
    assert c.get("/api/live/contract", params={"neo": "nse_fo|1;drop"}).status_code == 502


def test_live_tick(tmp_path):
    n = neo()
    n._tokens = {"RELIANCE": "2885"}
    c = TestClient(create_app(tmp_path, neo=n))
    for kind, key in [("index", "NIFTY"), ("stock", "RELIANCE"), ("contract", "nse_fo|51312")]:
        d = c.get("/api/live/tick", params={"kind": kind, "key": key}).json()
        assert isinstance(d["quote"]["ltp"], float | int) and "server_time" in d and "market_open" in d, (kind, d)
    assert c.get("/api/live/tick", params={"kind": "order", "key": "X"}).status_code == 400
    assert c.get("/api/live/tick", params={"kind": "stock", "key": "A;B"}).status_code == 400
    assert c.get("/api/live/tick", params={"kind": "contract", "key": "nse_fo|1;drop"}).status_code == 502



def test_candle_intervals(tmp_path):
    c = TestClient(create_app(tmp_path, neo=neo()))
    assert c.get("/api/live/index/NIFTY?range=1D&interval=5min").json()["candles"]["interval"] == "5min"
    assert c.get("/api/live/index/NIFTY?range=1W&interval=60min").json()["candles"]["interval"] == "60min"
    assert c.get("/api/live/index/NIFTY?range=1D&interval=2min").status_code == 502
    assert c.get("/api/live/index/NIFTY?range=5Y&interval=1min").status_code == 502  # too many requests



def test_live_movers(tmp_path, sample_dir):
    import shutil

    st = tmp_path / "data" / "state"
    st.mkdir(parents=True)
    import pandas as pd

    pd.DataFrame({"symbol": ["RELIANCE", "TCS"], "trading_date": pd.to_datetime(["2026-10-23"] * 2)}).to_parquet(st / "features.parquet")
    n = neo()
    n._tokens = {"RELIANCE": "2885", "TCS": "11536"}
    c = TestClient(create_app(tmp_path, neo=n))
    d = c.get("/api/live/movers").json()
    assert d["market_open"] is True and set(d["quotes"]) == {"RELIANCE", "TCS"}
    closed = neo(clock=datetime(2026, 10, 23, 18, 0, tzinfo=IST))
    assert TestClient(create_app(tmp_path, neo=closed)).get("/api/live/movers").json() == {"market_open": False, "quotes": {}}
    del shutil, sample_dir
