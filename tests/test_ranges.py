import pickle

import numpy as np
import pandas as pd

from backend.intraday import ranges


class _Const:
    def __init__(self, v):
        self.v = v

    def predict(self, A):
        return np.full(len(A), np.log(self.v))


def test_bands_scale_with_price_and_nest(tmp_path):
    bands = {"50%": {"z_lo": -0.7, "z_hi": 0.7}, "80%": {"z_lo": -1.3, "z_hi": 1.3}}
    for f in ranges.FILES.values():
        (tmp_path / f).write_bytes(pickle.dumps({"model": _Const(0.01), "features": ["x"], "bands": bands}))
    X = pd.DataFrame({"x": [1.0, 2.0], "close": [100.0, 1000.0]})
    r = ranges.bands(X, tmp_path)
    assert r[0]["hour"]["80"] == [98.7, 101.3] and r[1]["close"]["80"] == [987.0, 1013.0]
    assert r[0]["hour"]["50"][0] > r[0]["hour"]["80"][0] and r[0]["hour"]["move"] == 0.7


def test_bands_missing_models(tmp_path):
    assert ranges.bands(pd.DataFrame({"close": [1.0]}), tmp_path) == [{}]
