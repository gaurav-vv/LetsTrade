import sqlite3

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend.core.config import CostConfig, RunConfig
from backend.intelligence.dataset import build_candidates, dedup_clusters, trade_outcomes
from backend.intelligence.dataset import testable_entries as usable_entries
from backend.intelligence.meta_model import choose_threshold, load_bundle, save_bundle, train_meta_model
from backend.intelligence.regime import attach_regime
from backend.intelligence.scanner import scan
from backend.knowledge import load_library
from backend.ledger import Ledger
from backend.intelligence.workflow import _fifo_round_trips
from tests.conftest import engine_bars


# ------------------------------------------------------------- outcomes
def _cfg(sample_cfg) -> RunConfig:
    zero = CostConfig(stt_buy_pct=0, stt_sell_pct=0, exchange_txn_pct=0, sebi_fee_pct=0, ipft_pct=0,
                      stamp_duty_buy_pct=0, dp_charge_per_sell=0)
    return sample_cfg.model_copy(update={"costs": zero, "execution": sample_cfg.execution.model_copy(update={"slippage_bps": 0}),
                                         "intelligence": sample_cfg.intelligence.model_copy(update={"horizon_days": 3})})


def test_trade_outcome_horizon_and_stop(sample_cfg):
    cfg = _cfg(sample_cfg)
    prices = [(100 + i, 101 + i, 99 + i, 100 + i) for i in range(10)]
    bars = engine_bars(prices, atr=1.0)
    out = trade_outcomes(bars, pd.Index([2]), cfg)
    r = out.loc[2]
    assert r["entry_price"] == pytest.approx(103) and r["exit_reason"] == "horizon"
    assert r["exit_date"] == bars.loc[5, "trading_date"] and r["exit_price"] == pytest.approx(105)
    prices[4] = (104, 104.5, 99.0, 100)  # low pierces stop 103 - 2 = 101
    out2 = trade_outcomes(engine_bars(prices, atr=1.0), pd.Index([2]), cfg).loc[2]
    assert out2["exit_reason"] == "stop" and out2["exit_price"] == pytest.approx(101)
    # outcome unknown near end of data -> NaN, not a guess
    assert pd.isna(trade_outcomes(bars, pd.Index([8]), cfg).loc[8, "net_return"])


def test_dedup_clusters_merges_near_duplicates():
    flags = pd.DataFrame({"k_a": [1, 1, 1, 0, 0], "k_b": [1, 1, 1, 0, 0], "k_c": [0, 0, 1, 1, 1]})
    cl = dedup_clusters(flags, 0.7)
    assert sorted(map(sorted, cl.values())) == [["k_a", "k_b"], ["k_c"]]


def test_choose_threshold_closes_gate_when_nothing_helps():
    p = np.linspace(0, 1, 200)
    thr, curve = choose_threshold(p, np.full(200, -0.01), 0.03, 10)
    assert thr is None and curve
    thr2, _ = choose_threshold(p, np.where(p > 0.8, 0.02, -0.01), 0.03, 10)
    assert thr2 is not None and thr2 > 0.5


@pytest.fixture(scope="module")
def trained(sample_cfg, sample_features):
    feats = attach_regime(sample_features) if "regime" not in sample_features else sample_features
    entries = usable_entries(load_library(), feats)
    cand = build_candidates(feats, entries, sample_cfg)
    return cand, train_meta_model(cand, sample_cfg)


def test_meta_model_uses_purged_chronological_splits(trained, sample_cfg):
    cand, b = trained
    r = b.report
    is_end = pd.Timestamp(sample_cfg.split.in_sample_end)
    val_start = pd.Timestamp(r["splits"]["validation"]["from"])
    assert pd.Timestamp(r["splits"]["train"]["to"]) <= val_start <= is_end
    assert b.trained_until == str(is_end.date())
    assert r["splits"]["test_oos"]["rows"] > 0
    assert r["chosen_model"] in ("vote", "logistic", "gbm")
    assert r["verdict"] and any("not guarantees" in v for v in r["verdict"])


def test_live_gate_closes_when_oos_check_fails(trained):
    _, b = trained
    g = b.report["gate"]
    sel = b.report["test"]["gate"].get("selected", {})
    allc = b.report["test"]["gate"].get("all_candidates", {})
    passed = (sel.get("n", 0) >= 20 and (sel.get("mean_net") or -1) > 0 and (sel.get("mean_net") or -1) > (allc.get("mean_net") or 0))
    assert (b.threshold is not None) == (passed and g["validation_threshold"] is not None)
    if not passed and g["validation_threshold"] is not None:
        assert "closed_reason" in g and b.report["verdict"][0].startswith("Live gate CLOSED")


