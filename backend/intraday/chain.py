"""End-of-day option-chain patterns per stock / index, from the cached NSE F&O bhavcopies (data/nse_fo/raw).

One row per (trading_date, symbol), nearest expiry. All values are known only AFTER that day's close, so the
feature builder attaches them to the NEXT session (features._attach_prev). Patterns:
- ch_pcr / ch_pcr_vol      put-call ratio by open interest / by volume (sentiment, contrarian at extremes)
- ch_call_wall / put_wall  distance from price to the strike with the most call OI above (resistance) and put OI below (support)
- ch_wall_pos              where the price sits between those two walls (0 = at support, 1 = at resistance)
- ch_maxpain               distance from price to max pain (price is said to drift towards it near expiry)
- ch_straddle_day          ATM call + put premium / price / sqrt(days left): the move the option market expects per day
- ch_skew                  log(price of a ~3% OTM put / ~3% OTM call): fear of falls vs hopes of rises
- ch_ce_write / pe_write   fresh call / put OI added near the price (within 3%) vs total OI: call writing caps, put writing supports
- ch_oi_tilt               (put OI added - call OI added) / total OI
plus changes vs the previous day and PCR vs its 20-day average.
"""

from __future__ import annotations

import io
import re
import zipfile
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from backend.data.providers.nse_archive import MON

OUT = "data/nse/chain_daily.parquet"
NEAR = 0.03
INDICES = ("NIFTY", "BANKNIFTY")


def file_date(name: str) -> date | None:
    m = re.match(r"BhavCopy_NSE_FO_0_0_0_(\d{8})_F_0000", name)
    if m:
        s = m.group(1)
        return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    m = re.match(r"fo(\d{2})([A-Z]{3})(\d{4})bhav", name)
    if m:
        return date(int(m.group(3)), MON.index(m.group(2)) + 1, int(m.group(1)))
    return None


