"""Feature builder for the intraday F&O confidence score.

One sample = (stock, day, decision time). Decision times are the CLOSE of the 5-min candle starting at
DECISION_HM (e.g. 940 -> decided at 9:45 using candles up to 9:40-9:45). Entry = next candle's open,
exit = close of the 15:10 candle (15:15 square-off). Everything from previous days (daily trend,
F&O OI, participant positions, VIX) uses only data published before that morning.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from backend.intraday.tester import Costs

DECISION_HM = [940, 1010, 1040, 1110, 1140, 1210, 1240, 1310, 1340, 1410]
SQ_HM = 1510
INDEX = "NIFTY"


def _rsi(c: pd.Series, n: int = 14) -> pd.Series:
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def intraday_block(df: pd.DataFrame, decision_hm=DECISION_HM, label: bool = True) -> pd.DataFrame:
    """Per-candle intraday features for one instrument, filtered to decision candles.
    label=True adds entry (next open), exit (15:10 close) and fwd return; rows without a full session are dropped."""
    df = df.sort_values("t").reset_index(drop=True)
    df = df[["t", "open", "high", "low", "close", "volume"]].copy()
    df["date"] = df["t"].dt.normalize()
    df["hm"] = df["t"].dt.hour * 100 + df["t"].dt.minute
    g = df.groupby("date", sort=False)
    vol = df["volume"].fillna(0).clip(lower=0)
    tp = (df["high"] + df["low"] + df["close"]) / 3
    cv = vol.groupby(df["date"]).cumsum()
    vwap = (tp * vol).groupby(df["date"]).cumsum() / cv.replace(0, np.nan)
    day_open = g["open"].transform("first")
    first_hm = g["hm"].transform("first")
    c = df["close"]
    r1 = np.log(c).diff()
    out = pd.DataFrame({"date": df["date"], "hm": df["hm"], "close": c})
    out["ret_open"] = c / day_open - 1
    out["ret_15m"] = c / c.shift(3) - 1
    out["ret_30m"] = c / c.shift(6) - 1
    out["ret_60m"] = c / c.shift(12) - 1
    out["dist_vwap"] = c / vwap.fillna(tp) - 1
    hi, lo = g["high"].cummax(), g["low"].cummin()
    out["dist_day_high"] = c / hi - 1
    out["dist_day_low"] = c / lo - 1
    out["range_pos"] = (c - lo) / (hi - lo).replace(0, np.nan)
    out["day_range"] = hi / lo - 1
    orh = df["high"].where(df["hm"] < 930).groupby(df["date"]).transform("max")
    orl = df["low"].where(df["hm"] < 930).groupby(df["date"]).transform("min")
    out["orb_pos"] = (c - orl) / (orh - orl).replace(0, np.nan)
    out["orb_width"] = orh / orl - 1
    out["rsi14"] = _rsi(c)
    out["ema_gap"] = c.ewm(span=9, adjust=False).mean() / c.ewm(span=21, adjust=False).mean() - 1
    out["rv_today"] = r1.groupby(df["date"]).transform(lambda s: s.expanding().std())
    out["bar_vol_ratio"] = vol / vol.shift(1).rolling(20, min_periods=5).mean()
    out["green_bars"] = (df["close"] > df["open"]).astype(float).groupby(df["date"]).transform(lambda s: s.rolling(6, min_periods=1).mean())
    # cumulative volume so far vs the average cumulative volume at the same time over the last 20 days
    piv = cv.groupby([df["date"], df["hm"]]).last().unstack()
    avg = piv.shift(1).rolling(20, min_periods=5).mean()
    rel = (piv / avg).stack().rename("vol_vs_usual")
    out = out.join(rel, on=["date", "hm"])
    # previous-day context from the candles themselves
    daily = g.agg(d_open=("open", "first"), d_high=("high", "max"), d_low=("low", "min"), d_close=("close", "last"))
    daily["prev_close"] = daily["d_close"].shift(1)
    daily["prev_ret"] = (daily["d_close"] / daily["d_close"].shift(1) - 1).shift(1)  # YESTERDAY's return (known this morning)
    daily["prev_range"] = daily["d_high"].shift(1) / daily["d_low"].shift(1) - 1
    daily["gap"] = daily["d_open"] / daily["prev_close"] - 1
    daily["avg_range_10"] = (daily["d_high"] / daily["d_low"] - 1).shift(1).rolling(10, min_periods=5).mean()
    daily["prev_high"], daily["prev_low"] = daily["d_high"].shift(1), daily["d_low"].shift(1)
    out = out.join(daily[["prev_close", "prev_ret", "prev_range", "gap", "avg_range_10", "prev_high", "prev_low"]], on="date")
    out["dist_prev_high"] = c / out["prev_high"] - 1
    out["dist_prev_low"] = c / out["prev_low"] - 1
    out["range_vs_usual"] = out["day_range"] / out["avg_range_10"]
    out["first_hm"] = first_hm
    if label:
        nxt_open = df["open"].shift(-1)
        sq = df["close"].where(df["hm"] == SQ_HM).groupby(df["date"]).transform("max")
        out["entry"] = nxt_open.where(df["date"].shift(-1) == df["date"])
        out["exit"] = sq
        out["fwd"] = out["exit"] / out["entry"] - 1
    keep = out["hm"].isin(decision_hm) & (out["first_hm"] == 915) & out["prev_close"].notna()
    if label:
        keep &= out["fwd"].notna()
    return out[keep].drop(columns=["first_hm", "prev_high", "prev_low"]).reset_index(drop=True)


def daily_context(prices_parquet: str | Path, symbols: list[str]) -> pd.DataFrame:
    """Daily features known before each session (shifted by one day): trend, 52w high, delivery, volume."""
    p = pd.read_parquet(prices_parquet, columns=["symbol", "trading_date", "close", "high", "low", "volume", "delivery_qty", "prev_close"],
                        filters=[("symbol", "in", symbols)])
    p = p.sort_values(["symbol", "trading_date"])
    p["r"] = (p["close"] / p["prev_close"] - 1).where(lambda s: s.abs() < 0.3)  # drops split/bonus jumps
    g = p.groupby("symbol", group_keys=False)
    lr = np.log1p(p["r"].fillna(0))
    f = pd.DataFrame({"symbol": p["symbol"], "date": pd.to_datetime(p["trading_date"])})
    for n in (5, 20, 60, 250):
        f[f"d_ret_{n}"] = np.expm1(lr.groupby(p["symbol"]).transform(lambda s: s.rolling(n, min_periods=max(3, n // 2)).sum()))
    f["d_vol_20"] = p["r"].groupby(p["symbol"]).transform(lambda s: s.rolling(20, min_periods=10).std())
    idx = np.exp(lr.groupby(p["symbol"]).cumsum())
    f["d_dist_52wh"] = idx / idx.groupby(p["symbol"]).transform(lambda s: s.rolling(250, min_periods=60).max()) - 1
    f["d_deliv"] = p["delivery_qty"] / p["volume"].replace(0, np.nan)
    f["d_deliv_vs_avg"] = f["d_deliv"] / f["d_deliv"].groupby(p["symbol"]).transform(lambda s: s.rolling(20, min_periods=10).mean())
    f["d_volume_ratio"] = p["volume"] / g["volume"].transform(lambda s: s.rolling(20, min_periods=10).mean())
    cols = [c for c in f.columns if c.startswith("d_")]
    f[cols] = f.groupby("symbol")[cols].shift(1)  # only what was known the evening before
    return f


def fo_context(fo_daily: str | Path, participant: str | Path, vix_csv: str | Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Per stock and per day F&O features, shifted to the NEXT session (EOD files are published after close)."""
    fo = pd.read_parquet(fo_daily).sort_values(["symbol", "trading_date"])
    fo["date"] = pd.to_datetime(fo["trading_date"])
    s = pd.DataFrame({"symbol": fo["symbol"], "date": fo["date"]})
    s["fo_oi_chg"] = fo["fut_oi_chg"] / (fo["fut_oi"] - fo["fut_oi_chg"]).replace(0, np.nan)
    s["fo_oi_chg_5"] = fo.groupby("symbol")["fut_oi"].transform(lambda x: x / x.shift(5) - 1)
    s["fo_pcr"] = fo["pcr_oi"].astype(float)
    s["fo_pcr_chg"] = s.groupby("symbol")["fo_pcr"].diff()
    s["fo_ce_oi_chg"] = fo["oi_chg_ce"] / (fo["oi_ce"] - fo["oi_chg_ce"]).replace(0, np.nan)
    s["fo_pe_oi_chg"] = fo["oi_chg_pe"] / (fo["oi_pe"] - fo["oi_chg_pe"]).replace(0, np.nan)
    s["fo_fut_vol_ratio"] = fo["fut_volume"] / fo.groupby("symbol")["fut_volume"].transform(lambda x: x.rolling(20, min_periods=5).mean())
    s["fo_opt_vol_ratio"] = (fo["volume_ce"] + fo["volume_pe"]) / fo["fut_volume"].replace(0, np.nan)
    fut_ret = fo.groupby("symbol")["fut_close"].transform(lambda x: x / x.shift(1) - 1).where(lambda r: r.abs() < 0.3)
    s["fo_long_buildup"] = ((fut_ret > 0) & (s["fo_oi_chg"] > 0)).astype(float)
    s["fo_short_buildup"] = ((fut_ret < 0) & (s["fo_oi_chg"] > 0)).astype(float)
    s["fo_short_cover"] = ((fut_ret > 0) & (s["fo_oi_chg"] < 0)).astype(float)
    s["fo_basis"] = fo["fut_close"] / fo["underlying"] - 1
    exp = pd.to_datetime(fo["near_expiry"], errors="coerce")
    s["fo_days_to_expiry_eod"] = (exp - fo["date"]).dt.days
    s = s.replace([np.inf, -np.inf], np.nan)
    s = s.rename(columns={"date": "fo_date"})

    po = pd.read_parquet(participant).sort_values("trading_date")
    m = pd.DataFrame({"fo_date": pd.to_datetime(po["trading_date"])})
    for who in ("fii", "client", "pro", "dii"):
        for k in ("idx_fut_net", "idx_call_net", "idx_put_net", "stk_fut_net"):
            col = f"{who}_{k}"
            if col in po:
                m[f"p_{col}"] = po[col].to_numpy(float)
                m[f"p_{col}_chg"] = po[col].diff().to_numpy(float)
    vix = pd.read_csv(vix_csv, parse_dates=["trading_date"]).sort_values("trading_date")
    v = pd.DataFrame({"fo_date": vix["trading_date"], "m_vix": vix["close"], "m_vix_chg": vix["close"].pct_change(),
                      "m_vix_5": vix["close"].pct_change(5)})
    m = pd.merge_asof(v.sort_values("fo_date"), m.sort_values("fo_date"), on="fo_date")
    return s, m


