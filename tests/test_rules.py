import numpy as np
import pandas as pd
import pytest

from backend.knowledge.rules import RuleCompiler, RuleError, evaluate_rule


def frame():
    rows = []
    for sym, closes in (("AAA", [1, 2, 3, 2, 4, 5]), ("BBB", [10, 9, 8, 9, 7, 6])):
        for i, c in enumerate(closes):
            rows.append({"symbol": sym, "trading_date": pd.Timestamp("2024-01-01") + pd.Timedelta(days=i),
                         "adj_close": float(c), "fast": float(c), "slow": 3.0, "flag": float(i % 2)})
    return pd.DataFrame(rows)


def test_comparisons_and_boolean_logic():
    df = frame()
    out = evaluate_rule("close > 2 and not flag", df)
    assert out.tolist() == [False, False, True, False, True, False, True, False, True, False, True, False]
    assert evaluate_rule("close >= 9 or close <= 1", df).sum() == 4


def test_chained_comparison_exact():
    df = frame()
    out = evaluate_rule("2 < close < 5", df)
    assert df.loc[out, "adj_close"].tolist() == [3.0, 4.0]


def test_prev_is_per_symbol_and_backward_only():
    df = frame()
    out = evaluate_rule("prev(close, 1) < close", df)
    # first bar of each symbol has no previous -> False (not leaked from other symbol)
    assert out.tolist() == [False, True, True, False, True, True, False, False, False, True, False, False]


def test_cross_above_and_below():
    df = frame()
    up = evaluate_rule("cross_above(fast, slow)", df)
    dn = evaluate_rule("cross_below(fast, slow)", df)
    assert df.loc[up, ["symbol", "adj_close"]].values.tolist() == [["AAA", 4.0]]  # 2 -> 4 crosses 3 (3 is equal, not above)
    assert dn.sum() == 1 and df.loc[dn, "symbol"].item() == "AAA"


def test_rolling_helpers():
    df = frame()
    assert evaluate_rule("close >= highest(close, 3)", df).sum() > 0
    m = evaluate_rule("mean(close, 2) == 1.5", df)
    assert m.sum() == 1


@pytest.mark.parametrize("expr", [
    "__import__('os')", "close.real > 1", "eval('1')", "close[0] > 1", "lambda: 1", "prev(close, -1) > 1",
    "prev(close, 0) > 1", "prev(close, n) > 1", "'a' == 'a'", "close ** 2 > 1", "open(close, 1)", "prev(close, 1, 2)",
])
def test_rejects_unsafe_or_lookahead(expr):
    with pytest.raises(RuleError):
        RuleCompiler(expr)


def test_unknown_feature_and_syntax_errors():
    with pytest.raises(RuleError):
        RuleCompiler("magic > 1", {"adj_close"})
    with pytest.raises(RuleError):
        RuleCompiler("close >")
    with pytest.raises(RuleError):
        RuleCompiler("")


def test_nan_is_never_a_signal():
    df = frame()
    df.loc[2, "fast"] = np.nan
    out = evaluate_rule("fast > 0", df)
    assert not out.iloc[2]


def test_rule_is_causal():
    rng = np.random.default_rng(0)
    rows = [{"symbol": "AAA", "trading_date": pd.Timestamp("2024-01-01") + pd.Timedelta(days=i),
             "adj_close": float(v)} for i, v in enumerate(rng.normal(100, 5, 80))]
    df = pd.DataFrame(rows)
    expr = "close > highest(close, 10) * 0.98 and rising(close, 3) and prev(close, 2) < close"
    full = evaluate_rule(expr, df)
    part = evaluate_rule(expr, df.iloc[:50].copy())
    assert full.iloc[:50].tolist() == part.tolist()
