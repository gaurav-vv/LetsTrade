import json

import httpx
import numpy as np
import pandas as pd
import pytest

from backend.backtesting.metrics import drawdown, equity_metrics, trade_metrics
from backend.core.config import load_config
from backend.data.corporate_actions import adjust_for_corporate_actions
from backend.data.providers.dhan import DhanAPIError, DhanProvider, load_security_map, parse_daily_response
from backend.data.providers.nse_bhavcopy import detect_format, parse_bhavcopy
from backend.features import add_features
from backend.strategies import build_strategy
from tests.conftest import make_bars


# ---------------------------------------------------------------- strategies
def _trend_features(n=400, seed=3):
    rng = np.random.default_rng(seed)
    drift = np.where(np.arange(n) % 160 < 90, 0.003, -0.003)
    closes = 100 * np.exp(np.cumsum(drift + rng.normal(0, 0.01, n)))
    return add_features(adjust_for_corporate_actions(make_bars([(c, c * 1.01, c * 0.99, c) for c in closes]), None))


def test_ema_trend_signals_are_causal():
    feats = _trend_features()
    strat = build_strategy("ema_trend")
    full = strat.generate(feats)
    part = strat.generate(feats.iloc[:300].copy())
    pd.testing.assert_frame_equal(full.iloc[:300].reset_index(drop=True), part.reset_index(drop=True))
    assert full["entry"].sum() > 0


def test_ema_trend_entry_rule():
    feats = _trend_features()
    sig = build_strategy("ema_trend").generate(feats)
    e = feats.loc[sig["entry"].to_numpy()]
    assert (e["ema_20"] > e["ema_50"]).all()
    assert (e["adj_close"] > e["ema_200"]).all()
    assert (e["ret_20d"] > 0).all()


def test_unknown_strategy_or_param():
    with pytest.raises(ValueError):
        build_strategy("magic")
    with pytest.raises(ValueError):
        build_strategy("ema_trend", {"fsat": 10})


def test_random_entry_reproducible():
    feats = _trend_features()
    a = build_strategy("random_entry", {"seed": 5}).generate(feats)
    b = build_strategy("random_entry", {"seed": 5}).generate(feats)
    c = build_strategy("random_entry", {"seed": 6}).generate(feats)
    pd.testing.assert_frame_equal(a, b)
    assert not a["entry"].equals(c["entry"])
    assert not a.loc[feats["ema_200"].isna().to_numpy(), "entry"].any()  # warm-up respected


# ------------------------------------------------------------------- metrics
def test_drawdown_and_equity_metrics():
    eq = pd.Series([100.0, 110, 99, 120], index=pd.bdate_range("2024-01-01", periods=4))
    assert drawdown(eq).min() == pytest.approx(99 / 110 - 1)
    m = equity_metrics(eq)
    assert m["total_return"] == pytest.approx(0.2)
    assert m["max_drawdown"] == pytest.approx(-0.1)


def test_trade_metrics():
    t = pd.DataFrame({
        "status": "closed", "net_pnl": [100.0, -50, 50], "net_return_pct": [0.1, -0.05, 0.05],
        "r_multiple": [1.0, -0.5, 0.5], "total_cost": [1.0, 1, 1], "hold_sessions": [5, 3, 4],
        "entry_value": [1000.0] * 3, "exit_value": [1100.0, 950, 1050], "exit_reason": ["signal_exit", "stop", "stop"],
    })
    m = trade_metrics(t)
    assert m["trades"] == 3
    assert m["win_rate"] == pytest.approx(2 / 3)
    assert m["profit_factor"] == pytest.approx(3.0)
    assert m["expectancy_rupees"] == pytest.approx(100 / 3)
    assert m["low_sample_warning"] is True
    assert m["exit_reasons"] == {"signal_exit": 1, "stop": 2}