def test_probabilities_are_valid_and_bundle_round_trips(trained, tmp_path):
    cand, b = trained
    from backend.intelligence.meta_model import design_matrix

    X = design_matrix(cand.head(300), b.clusters).reindex(columns=b.feature_cols, fill_value=0.0)
    p = b.proba(X)
    assert ((p >= 0) & (p <= 1)).all()
    save_bundle(b, tmp_path)
    b2 = load_bundle(tmp_path)
    np.testing.assert_allclose(b2.proba(X), p)
    assert (tmp_path / "report.json").exists()


def test_scanner_abstains_with_reasons(trained, sample_cfg):
    cand, b = trained
    day = cand["trading_date"].max()
    today = cand[cand["trading_date"] == day]
    closed = b.__class__(**{**b.__dict__, "threshold": None})
    res = scan(today, closed, sample_cfg, day)
    assert res["signals"] == [] and res["watch"]
    assert all(any("no-trade mode" in r for r in w["explanation"]["abstain_reasons"]) for w in res["watch"])
    stale = scan(today, b, sample_cfg, day, latest_dates={s: day - pd.Timedelta(days=1) for s in today["symbol"]})
    assert stale["signals"] == []
    full = scan(today, b, sample_cfg, day, open_positions=sample_cfg.risk.max_positions)
    assert full["signals"] == []
    for item in res["watch"]:
        assert item["stop"] < item["last_close"] < item["target"]
        assert item["explanation"]["invalidation"]


# ---------------------------------------------------------------- ledger
def _pred(**kw):
    base = {"mode": "live", "decision_date": "2025-01-02", "symbol": "AAA", "kind": "signal", "model_version": "t",
            "horizon_days": 10, "predicted_event": "x", "probability": 0.6, "config_hash": "c", "fired": ["a"],
            "explanation": {"summary": "s"}}
    base.update(kw)
    return base


def test_ledger_is_immutable(tmp_path):
    led = Ledger(tmp_path / "l.db")
    assert led.add_predictions([_pred()]) == 1
    assert led.add_predictions([_pred()]) == 0  # same (mode, date, symbol) not duplicated
    pid = led.predictions()[0]["id"]
    with sqlite3.connect(tmp_path / "l.db") as c:
        with pytest.raises(sqlite3.DatabaseError, match="immutable"):
            c.execute("UPDATE predictions SET probability = 0.99")
        with pytest.raises(sqlite3.DatabaseError, match="immutable"):
            c.execute("DELETE FROM predictions")
    led.add_outcomes([{"prediction_id": pid, "net_return": 0.02, "hit": 1}])
    with sqlite3.connect(tmp_path / "l.db") as c:
        with pytest.raises(sqlite3.DatabaseError):
            c.execute("UPDATE outcomes SET net_return = 0.5")
    assert led.predictions()[0]["net_return"] == 0.02


def test_journal_and_decisions_validation(tmp_path):
    led = Ledger(tmp_path / "l.db")
    led.add_predictions([_pred()])
    pid = led.predictions()[0]["id"]
    led.add_decision(pid, "taken", "good setup")
    assert led.predictions()[0]["decision"] == "taken"
    with pytest.raises(KeyError):
        led.add_decision("nope", "taken")
    with pytest.raises(ValueError):
        led.add_decision(pid, "maybe")
    j = led.add_journal({"symbol": "aaa", "side": "buy", "trade_date": "2025-01-03", "price": 100, "qty": 10, "fees": 5,
                         "prediction_id": pid})
    assert led.journal()[0]["symbol"] == "AAA"
    for bad in ({"price": 0}, {"qty": 0}, {"side": "short"}, {"fees": -1}):
        with pytest.raises((ValueError, KeyError)):
            led.add_journal({"symbol": "AAA", "side": "buy", "trade_date": "2025-01-03", "price": 100, "qty": 1, **bad})
    assert led.delete_journal(j["id"]) and not led.journal()


