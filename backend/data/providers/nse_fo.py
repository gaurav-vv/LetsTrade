"""Free NSE F&O archives: daily F&O bhavcopy (futures/options OI per stock) and participant-wise OI.

Files are cached in data/nse_fo/raw (never re-downloaded) via NSEArchive's polite getter.
Built outputs (data/nse/):
- fo_stocks.csv              current F&O stock list (from fo_mktlots.csv)
- fo_daily.parquet           per date x symbol: near-month futures close/OI/volume, OI change (all expiries),
                             futures basis vs spot, option CE/PE OI and their changes, PCR
- participant_oi.parquet     per date: net long contracts of Client/DII/FII/Pro in index futures, index calls, index puts
"""

from __future__ import annotations

import io
import zipfile
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from backend.core.logging import get_logger
from backend.data.providers.nse_archive import BASE, MON, NSEArchive

log = get_logger(__name__)
UDIFF_FO_FROM = date(2024, 7, 8)


def url_fo(d: date) -> str:
    if d >= UDIFF_FO_FROM:
        return f"{BASE}/content/fo/BhavCopy_NSE_FO_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"
    return f"{BASE}/content/historical/DERIVATIVES/{d.year}/{MON[d.month - 1]}/fo{d:%d}{MON[d.month - 1]}{d.year}bhav.csv.zip"


def url_participant(d: date) -> str:
    return f"{BASE}/content/nsccl/fao_participant_oi_{d:%d%m%Y}.csv"


URL_LOTS = f"{BASE}/content/fo/fo_mktlots.csv"


