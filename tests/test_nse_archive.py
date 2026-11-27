import io
import zipfile
from datetime import date

import httpx
import pandas as pd
import pytest

from backend.data.providers.nse_archive import (
    NSEArchive, derive_corporate_actions, merge_actions, parse_index_file, parse_mto,
    parse_nse_corporate_actions, url_full, url_index, url_legacy, url_mto, url_udiff,
)

FULL_HDR = ("SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, AVG_PRICE, "
            "TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER")


def full_csv(d: date, close: float) -> bytes:
    ds = d.strftime("%d-%b-%Y")
    rows = [FULL_HDR,
            f"AAA, EQ, {ds}, 100, {close}, {close + 1}, {close - 1}, {close}, {close}, {close}, 1000, 1, 10, 600, 60",
            f"BOND1, GS, {ds}, 100, 100, 100, 100, 100, 100, 100, 5, 1, 1, -, -"]
    return ("\n".join(rows) + "\n").encode()


def legacy_zip(d: date, close: float) -> bytes:
    csv = ("SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,\n"
           f"AAA,EQ,{close},{close + 1},{close - 1},{close},{close},100,2000,1,{d.strftime('%d-%b-%Y').upper()},5,INE000A01010,\n")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("cm.csv", csv)
    return buf.getvalue()


def mto(d: date) -> bytes:
    return ("Security Wise Delivery Position\n10,MTO,x\nTrade Date <x>\nRecord Type,Sr No,Name,Qty,Deliv,Pct\n"
            "20,1,AAA,EQ,2000,1500,75.00\n").encode()


def index_csv(d: date) -> bytes:
    return ("Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value,Points Change,"
            f"Change(%),Volume,Turnover (Rs. Cr.),P/E,P/B,Div Yield\nNifty 50,{d:%d-%m-%Y},1,1,1,22000.5,0,0,0,0,0,0,0\n"
            f"Nifty Bank,{d:%d-%m-%Y},1,1,1,48000,0,0,0,0,0,0,0\n").encode()


def test_url_formats():
    d = date(2018, 1, 2)
    assert url_legacy(d).endswith("/EQUITIES/2018/JAN/cm02JAN2018bhav.csv.zip")
    assert url_full(d).endswith("sec_bhavdata_full_02012018.csv")
    assert url_udiff(date(2024, 7, 8)).endswith("BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv.zip")
    assert url_mto(d).endswith("MTO_02012018.DAT") and url_index(d).endswith("ind_close_all_02012018.csv")


def test_parsers():
    m = parse_mto(mto(date(2018, 1, 2)))
    assert m.iloc[0].tolist() == ["AAA", "EQ", 1500]
    i = parse_index_file(index_csv(date(2025, 1, 2)))
    assert i["index"].tolist() == ["nifty50"] and i["close"].item() == 22000.5


def test_sync_build_with_mocked_nse(tmp_path):
    days = {date(2019, 12, 30): ("legacy", 100.0), date(2019, 12, 31): ("legacy", 101.0),
            date(2020, 1, 2): ("full", 102.0), date(2020, 1, 3): ("full", 51.5)}  # 1:1 bonus on Jan 3
    holiday = date(2020, 1, 1)
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        calls.append(u)
        for d, (kind, close) in days.items():
            if kind == "full" and u == url_full(d):
                return httpx.Response(200, content=full_csv(d, close))
            if kind == "legacy" and u == url_legacy(d):
                return httpx.Response(200, content=legacy_zip(d, close))
            if u == url_mto(d):
                return httpx.Response(200, content=mto(d))
            if u == url_index(d):
                return httpx.Response(200, content=index_csv(d))
        if u == url_full(holiday):  # NSE sometimes serves the previous day's file on a holiday
            return httpx.Response(200, content=full_csv(date(2019, 12, 31), 101.0))
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    arc = NSEArchive(tmp_path / "raw", client=client, pause_s=0)
    res = arc.sync(date(2019, 12, 28), date(2020, 1, 3))
    assert res.downloaded == 4 and res.holidays == 1 and res.last_date == "2020-01-03"
    n = len(calls)
    assert arc.sync(date(2019, 12, 28), date(2020, 1, 3)).downloaded == 0 and len(calls) == n  # cached, no refetch

    paths = arc.build(tmp_path / "nse")
    bars = pd.read_parquet(paths["prices"])
    assert bars["symbol"].unique().tolist() == ["AAA"]  # GS bond series excluded
    assert bars["delivery_qty"].tolist() == [1500, 1500, 600, 600]  # MTO merged for legacy days
    assert pd.read_csv(paths["holidays"])["date"].tolist() == ["2020-01-01"]
    ca = pd.read_csv(paths["corporate_actions"])
    assert ca[["symbol", "ex_date", "ratio_to"]].values.tolist() == [["AAA", "2020-01-03", 0.5]]
    assert pd.read_csv(paths["nifty50"])["close"].tolist() == [22000.5] * 4


def test_derive_ignores_normal_moves_and_gaps_in_data():
    dates = pd.bdate_range("2024-01-01", periods=6)
    closes = [100, 90, 81, 40.5, 41, 20.4]  # -10%, -10% (normal), 2:1, normal, 2:1 after a gap
    bars = pd.DataFrame({"symbol": "X", "trading_date": dates, "open": closes, "close": closes})
    bars = bars.drop(index=[4])  # missing session before the last drop
    ca = derive_corporate_actions(bars, sessions=list(dates))
    assert ca["ex_date"].astype(str).tolist() == ["2024-01-04"]


def test_parse_official_corporate_actions_and_merge():
    df = pd.DataFrame({"SYMBOL": ["RELIANCE", "TCS", "XYZ", "ABC"],
                       "PURPOSE": ["Bonus 1:1", "Dividend - Rs 10 Per Share", "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share", "Bonus 2:5"],
                       "EX-DATE": ["28-Oct-2024", "10-Jan-2025", "05-Mar-2023", "01-Feb-2022"]})
    off = parse_nse_corporate_actions(df)
    assert off[["symbol", "action", "ratio_from", "ratio_to"]].values.tolist() == [
        ["RELIANCE", "bonus", 1.0, 1.0], ["XYZ", "split", 10.0, 2.0], ["ABC", "bonus", 5.0, 2.0]]
    derived = pd.DataFrame([{"symbol": "RELIANCE", "ex_date": date(2024, 10, 28), "action": "adjust", "ratio_from": 1,
                             "ratio_to": 0.5, "amount": None, "source": "derived"},
                            {"symbol": "OTHER", "ex_date": date(2024, 1, 2), "action": "adjust", "ratio_from": 1,
                             "ratio_to": 0.2, "amount": None, "source": "derived"}])
    merged = merge_actions(off, derived)
    assert sorted(merged["symbol"]) == ["ABC", "OTHER", "RELIANCE", "XYZ"]
    assert merged[merged["symbol"] == "RELIANCE"]["action"].item() == "bonus"
    with pytest.raises(ValueError):
        parse_nse_corporate_actions(pd.DataFrame({"foo": [1]}))


def test_universe_file_filters(sample_cfg, tmp_path):
    from backend.backtesting.pipeline import prepare_data

    u = tmp_path / "u.txt"
    u.write_text("# test\nALPHA\nbravo\n", encoding="utf-8")
    cfg = sample_cfg.model_copy(update={"data": sample_cfg.data.model_copy(update={"universe_file": u})})
    clean, _, _ = prepare_data(cfg)
    assert sorted(clean["symbol"].unique()) == ["ALPHA", "BRAVO"]