# ----------------------------------------------------------------- providers
def test_bhavcopy_full_format():
    df = pd.DataFrame({
        "SYMBOL": ["RELIANCE", "RELIANCE"], " SERIES": [" EQ", " BE"], " DATE1": [" 02-Jan-2025", " 02-Jan-2025"],
        " PREV_CLOSE": [1, 1], " OPEN_PRICE": [1200.0, 1], " HIGH_PRICE": [1220.0, 1], " LOW_PRICE": [1190.0, 1],
        " LAST_PRICE": [1, 1], " CLOSE_PRICE": [1210.0, 1], " AVG_PRICE": [1, 1], " TTL_TRD_QNTY": [5_000_000, 1],
        " TURNOVER_LACS": [1, 1], " NO_OF_TRADES": [1, 1], " DELIV_QTY": [" 2500000", " -"], " DELIV_PER": [1, 1],
    })
    assert detect_format(df.columns.str.strip()) == "full"
    bars = parse_bhavcopy(df, {"EQ"})
    assert len(bars) == 1
    r = bars.iloc[0]
    assert r["symbol"] == "RELIANCE" and r["close"] == 1210 and r["delivery_qty"] == 2_500_000
    assert r["trading_date"] == pd.Timestamp("2025-01-02")


def test_bhavcopy_udiff_and_legacy_formats():
    udiff = pd.DataFrame({"TradDt": ["2025-01-02"], "TckrSymb": ["TCS"], "SctySrs": ["EQ"], "ISIN": ["INE467B01029"],
                          "OpnPric": [4000.0], "HghPric": [4050.0], "LwPric": [3980.0], "ClsPric": [4020.0],
                          "TtlTradgVol": [1_000_000]})
    b = parse_bhavcopy(udiff)
    assert b.iloc[0]["symbol"] == "TCS" and b.iloc[0]["isin"] == "INE467B01029"
    legacy = pd.DataFrame({"SYMBOL": ["INFY"], "SERIES": ["EQ"], "OPEN": [1500.0], "HIGH": [1510.0], "LOW": [1490.0],
                           "CLOSE": [1505.0], "TOTTRDQTY": [2_000_000], "TIMESTAMP": ["03-JAN-2020"], "ISIN": ["X"]})
    assert parse_bhavcopy(legacy).iloc[0]["trading_date"] == pd.Timestamp("2020-01-03")
    with pytest.raises(ValueError):
        detect_format(["foo", "bar"])


SCRIP = pd.DataFrame({
    "SEM_EXM_EXCH_ID": ["NSE", "NSE", "BSE", "NSE"], "SEM_SEGMENT": ["E", "E", "E", "D"],
    "SEM_SMST_SECURITY_ID": [2885, 11536, 500325, 99999], "SEM_INSTRUMENT_NAME": ["EQUITY", "EQUITY", "EQUITY", "FUTSTK"],
    "SEM_TRADING_SYMBOL": ["RELIANCE", "TCS", "RELIANCE", "RELIANCE-FUT"], "SEM_SERIES": ["EQ", "EQ", "A", "XX"],
})


def test_dhan_security_map():
    assert load_security_map(SCRIP) == {"RELIANCE": "2885", "TCS": "11536"}


def test_dhan_parse_response_ist_dates():
    # 1326220200 = 2012-01-10 18:30 UTC = 2012-01-11 00:00 IST
    payload = {"open": [1.0], "high": [2.0], "low": [0.5], "close": [1.5], "volume": [10], "timestamp": [1326220200]}
    df = parse_daily_response(payload, "RELIANCE")
    assert df.iloc[0]["trading_date"] == pd.Timestamp("2012-01-11")
    with pytest.raises(DhanAPIError):
        parse_daily_response({"open": []}, "X")


