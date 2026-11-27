import math

import numpy as np
import pandas as pd
import pytest

from backend.data.corporate_actions import adjust_for_corporate_actions
from backend.features import add_features
from backend.features.technical import atr, ema, rsi, sma, true_range
from backend.features.volume import avg_turnover, volume_ratio
from tests.conftest import make_bars


def test_sma():
    out = sma(pd.Series([1.0, 2, 3, 4]), 3)
    assert out.isna().tolist()[:2] == [True, True]
    assert out.iloc[2] == pytest.approx(2.0)
    assert out.iloc[3] == pytest.approx(3.0)


def test_ema_hand_computed():
    # alpha = 2/(3+1) = 0.5, seeded with first value: 1, 1.5, 2.25, 3.125
    out = ema(pd.Series([1.0, 2, 3, 4]), 3)
    assert math.isnan(out.iloc[0]) and math.isnan(out.iloc[1])
    assert out.iloc[2] == pytest.approx(2.25)
    assert out.iloc[3] == pytest.approx(3.125)


def test_rsi_wilder_hand_computed():
    # deltas 1,1,-1,1 ; n=3 seed avg gain 2/3, loss 1/3 -> RS 2 -> RSI 66.67
    # next: gain 7/9, loss 2/9 -> RS 3.5 -> RSI 77.78
    out = rsi(pd.Series([1.0, 2, 3, 2, 3]), 3)
    assert out.iloc[:3].isna().all()
    assert out.iloc[3] == pytest.approx(100 - 100 / 3)
    assert out.iloc[4] == pytest.approx(100 - 100 / 4.5)


def test_rsi_bounds_and_edge_cases():
    up = rsi(pd.Series(np.arange(1.0, 30.0)), 14)
    assert up.dropna().eq(100).all()
    flat = rsi(pd.Series([5.0] * 30), 14)
    assert flat.dropna().eq(50).all()
    rnd = rsi(pd.Series(np.random.default_rng(0).normal(0, 1, 300).cumsum() + 100), 14).dropna()
    assert ((rnd >= 0) & (rnd <= 100)).all()


def test_true_range_and_atr():
    h = pd.Series([10.0, 12, 11, 15])
    l = pd.Series([8.0, 9, 7, 12])
    c = pd.Series([9.0, 11, 8, 14])
    tr = true_range(h, l, c)
    # TR: 2 ; max(3, |12-9|=3, |9-9|=0)=3 ; max(4, 0, 4)=4 ; max(3, 7, 4)=7
    assert tr.tolist() == [2, 3, 4, 7]
    a = atr(h, l, c, 3)
    assert a.iloc[2] == pytest.approx(3.0)            # mean(2,3,4)
    assert a.iloc[3] == pytest.approx(3 + (7 - 3) / 3)  # Wilder


def test_volume_ratio_excludes_today():
    v = pd.Series([100.0, 100, 100, 400])
    out = volume_ratio(v, 3)
    assert out.iloc[3] == pytest.approx(4.0)  # 400 / mean(100,100,100)
    assert out.iloc[:3].isna().all()


def test_avg_turnover():
    out = avg_turnover(pd.Series([10.0, 20]), pd.Series([1.0, 2]), 2)
    assert out.iloc[1] == pytest.approx((10 + 40) / 2)


def test_features_are_causal():
    """Appending future bars must not change any past feature value."""
    rng = np.random.default_rng(1)
    closes = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, 320)))
    prices = [(c, c * 1.01, c * 0.99, c) for c in closes]
    full = add_features(adjust_for_corporate_actions(make_bars(prices), None))
    partial = add_features(adjust_for_corporate_actions(make_bars(prices[:250]), None))
    cols = ["ret_1d", "ret_20d", "ema_20", "ema_50", "ema_200", "rsi_14", "atr_14", "vol_ratio_20", "avg_turnover_20"]
    pd.testing.assert_frame_equal(full.loc[:249, cols].reset_index(drop=True), partial[cols].reset_index(drop=True))


def test_features_per_symbol_independent():
    a = make_bars([(10, 11, 9, 10 + i) for i in range(30)], symbol="AAA")
    b = make_bars([(50, 51, 49, 50 - i * 0.5) for i in range(30)], symbol="BBB")
    both = add_features(adjust_for_corporate_actions(pd.concat([a, b]), None))
    only_a = add_features(adjust_for_corporate_actions(a, None))
    got = both[both["symbol"] == "AAA"]["ema_20"].reset_index(drop=True)
    pd.testing.assert_series_equal(got, only_a["ema_20"].reset_index(drop=True))
