import numpy as np
import pandas as pd
import pytest

from backend.backtesting.event_study import cost_rates, event_returns
from backend.backtesting.stats import benjamini_hochberg, date_clustered_tstat, deflated_sharpe, expected_max_sharpe
from backend.core.config import CostConfig, ExecutionConfig
from backend.intelligence.hypothesis_tester import TesterSettings, _verdict
from backend.knowledge import KnowledgeEntry, load_library
from backend.knowledge.rules import RuleCompiler
from tests.conftest import engine_bars


def test_library_loads_with_citations_and_unique_ids():
    lib = load_library()
    assert len(lib) >= 30
    assert len({e.id for e in lib}) == len(lib)
    assert all(e.source.strip() and e.rule.strip() for e in lib)
    assert len({e.category for e in lib}) >= 8


def test_library_rules_reference_real_features(sample_features):
    cols = set(sample_features.columns)
    for e in load_library():
        RuleCompiler(e.rule, cols)  # raises if a feature is missing


def test_entry_validation():
    with pytest.raises(ValueError):
        KnowledgeEntry(id="Bad Id", name="x", category="trend", description="d", source="s", rule="close > 1")
    with pytest.raises(ValueError):
        KnowledgeEntry(id="ok", name="x", category="trend", description="d", source="s", rule="__import__('os')")


def test_benjamini_hochberg_known_values():
    q = benjamini_hochberg([0.01, 0.04, 0.03, 0.20, None])
    assert q[0] == pytest.approx(0.04)
    assert q[1] == pytest.approx(0.0533333, rel=1e-4)
    assert q[2] == pytest.approx(0.0533333, rel=1e-4)
    assert q[3] == pytest.approx(0.20)
    assert q[4] is None


def test_date_clustered_tstat_collapses_same_day_events():
    dates = pd.Series(pd.to_datetime(["2024-01-01"] * 50 + ["2024-01-02", "2024-01-03"]))
    r = pd.Series([0.05] * 50 + [-0.01, 0.0])
    out = date_clustered_tstat(r, dates)
    assert out["n_clusters"] == 3  # 50 same-day events count once
    assert out["mean"] == pytest.approx((0.05 - 0.01 + 0.0) / 3)


def test_deflated_sharpe_penalises_many_trials():
    rng = np.random.default_rng(1)
    r = pd.Series(rng.normal(0.01, 0.05, 200))
    few = deflated_sharpe(r, [0.0, 0.05])
    many = deflated_sharpe(r, list(rng.normal(0, 0.1, 500)))
    assert 0 <= many < few <= 1
    assert expected_max_sharpe([0.1]) == 0.0


def _bars(n=12):
    return engine_bars([(100 + i, 101 + i, 99 + i, 100 + i + 0.5) for i in range(n)])


def test_event_returns_timing_and_costs():
    bars = _bars()
    sig = pd.Series(False, index=bars.index)
    sig.iloc[2] = True
    zero = CostConfig(stt_buy_pct=0, stt_sell_pct=0, exchange_txn_pct=0, sebi_fee_pct=0, ipft_pct=0,
                      stamp_duty_buy_pct=0, dp_charge_per_sell=0)
    ex = ExecutionConfig(slippage_bps=0, min_avg_turnover=0)
    ev = event_returns(bars, sig, hold_days=3, costs=zero, execution=ex)
    e = ev.iloc[0]
    assert e["entry_date"] == bars.loc[3, "trading_date"]          # next open
    assert e["exit_date"] == bars.loc[5, "trading_date"]           # close of 3rd held session
    assert e["gross_return"] == pytest.approx(105.5 / 103 - 1)
    real = event_returns(bars, sig, 3, CostConfig(), ex).iloc[0]
    assert real["net_return"] < real["gross_return"]
    b, s_ = cost_rates(CostConfig(), 50_000)
    assert 0.001 < b < 0.002 and 0.001 < s_ < 0.002


def test_event_returns_deoverlap_and_end_of_data():
    bars = _bars()
    sig = pd.Series(True, index=bars.index)
    ex = ExecutionConfig(slippage_bps=0, min_avg_turnover=0)
    ev = event_returns(bars, sig, 3, CostConfig(), ex)
    assert (ev["entry_date"].iloc[1:].to_numpy() > ev["exit_date"].iloc[:-1].to_numpy()).all()
    assert (ev["exit_date"] <= bars["trading_date"].max()).all()
    assert len(event_returns(bars, sig, 3, CostConfig(), ex, deoverlap=False)) == 12 - 3


def test_verdict_logic():
    s = TesterSettings()
    good = {"in_sample": {"events": 200, "t": 4}, "out_of_sample": {"events": 50, "mean_net": 0.01, "excess_vs_baseline": 0.005},
            "q_value": 0.01, "deflated_sharpe": 0.97}
    assert _verdict(good, s)[0] == "validated"
    assert _verdict({**good, "deflated_sharpe": 0.5}, s)[0] == "promising"
    assert _verdict({**good, "out_of_sample": {"events": 5}}, s)[0] == "promising"
    assert _verdict({**good, "q_value": 0.5}, s)[0] == "no_edge"
    assert _verdict({**good, "in_sample": {"events": 200, "t": -3}}, s)[0] == "negative"


def test_knowledge_tests_end_to_end(sample_cfg, sample_features):
    from backend.intelligence.hypothesis_tester import run_knowledge_tests

    rep = run_knowledge_tests(sample_cfg, sample_features)
    assert rep["entries_tested"] == len(load_library())
    assert sum(rep["verdict_counts"].values()) == rep["entries_tested"]
    by_id = {r["id"]: r for r in rep["results"]}
    assert by_id["high_delivery_accumulation"]["verdict"] == "not_testable"  # no delivery data in sample
    tested = [r for r in rep["results"] if "in_sample" in r]
    assert all(r.get("q_value") is not None for r in tested if r["in_sample"].get("p_one_sided") is not None)
    # every OOS event entered after the split
    ev = rep["_events"]
    for kid, e in ev.items():
        oos = e[e["segment"] == "out_of_sample"]
        assert (oos["entry_date"] > pd.Timestamp(sample_cfg.split.in_sample_end)).all()