def test_dhan_provider_request_and_parsing():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["token"] = request.headers.get("access-token")
        seen["body"] = json.loads(request.content)
        ts = [1735756200, 1735842600]  # 2025-01-02, 2025-01-03 IST midnight
        return httpx.Response(200, json={"open": [10, 11], "high": [12, 13], "low": [9, 10], "close": [11, 12],
                                         "volume": [100, 200], "timestamp": ts})

    client = httpx.Client(base_url="https://api.dhan.co/v2", transport=httpx.MockTransport(handler))
    p = DhanProvider(access_token="tok", security_map={"RELIANCE": "2885"}, client=client, min_interval_s=0)
    bars = p.fetch_daily(["RELIANCE"], pd.Timestamp("2025-01-02").date(), pd.Timestamp("2025-01-03").date())
    assert seen["token"] == "tok"
    assert seen["body"]["securityId"] == "2885" and seen["body"]["exchangeSegment"] == "NSE_EQ"
    assert seen["body"]["toDate"] == "2025-01-04"  # end is inclusive for us, non-inclusive for Dhan
    assert bars["trading_date"].dt.strftime("%Y-%m-%d").tolist() == ["2025-01-02", "2025-01-03"]
    assert (bars["source"] == "dhan:v2").all()


def test_dhan_provider_errors():
    client = httpx.Client(base_url="https://api.dhan.co/v2",
                          transport=httpx.MockTransport(lambda r: httpx.Response(401, text="invalid token")))
    p = DhanProvider(access_token="SECRET-XYZ", security_map={"RELIANCE": "2885"}, client=client, min_interval_s=0)
    with pytest.raises(DhanAPIError) as exc:
        p.fetch_daily(["RELIANCE"], pd.Timestamp("2025-01-02").date(), pd.Timestamp("2025-01-03").date())
    assert "SECRET-XYZ" not in str(exc.value)
    with pytest.raises(DhanAPIError):
        p.fetch_daily(["NOPE"], pd.Timestamp("2025-01-02").date(), pd.Timestamp("2025-01-03").date())


def test_dhan_requires_token(monkeypatch):
    monkeypatch.delenv("DHAN_ACCESS_TOKEN", raising=False)
    with pytest.raises(DhanAPIError):
        DhanProvider()


# --------------------------------------------------------- end-to-end / repro
@pytest.fixture(scope="module")
def sample_config(tmp_path_factory):
    from backend.data.synthetic import write_sample

    folder = tmp_path_factory.mktemp("sample")
    paths = write_sample(folder)
    cfg = load_config("configs/sample.yaml")
    data = cfg.data.model_copy(update={
        "prices": paths["prices"], "corporate_actions": paths["corporate_actions"],
        "holidays": paths["holidays"], "benchmark": paths["benchmark"],
    })
    return cfg.model_copy(update={"data": data, "baseline": cfg.baseline.model_copy(update={"random_runs": 2})})


def test_end_to_end_reproducible_and_honest(sample_config, tmp_path):
    from backend.backtesting.pipeline import run_research
    from backend.backtesting.report import write_report

    a = run_research(sample_config)
    b = run_research(sample_config)
    assert a.summary["result_hash"] == b.summary["result_hash"]
    pd.testing.assert_frame_equal(a.result.trades, b.result.trades)

    s = a.summary
    v = s["data"]["validation"]["issues"]
    # 3 removed DELTA days + the dropped ECHO and FOXTROT rows leave gaps too.
    assert v["duplicate_bar:error"] == 2 and v["ohlc_invariant:error"] == 1 and v["missing_session:warning"] == 5
    assert "price_jump:warning" not in v  # the split is explained by the corporate action
    assert s["holdout_locked"] and s["data"]["last_date"] <= str(sample_config.split.out_of_sample_end)
    assert {"in_sample", "out_of_sample", "full"} <= set(s["segments"])
    assert s["segments"]["out_of_sample"]["vs_benchmark"]["available"]
    assert any("not a forecast" in line for line in s["verdict"])

    fills = a.result.fills
    # Every order from a close-of-day decision fills on a LATER session; only intraday
    # stops fill on the bar that triggers them.
    decided = fills[fills["reason"] != "stop"]
    assert len(decided) and (decided["fill_date"] > decided["signal_date"]).all()
    assert (fills["fill_date"] >= fills["signal_date"]).all()
    assert a.result.trades["trade_id"].is_unique

    folder = write_report(a, tmp_path)
    for name in ("run.json", "trades.csv", "fills.csv", "equity.csv", "report.md", "equity.png", "config.yaml"):
        assert (folder / name).exists()