def read_raw(path: str | Path) -> pd.DataFrame:
    """Both NSE formats -> symbol, kind (FUT/CE/PE), expiry, strike, close, oi, oi_chg, volume, underlying."""
    with zipfile.ZipFile(path) as z:
        raw = pd.read_csv(io.BytesIO(z.read(z.namelist()[0])), dtype=str)
    raw.columns = [c.strip() for c in raw.columns]
    if "TckrSymb" in raw.columns:
        tp = raw["FinInstrmTp"].str.strip()
        raw = raw[tp.isin(["STF", "STO", "IDF", "IDO"])]
        tp = raw["FinInstrmTp"].str.strip()
        df = pd.DataFrame({"symbol": raw["TckrSymb"].str.strip(),
                           "kind": raw["OptnTp"].fillna("").str.strip().where(tp.isin(["STO", "IDO"]), "FUT"),
                           "expiry": raw["XpryDt"].str.strip(), "strike": raw["StrkPric"], "close": raw["ClsPric"],
                           "oi": raw["OpnIntrst"], "oi_chg": raw["ChngInOpnIntrst"], "volume": raw["TtlTradgVol"],
                           "underlying": raw["UndrlygPric"]})
    else:
        inst = raw["INSTRUMENT"].str.strip()
        raw = raw[inst.isin(["FUTSTK", "OPTSTK", "FUTIDX", "OPTIDX"])]
        inst = raw["INSTRUMENT"].str.strip()
        df = pd.DataFrame({"symbol": raw["SYMBOL"].str.strip(),
                           "kind": raw["OPTION_TYP"].str.strip().where(inst.isin(["OPTSTK", "OPTIDX"]), "FUT"),
                           "expiry": pd.to_datetime(raw["EXPIRY_DT"].str.strip(), format="%d-%b-%Y", errors="coerce").dt.strftime("%Y-%m-%d"),
                           "strike": raw["STRIKE_PR"], "close": raw["CLOSE"], "oi": raw["OPEN_INT"], "oi_chg": raw["CHG_IN_OI"],
                           "volume": raw["CONTRACTS"], "underlying": np.nan})
    for c in ("strike", "close", "oi", "oi_chg", "volume", "underlying"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def max_pain(strikes: np.ndarray, ce_oi: np.ndarray, pe_oi: np.ndarray) -> float:
    """Strike where option buyers' total payout at expiry is smallest."""
    k = strikes[:, None]
    pay = (ce_oi[None, :] * np.clip(k - strikes[None, :], 0, None)).sum(1) + (pe_oi[None, :] * np.clip(strikes[None, :] - k, 0, None)).sum(1)
    return float(strikes[int(np.argmin(pay))])


def _one(sym: str, g: pd.DataFrame, fut: pd.DataFrame, d: date) -> dict | None:
    exps = sorted(e for e in g["expiry"].dropna().unique() if e >= d.isoformat())
    if not exps:
        return None
    ex = exps[0]
    o = g[g["expiry"] == ex]
    # price = near futures close in both formats (the new files' "underlying" is rounded, the old ones have none)
    f = fut[(fut["symbol"] == sym) & (fut["close"] > 0)].sort_values("expiry")
    if len(f):
        spot = float(f["close"].iloc[0])
    else:
        u = o["underlying"].dropna()
        if not len(u):
            return None
        spot = float(u.iloc[0])
    if not spot > 0:
        return None
    ce = o[o["kind"] == "CE"].groupby("strike")[["close", "oi", "oi_chg", "volume"]].sum()
    pe = o[o["kind"] == "PE"].groupby("strike")[["close", "oi", "oi_chg", "volume"]].sum()
    ks = np.array(sorted(set(ce.index) | set(pe.index)), float)
    if len(ks) < 4:
        return None
    ce, pe = ce.reindex(ks).fillna(0), pe.reindex(ks).fillna(0)
    tce, tpe = ce["oi"].sum(), pe["oi"].sum()
    if tce <= 0 or tpe <= 0:
        return None
    above, below = ks >= spot, ks <= spot
    cw = ks[above][int(np.argmax(ce["oi"].to_numpy()[above]))] if above.any() else np.nan
    pw = ks[below][int(np.argmax(pe["oi"].to_numpy()[below]))] if below.any() else np.nan
    atm = ks[int(np.argmin(np.abs(ks - spot)))]
    days = max((pd.Timestamp(ex) - pd.Timestamp(d)).days, 1)
    stra = (ce.loc[atm, "close"] + pe.loc[atm, "close"]) / spot
    kp, kc = ks[int(np.argmin(np.abs(ks - spot * 0.97)))], ks[int(np.argmin(np.abs(ks - spot * 1.03)))]
    p_put, p_call = pe.loc[kp, "close"], ce.loc[kc, "close"]
    near = np.abs(ks / spot - 1) <= NEAR
    tot = tce + tpe
    return {"trading_date": pd.Timestamp(d), "symbol": sym, "ch_spot": spot, "ch_days_left": days,
            "ch_pcr": tpe / tce, "ch_pcr_vol": pe["volume"].sum() / max(ce["volume"].sum(), 1),
            "ch_call_wall": cw / spot - 1, "ch_put_wall": pw / spot - 1,
            "ch_wall_pos": (spot - pw) / (cw - pw) if cw > pw else np.nan,
            "ch_maxpain": max_pain(ks, ce["oi"].to_numpy(), pe["oi"].to_numpy()) / spot - 1,
            "ch_straddle_day": stra / np.sqrt(days) if stra > 0 else np.nan,
            "ch_skew": float(np.log(p_put / p_call)) if p_put > 0 and p_call > 0 else np.nan,
            "ch_ce_write": ce["oi_chg"].to_numpy()[near].sum() / tot, "ch_pe_write": pe["oi_chg"].to_numpy()[near].sum() / tot,
            "ch_oi_tilt": (pe["oi_chg"].sum() - ce["oi_chg"].sum()) / tot}


def day_rows(path: str) -> list[dict]:
    d = file_date(Path(path).name)
    if d is None:
        return []
    df = read_raw(path)
    fut = df[df["kind"] == "FUT"]
    opt = df[df["kind"].isin(["CE", "PE"]) & df["strike"].notna()]
    rows = []
    for sym, g in opt.groupby("symbol", sort=False):
        try:
            r = _one(sym, g, fut, d)
        except Exception:  # noqa: BLE001 - one odd symbol must not drop the day
            r = None
        if r:
            rows.append(r)
    return rows


def _finish(t: pd.DataFrame) -> pd.DataFrame:
    t = t.sort_values(["symbol", "trading_date"]).drop_duplicates(["symbol", "trading_date"], keep="last").reset_index(drop=True)
    g = t.groupby("symbol")
    for c in ("ch_pcr", "ch_straddle_day", "ch_skew", "ch_maxpain"):
        t[c + "_chg"] = g[c].diff()
    t["ch_pcr_vs_avg"] = t["ch_pcr"] / g["ch_pcr"].transform(lambda s: s.rolling(20, min_periods=5).mean())
    return t.replace([np.inf, -np.inf], np.nan)


def update(raw_dir: str | Path = "data/nse_fo/raw", out: str | Path = OUT, workers: int = 4, log=print) -> pd.DataFrame:
    """Build / extend data/nse/chain_daily.parquet from every cached bhavcopy not processed yet."""
    out = Path(out)
    old = pd.read_parquet(out) if out.exists() else pd.DataFrame()
    have = set(pd.to_datetime(old["trading_date"]).dt.date) if len(old) else set()
    files = [str(p) for p in sorted(Path(raw_dir).glob("*.zip")) if (d := file_date(p.name)) and d not in have]
    if not files:
        return old
    log(f"option-chain patterns: {len(files)} new day(s) ...")
    rows: list[dict] = []
    if workers > 1 and len(files) > 4:
        with ProcessPoolExecutor(workers) as ex:
            for r in ex.map(day_rows, files, chunksize=8):
                rows += r
    else:
        for f in files:
            rows += day_rows(f)
    base = [c for c in old.columns if not c.endswith(("_chg", "_vs_avg"))] if len(old) else None
    t = pd.concat([old[base] if base else old, pd.DataFrame(rows)], ignore_index=True)
    t = _finish(t)
    out.parent.mkdir(parents=True, exist_ok=True)
    t.to_parquet(out, index=False)
    log(f"option-chain patterns: {len(t):,} rows, {t['symbol'].nunique()} symbols, up to {t['trading_date'].max():%Y-%m-%d}")
    return t


CH_COLS = ["ch_pcr", "ch_pcr_vol", "ch_call_wall", "ch_put_wall", "ch_wall_pos", "ch_maxpain", "ch_straddle_day", "ch_skew",
           "ch_ce_write", "ch_pe_write", "ch_oi_tilt", "ch_pcr_chg", "ch_straddle_day_chg", "ch_skew_chg", "ch_maxpain_chg", "ch_pcr_vs_avg"]


def tables(path: str | Path = OUT) -> tuple[pd.DataFrame, pd.DataFrame] | None:
    """(per-stock table keyed by symbol + fo_date, NIFTY/BANKNIFTY market table keyed by fo_date) for _attach_prev."""
    p = Path(path)
    if not p.exists():
        return None
    t = pd.read_parquet(p).rename(columns={"trading_date": "fo_date"})
    stock = t[["fo_date", "symbol", "ch_spot"] + CH_COLS]
    mk = []
    for k, pre in (("NIFTY", "mch_"), ("BANKNIFTY", "bch_")):
        x = t[t["symbol"] == k][["fo_date"] + CH_COLS].copy()
        x.columns = ["fo_date"] + [pre + c[3:] for c in CH_COLS]
        mk.append(x.set_index("fo_date"))
    market = pd.concat(mk, axis=1).reset_index() if mk else pd.DataFrame()
    return stock, market


def add_now(X: pd.DataFrame) -> pd.DataFrame:
    """Yesterday's walls / max pain are fixed strikes; today's price vs those strikes is known live (uses `close` at the decision)."""
    if "ch_spot" not in X:
        return X
    s = X.pop("ch_spot")
    for c in ("ch_call_wall", "ch_put_wall", "ch_maxpain"):
        X[c + "_now"] = (1 + X[c]) * s / X["close"] - 1
    lo, hi = (1 + X["ch_put_wall"]) * s, (1 + X["ch_call_wall"]) * s
    X["ch_wall_pos_now"] = ((X["close"] - lo) / (hi - lo)).where(hi > lo)
    return X