def _attach_prev(samples: pd.DataFrame, table: pd.DataFrame, by: list[str] | None) -> pd.DataFrame:
    """Join each sample to the latest row of `table` dated strictly BEFORE the sample's date."""
    t = table.sort_values("fo_date").copy()
    t["fo_date"] = t["fo_date"] + pd.Timedelta(hours=20)  # published in the evening -> usable next morning
    s = samples.sort_values("ts").copy()
    return pd.merge_asof(s, t, left_on="ts", right_on="fo_date", by=by, direction="backward",
                         tolerance=pd.Timedelta(days=6)).drop(columns=["fo_date"])


def sectors(companies_csv: str | Path) -> dict[str, str]:
    p = Path(companies_csv)
    if not p.exists():
        return {}
    c = pd.read_csv(p, dtype=str)
    return dict(zip(c["Symbol"].str.strip(), c["Industry"].str.strip()))


def build(data: dict[str, pd.DataFrame], root: str | Path = ".", label: bool = True, decision_hm=DECISION_HM) -> pd.DataFrame:
    """All samples with ~65 features. `data` maps symbol -> 5-min candles (must include 'NIFTY')."""
    root = Path(root)
    nifty = data.get(INDEX)
    blocks = []
    for sym, df in data.items():
        if sym == INDEX or df is None or len(df) < 100:
            continue
        b = intraday_block(df, decision_hm, label)
        b["symbol"] = sym
        blocks.append(b)
    X = pd.concat(blocks, ignore_index=True)
    X["ts"] = X["date"] + pd.to_timedelta((X["hm"] // 100) * 60 + X["hm"] % 100, unit="m")
    # market (NIFTY index) at the same decision time
    if nifty is not None and len(nifty):
        n = intraday_block(nifty, decision_hm, label=False)
        n = n[["date", "hm", "ret_open", "ret_30m", "ret_60m", "dist_day_high", "dist_day_low", "range_pos", "gap", "prev_ret", "rv_today"]]
        n.columns = ["date", "hm"] + ["m_nifty_" + c for c in n.columns[2:]]
        X = X.merge(n, on=["date", "hm"], how="left")
        X["rel_nifty_open"] = X["ret_open"] - X["m_nifty_ret_open"]
        X["rel_nifty_30m"] = X["ret_30m"] - X["m_nifty_ret_30m"]
    # cross-section at the same moment: breadth, ranks, sector
    grp = X.groupby(["date", "hm"])
    X["x_breadth"] = grp["ret_open"].transform(lambda s: (s > 0).mean())
    X["x_above_vwap"] = grp["dist_vwap"].transform(lambda s: (s > 0).mean())
    X["x_rank_open"] = grp["ret_open"].rank(pct=True)
    X["x_rank_30m"] = grp["ret_30m"].rank(pct=True)
    X["x_rank_vol"] = grp["vol_vs_usual"].rank(pct=True)
    sec = sectors(root / "data/nse/companies.csv")
    X["sector"] = X["symbol"].map(sec).fillna("Other")
    sg = X.groupby(["date", "hm", "sector"])["ret_open"]
    X["sec_ret_open"] = sg.transform("mean")
    X["sec_n"] = sg.transform("size")
    X["rel_sector_open"] = X["ret_open"] - X["sec_ret_open"]
    X["sector_code"] = X["sector"].astype("category").cat.codes
    # time
    X["t_minutes"] = (X["hm"] // 100) * 60 + X["hm"] % 100 - 555
    X["t_dow"] = X["date"].dt.dayofweek
    # daily trend (previous evening)
    pp = root / "data/nse/prices.parquet"
    if pp.exists():
        d = daily_context(pp, sorted(X["symbol"].unique()))
        X = X.merge(d, on=["symbol", "date"], how="left")
    # F&O + participants + VIX (previous evening)
    fo, part = root / "data/nse/fo_daily.parquet", root / "data/nse/participant_oi.parquet"
    if fo.exists() and part.exists():
        s, m = fo_context(fo, part, root / "data/nse/india_vix.csv")
        X = _attach_prev(X, s, ["symbol"])
        X = _attach_prev(X, m, None)
        X["fo_days_to_expiry"] = X["fo_days_to_expiry_eod"]
        X["fo_expiry_day"] = (X["fo_days_to_expiry"] <= 1).astype(float)
    # option-chain patterns from the previous evening's NSE bhavcopy (walls, max pain, PCR, skew, fresh writing)
    from backend.intraday import chain as ch

    tb = ch.tables(root / ch.OUT)
    if tb is not None:
        X = _attach_prev(X, tb[0], ["symbol"])
        if len(tb[1]):
            X = _attach_prev(X, tb[1], None)
        X = ch.add_now(X)
    # events calendar: results days, ex-dates, F&O ban, RBI/Budget days (only what was published before that morning)
    if (root / "data/nse/events").exists():
        from backend.data.providers.nse_events import event_features

        X = event_features(X, root)
    if label:
        X["y"] = (X["fwd"] > Costs().round_trip()).astype(int)
    return X.sort_values(["date", "hm", "symbol"]).reset_index(drop=True)


NON_FEATURES = {"date", "hm", "ts", "symbol", "sector", "close", "entry", "exit", "fwd", "y", "prev_close", "fo_days_to_expiry_eod", "ev_ban"}


def feature_columns(X: pd.DataFrame) -> list[str]:
    return [c for c in X.columns if c not in NON_FEATURES and pd.api.types.is_numeric_dtype(X[c])]