def parse_fo_bhavcopy(content: bytes, d: date) -> pd.DataFrame:
    """Normalise either format to: symbol, kind (FUT/CE/PE), expiry, close, oi, oi_chg, volume, underlying."""
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        raw = pd.read_csv(io.BytesIO(z.read(z.namelist()[0])), dtype=str)
    raw.columns = [c.strip() for c in raw.columns]
    if "TckrSymb" in raw.columns:
        tp = raw["FinInstrmTp"].str.strip()
        raw = raw[tp.isin(["STF", "STO"])]
        kind = raw["OptnTp"].fillna("").str.strip().where(raw["FinInstrmTp"].str.strip() == "STO", "FUT")
        df = pd.DataFrame({"symbol": raw["TckrSymb"].str.strip(), "kind": kind, "expiry": raw["XpryDt"].str.strip(),
                           "close": raw["ClsPric"], "settle": raw["SttlmPric"], "oi": raw["OpnIntrst"], "oi_chg": raw["ChngInOpnIntrst"],
                           "volume": raw["TtlTradgVol"], "underlying": raw["UndrlygPric"]})
    else:
        inst = raw["INSTRUMENT"].str.strip()
        raw = raw[inst.isin(["FUTSTK", "OPTSTK"])]
        kind = raw["OPTION_TYP"].str.strip().where(raw["INSTRUMENT"].str.strip() == "OPTSTK", "FUT")
        df = pd.DataFrame({"symbol": raw["SYMBOL"].str.strip(), "kind": kind,
                           "expiry": pd.to_datetime(raw["EXPIRY_DT"].str.strip(), format="%d-%b-%Y", errors="coerce").dt.strftime("%Y-%m-%d"),
                           "close": raw["CLOSE"], "settle": raw["SETTLE_PR"], "oi": raw["OPEN_INT"], "oi_chg": raw["CHG_IN_OI"],
                           "volume": raw["CONTRACTS"], "underlying": None})
    for c in ["close", "settle", "oi", "oi_chg", "volume", "underlying"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["trading_date"] = pd.Timestamp(d)
    return df


def summarise_fo_day(df: pd.DataFrame) -> pd.DataFrame:
    """One row per stock for the day."""
    fut = df[df["kind"] == "FUT"]
    if fut.empty:
        return pd.DataFrame()
    near = fut.sort_values("expiry").groupby("symbol").head(1).set_index("symbol")
    agg = fut.groupby("symbol").agg(fut_oi=("oi", "sum"), fut_oi_chg=("oi_chg", "sum"), fut_volume=("volume", "sum"))
    opt = df[df["kind"].isin(["CE", "PE"])]
    o = opt.pivot_table(index="symbol", columns="kind", values=["oi", "oi_chg", "volume"], aggfunc="sum")
    o.columns = [f"{a}_{b.lower()}" for a, b in o.columns]
    out = agg.join(near[["close", "expiry", "underlying"]].rename(columns={"close": "fut_close", "expiry": "near_expiry"})).join(o)
    out["pcr_oi"] = out.get("oi_pe") / out.get("oi_ce").replace(0, pd.NA)
    out["trading_date"] = df["trading_date"].iloc[0]
    return out.reset_index()


def parse_participant(content: bytes, d: date) -> dict | None:
    lines = [ln for ln in content.decode("utf-8", "replace").splitlines() if ln.strip()]
    hdr = next((i for i, ln in enumerate(lines) if ln.lower().startswith("client type")), None)
    if hdr is None:
        return None
    t = pd.read_csv(io.StringIO("\n".join(lines[hdr:])), dtype=str)
    t.columns = [c.strip() for c in t.columns]
    t = t.set_index(t.columns[0])
    t.index = t.index.str.strip()
    t = t.apply(lambda s: pd.to_numeric(s.str.strip(), errors="coerce"))
    row: dict = {"trading_date": pd.Timestamp(d)}
    for who in ["Client", "DII", "FII", "Pro"]:
        if who not in t.index:
            continue
        r = t.loc[who]
        k = who.lower()
        row[f"{k}_idx_fut_net"] = r["Future Index Long"] - r["Future Index Short"]
        row[f"{k}_idx_call_net"] = r["Option Index Call Long"] - r["Option Index Call Short"]
        row[f"{k}_idx_put_net"] = r["Option Index Put Long"] - r["Option Index Put Short"]
        row[f"{k}_stk_fut_net"] = r["Future Stock Long"] - r["Future Stock Short"]
    return row


def sync_fo(start: date, end: date, sessions: list[date], folder: str | Path = "data/nse_fo", out_dir: str | Path = "data/nse",
            archive: NSEArchive | None = None) -> dict:
    """Download F&O bhavcopy + participant OI for each NSE session date and build the parquet files."""
    arc = archive or NSEArchive(folder)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    days, parts = [], []
    todo = [d for d in sessions if start <= d <= end]
    for i, d in enumerate(todo, 1):
        try:
            c = arc._get(url_fo(d))
            if c:
                s = summarise_fo_day(parse_fo_bhavcopy(c, d))
                if len(s):
                    days.append(s)
            p = arc._get(url_participant(d))
            if p:
                row = parse_participant(p, d)
                if row:
                    parts.append(row)
        except Exception as exc:  # noqa: BLE001 - skip a bad day, keep going
            log.warning("F&O %s: %s", d, exc)
        if i % 50 == 0:
            log.info("F&O archive %d/%d (%s)", i, len(todo), d)
    fo = pd.concat(days, ignore_index=True) if days else pd.DataFrame()
    po = pd.DataFrame(parts)
    if len(fo):
        fo.to_parquet(out / "fo_daily.parquet", index=False)
    if len(po):
        po.to_parquet(out / "participant_oi.parquet", index=False)
    try:
        lots = arc.client.get(URL_LOTS)
        if lots.status_code == 200:
            write_fo_list(lots.content, out / "fo_stocks.csv")
    except Exception as exc:  # noqa: BLE001
        log.warning("fo_mktlots: %s", exc)
    return {"days": len(days), "participant_days": len(parts), "rows": len(fo)}


def write_fo_list(content: bytes, path: Path) -> list[str]:
    t = pd.read_csv(io.BytesIO(content), dtype=str)
    t.columns = [c.strip() for c in t.columns]
    sym = t["SYMBOL"].str.strip()
    i0 = sym[sym.str.lower() == "symbol"].index
    stocks = sym.loc[i0[0] + 1:] if len(i0) else sym
    lot = t.iloc[:, 2].str.strip()
    df = pd.DataFrame({"symbol": stocks, "name": t.loc[stocks.index, "UNDERLYING"].str.strip(), "lot": lot.loc[stocks.index]})
    df = df[df["symbol"].str.match(r"^[A-Z0-9&\-]+$", na=False)]
    df.to_csv(path, index=False)
    return df["symbol"].tolist()


def eod_chain(symbol: str, raw_dir: str | Path = "data/nse_fo/raw", expiry: str | None = None, around: int = 15) -> dict | None:
    """Option chain from the latest cached NSE F&O bhavcopy (end of day). Works for stocks and indices."""
    files = sorted(Path(raw_dir).glob("BhavCopy_NSE_FO_0_0_0_*_F_0000.csv.zip"))
    if not files:
        return None
    f = files[-1]
    d = date(int(f.name[22:26]), int(f.name[26:28]), int(f.name[28:30]))
    with zipfile.ZipFile(f) as z:
        raw = pd.read_csv(io.BytesIO(z.read(z.namelist()[0])), dtype=str)
    raw = raw[(raw["TckrSymb"].str.strip() == symbol.upper()) & raw["FinInstrmTp"].str.strip().isin(["STO", "IDO"])]
    if raw.empty:
        return None
    exps = sorted(raw["XpryDt"].str.strip().unique())
    ex = expiry if expiry in exps else exps[0]
    r = raw[raw["XpryDt"].str.strip() == ex]
    num = lambda c: pd.to_numeric(r[c], errors="coerce")  # noqa: E731
    t = pd.DataFrame({"strike": num("StrkPric"), "kind": r["OptnTp"].str.strip(), "ltp": num("ClsPric"), "prev": num("PrvsClsgPric"),
                      "oi": num("OpnIntrst"), "oi_chg": num("ChngInOpnIntrst"), "vol": num("TtlTradgVol"), "sym": r["FinInstrmNm"].str.strip()})
    spot = float(pd.to_numeric(r["UndrlygPric"], errors="coerce").dropna().iloc[0])
    lot = float(pd.to_numeric(r["NewBrdLotQty"], errors="coerce").dropna().iloc[0])
    ks = np.sort(t["strike"].unique())
    i = int(np.searchsorted(ks, spot))
    ks = ks[max(0, i - around): i + around]
    strikes = []
    for k in ks:
        row = {"strike": float(k), "ce": None, "pe": None}
        for kind in ("CE", "PE"):
            x = t[(t["strike"] == k) & (t["kind"] == kind)]
            if len(x):
                x = x.iloc[0]
                row[kind.lower()] = {"symbol": x["sym"], "neo": None, "ltp": float(x["ltp"]), "change": float(x["ltp"] - x["prev"]),
                                     "change_pct": float((x["ltp"] - x["prev"]) / x["prev"]) if x["prev"] else None,
                                     "oi": float(x["oi"]), "oi_change": float(x["oi_chg"]), "volume": float(x["vol"])}
        strikes.append(row)
    ce = sum((s["ce"] or {}).get("oi") or 0 for s in strikes)
    pe = sum((s["pe"] or {}).get("oi") or 0 for s in strikes)
    from backend.live.kotak_neo import max_pain

    return {"underlying": symbol.upper(), "expiry": ex, "expiries": exps, "lot_size": lot, "spot": spot, "future": None, "strikes": strikes,
            "total_ce_oi": ce, "total_pe_oi": pe, "pcr": pe / ce if ce else None, "max_pain": max_pain(strikes),
            "source": "eod", "as_of": d.isoformat()}


def sessions_from_prices(prices_parquet: str | Path, start: date) -> list[date]:
    s = pd.read_parquet(prices_parquet, columns=["trading_date"], filters=[("symbol", "==", "RELIANCE")])["trading_date"]
    return sorted(d for d in pd.to_datetime(s).dt.date if d >= start)


def default_start() -> date:
    return date.today() - timedelta(days=3 * 365 + 10)