def test_fifo_round_trips():
    j = [
        {"id": 1, "symbol": "A", "side": "buy", "trade_date": "2025-01-01", "price": 100.0, "qty": 10, "fees": 10.0, "prediction_id": None},
        {"id": 2, "symbol": "A", "side": "buy", "trade_date": "2025-01-02", "price": 110.0, "qty": 10, "fees": 10.0, "prediction_id": None},
        {"id": 3, "symbol": "A", "side": "sell", "trade_date": "2025-01-05", "price": 120.0, "qty": 15, "fees": 15.0, "prediction_id": None},
    ]
    trips, open_lots = _fifo_round_trips(j)
    assert [t["qty"] for t in trips] == [10, 5]
    assert trips[0]["net_pnl"] == pytest.approx(200 - 10 - 10)
    assert trips[1]["net_pnl"] == pytest.approx(50 - 5 - 5)
    assert open_lots == [{"symbol": "A", "qty": 5, "buy_price": 110.0, "buy_date": "2025-01-02"}]


# ------------------------------------------------------- workflow + API
@pytest.fixture(scope="module")
def state_app(sample_cfg, tmp_path_factory):
    from backend.api import create_app
    from backend.intelligence.workflow import State, daily, replay, train

    root = tmp_path_factory.mktemp("app")
    st = State(root / "state")
    train(sample_cfg, st)
    rp = replay(sample_cfg, st, start="2023-06-01", end="2024-06-30")
    res = daily(sample_cfg, st)
    client = TestClient(create_app(root, "runs", "state", None))
    return {"client": client, "state": st, "replay": rp, "daily": res, "cfg": sample_cfg}


def test_replay_and_daily_write_scored_predictions(state_app):
    rp, res, st = state_app["replay"], state_app["daily"], state_app["state"]
    assert rp["inserted"] > 0 and rp["scored"] > 0
    preds = st.ledger().predictions(mode="replay")
    assert all("2023-06-01" <= p["decision_date"] <= "2024-06-30" for p in preds)
    assert res["decision_date"] == "2025-12-31"  # live scan uses latest data (holdout only for research)
    assert (st.dir / "scan.json").exists() and (st.dir / "paper.json").exists()
    # replay must not start inside the training period
    from backend.intelligence.workflow import replay

    with pytest.raises(ValueError):
        replay(state_app["cfg"], st, start="2019-01-01", end="2019-12-31")


@pytest.mark.parametrize("path", ["/api/status", "/api/home", "/api/stocks", "/api/stocks/ALPHA?range=3M", "/api/knowledge",
                                  "/api/intelligence", "/api/scan", "/api/paper", "/api/predictions?mode=replay&kind=signal",
                                  "/api/journal", "/api/progress", "/"])
def test_api_read_endpoints(state_app, path):
    r = state_app["client"].get(path)
    assert r.status_code == 200
    assert "content-security-policy" in {k.lower() for k in r.headers}


def test_api_stock_detail_and_errors(state_app):
    c = state_app["client"]
    d = c.get("/api/stocks/ALPHA?range=1M").json()
    assert len(d["bars"]) == 21 and d["symbol"] == "ALPHA"
    assert c.get("/api/stocks/NOPE").status_code == 404
    assert c.get("/api/stocks/bad%20sym").status_code == 400
    assert c.get("/api/predictions?mode=evil").status_code == 400


def test_api_writes_require_guard_header(state_app):
    c = state_app["client"]
    body = {"symbol": "ALPHA", "side": "buy", "trade_date": "2025-12-31", "price": 100, "qty": 5}
    assert c.post("/api/journal", json=body).status_code == 403
    assert c.post("/api/journal", json=body, headers={"X-MarketMind": "1", "Origin": "https://evil.example"}).status_code == 403
    ok = c.post("/api/journal", json=body, headers={"X-MarketMind": "1", "Origin": "http://127.0.0.1:8765"})
    assert ok.status_code == 200
    assert c.post("/api/journal", json={**body, "price": -1}, headers={"X-MarketMind": "1"}).status_code == 422
    jid = ok.json()["id"]
    assert c.delete(f"/api/journal/{jid}").status_code == 403
    assert c.delete(f"/api/journal/{jid}", headers={"X-MarketMind": "1"}).status_code == 200
    assert c.post("/api/decisions", json={"prediction_id": "missing1", "action": "taken"},
                  headers={"X-MarketMind": "1"}).status_code == 404
    pred = c.get("/api/predictions?limit=1").json()[0]
    r = c.post("/api/decisions", json={"prediction_id": pred["id"], "action": "skipped", "reason": "test"},
               headers={"X-MarketMind": "1"})
    assert r.status_code == 200
    assert c.get("/api/paper").json()["app_vs_me"]["skipped"]["n"] >= 1
