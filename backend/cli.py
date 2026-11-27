"""MarketMind command line.

    uv run marketmind sample                       # write synthetic demo data to data/sample
    uv run marketmind validate -c configs/sample.yaml
    uv run marketmind backtest -c configs/sample.yaml
    uv run marketmind import-bhavcopy --folder data/bhavcopy --out data/nse/prices.parquet
    uv run marketmind fetch-dhan --symbols RELIANCE,TCS --start 2018-01-01 --end 2025-12-31 \
        --out data/dhan/prices.parquet
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date

from backend.core.logging import get_logger, setup_logging

log = get_logger("marketmind")


def _cmd_sample(args) -> int:
    from backend.data.synthetic import write_sample

    paths = write_sample(args.out, seed=args.seed)
    for name, p in paths.items():
        print(f"wrote {name}: {p}")
    print("NOTE: synthetic data for testing the pipeline only - not real prices.")
    return 0


def _cmd_validate(args) -> int:
    from backend.backtesting.pipeline import prepare_data
    from backend.core.config import load_config

    cfg = load_config(args.config)
    _, report, _ = prepare_data(cfg)
    print(json.dumps(report.summary(), indent=2))
    if len(report.issues):
        print(report.issues.to_string(max_rows=args.max_rows))
    return 1 if args.strict and len(report.errors) else 0


def _cmd_backtest(args) -> int:
    from backend.backtesting.pipeline import run_research
    from backend.backtesting.report import write_report
    from backend.core.config import load_config

    cfg = load_config(args.config)
    if args.unlock_holdout:
        cfg = cfg.with_updates(split={**cfg.split.model_dump(), "unlock_holdout": True})
        log.warning("HOLDOUT UNLOCKED - use only once, for a frozen strategy")
    out = run_research(cfg)
    folder = write_report(out, args.runs_dir)
    print(f"\nReport: {folder / 'report.md'}\n")
    for line in out.summary["verdict"]:
        print(f"- {line}")
    return 0


def _cmd_import_bhavcopy(args) -> int:
    from backend.data.providers.nse_bhavcopy import NSEBhavcopyProvider
    from backend.data.storage import save_bars

    bars = NSEBhavcopyProvider(args.folder).fetch_daily(None, None, None)
    path = save_bars(bars, args.out)
    print(f"wrote {len(bars)} bars for {bars['symbol'].nunique()} symbols -> {path}")
    return 0


def _cmd_fetch_dhan(args) -> int:
    from dotenv import load_dotenv

    from backend.data.providers.dhan import DhanProvider
    from backend.data.storage import save_bars

    load_dotenv()
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    provider = DhanProvider(scrip_master_path=args.scrip_master)
    bars = provider.fetch_daily(symbols, date.fromisoformat(args.start), date.fromisoformat(args.end))
    path = save_bars(bars, args.out)
    print(f"wrote {len(bars)} bars for {bars['symbol'].nunique()} symbols -> {path}")
    return 0


def _cmd_knowledge(args) -> int:
    from backend.core.config import load_config
    from backend.intelligence.hypothesis_tester import leaderboard_markdown, run_knowledge_tests, write_knowledge_report
    from backend.intelligence.workflow import features_for

    cfg = load_config(args.config)
    report = run_knowledge_tests(cfg, features_for(cfg))
    folder = write_knowledge_report(report, args.out)
    print(leaderboard_markdown({k: v for k, v in report.items() if not k.startswith("_")}))
    print(f"wrote {folder}")
    return 0


def _cmd_train(args) -> int:
    from backend.core.config import load_config
    from backend.intelligence.workflow import State, train

    out = train(load_config(args.config), State(args.state))
    print("Knowledge verdicts:", out["knowledge"])
    print(f"Model: {out['model']['chosen_model']} | gate threshold: {out['model']['gate']['threshold']}")
    for line in out["model"]["verdict"]:
        print(f"- {line}")
    return 0


def _cmd_replay(args) -> int:
    from backend.core.config import load_config
    from backend.intelligence.workflow import State, replay

    out = replay(load_config(args.config), State(args.state), args.start, args.end)
    print(json.dumps(out, indent=2, default=str))
    return 0


def _nse_sync(folder: str, out: str, start: date, end: date | None, universe_out: str | None) -> dict:
    from backend.data.providers.nse_archive import NSEArchive

    arc = NSEArchive(folder)
    res = arc.sync(start, end)
    print(f"NSE sync: {res.downloaded} new trading days, {res.holidays} holidays, last data {res.last_date}")
    paths = arc.build(out)
    if universe_out:
        lst = arc.download_nifty200_list()
        if lst is not None:
            from pathlib import Path

            Path(universe_out).parent.mkdir(parents=True, exist_ok=True)
            Path(universe_out).write_text("# Current NIFTY 200 constituents (NSE ind_nifty200list.csv)\n"
                                          + "\n".join(lst["Symbol"].astype(str).str.strip()) + "\n", encoding="utf-8")
            Path(out).mkdir(parents=True, exist_ok=True)
            lst.to_csv(Path(out) / "companies.csv", index=False)  # Company Name, Industry, Symbol, ...
        eq = arc.download_equity_list()
        if eq is not None:
            eq.to_csv(Path(out) / "equity_list.csv", index=False)  # every NSE-listed company
            paths["universe"] = universe_out
    for k, p in paths.items():
        print(f"  {k}: {p}")
    return paths


def _cmd_nse_sync(args) -> int:
    end = date.fromisoformat(args.end) if args.end else None
    _nse_sync(args.folder, args.out, date.fromisoformat(args.start), end, args.universe)
    return 0


def _cmd_daily(args) -> int:
    from backend.core.config import load_config
    from backend.intelligence.workflow import State, daily

    cfg = load_config(args.config)
    if args.sync_nse:
        from datetime import timedelta

        _nse_sync(args.nse_folder, args.nse_out, date.today() - timedelta(days=14), None, None)
    if args.import_bhavcopy:
        from backend.data.providers.nse_bhavcopy import NSEBhavcopyProvider
        from backend.data.storage import save_bars

        bars = NSEBhavcopyProvider(args.import_bhavcopy).fetch_daily(None, None, None)
        save_bars(bars, cfg.data.prices)
        print(f"imported {len(bars)} bars -> {cfg.data.prices}")
    res = daily(cfg, State(args.state))
    print(f"Session {res['decision_date']}: {len(res['signals'])} signal(s), {len(res['watch'])} on watch, "
          f"{res['inserted']} new predictions, {res['scored']} scored")
    for s in res["signals"]:
        print(f"  SIGNAL {s['symbol']}: p={s['probability']:.0%} {s['explanation']['plan']}")
    if not res["signals"]:
        print("  No high-confidence setups today (abstaining is a valid answer).")
    return 0


def _cmd_demo(args) -> int:
    """Synthetic data -> backtest -> knowledge + model -> replay -> today's scan."""
    import shutil
    from pathlib import Path

    from backend.backtesting.pipeline import run_research
    from backend.backtesting.report import write_report
    from backend.core.config import load_config
    from backend.data.synthetic import write_sample
    from backend.intelligence.workflow import State, daily, replay, train

    write_sample("data/sample")
    cfg = load_config("configs/sample.yaml")
    print("1/4 backtest ...")
    write_report(run_research(cfg), "runs")
    state_dir = Path(args.state)
    if args.fresh and state_dir.exists():
        shutil.rmtree(state_dir)
    st = State(state_dir)
    print("2/4 knowledge tests + meta-model ...")
    train(cfg, st)
    print("3/4 walk-forward replay (paper track record) ...")
    replay(cfg, st)
    print("4/4 evening scan ...")
    res = daily(cfg, st)
    print(f"done: {len(res['signals'])} signal(s) on {res['decision_date']}. Run: uv run marketmind dashboard")
    return 0


def _cmd_dashboard(args) -> int:
    import webbrowser

    import uvicorn

    from backend.api import create_app

    if args.host not in ("127.0.0.1", "localhost"):
        log.warning("dashboard has NO authentication; binding to %s exposes it to your network", args.host)
    url = f"http://{args.host}:{args.port}/"
    print(f"MarketMind dashboard: {url}  (Ctrl+C to stop)")
    if not args.no_browser:
        webbrowser.open(url)
    import threading

    from backend.intraday.radar import background_loop

    threading.Thread(target=background_loop, args=(".", args.state), daemon=True, name="fo-radar").start()

    def paper_engine():
        # limit / stop-loss / target paper orders are checked against live prices every 3 s
        import time as _t

        while True:
            try:
                app.state.paper_tick()
            except Exception as exc:  # noqa: BLE001
                log.warning("paper engine: %s", exc)
            _t.sleep(3)

    app = create_app(".", args.runs_dir, args.state, args.config)
    threading.Thread(target=app.state.warm, daemon=True, name="warm-cache").start()
    threading.Thread(target=paper_engine, daemon=True, name="paper-engine").start()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="marketmind", description="MarketMind AI research engine")
    p.add_argument("--log-level", default="INFO")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("sample", help="write deterministic synthetic demo data")
    s.add_argument("--out", default="data/sample")
    s.add_argument("--seed", type=int, default=7)
    s.set_defaults(func=_cmd_sample)

    v = sub.add_parser("validate", help="validate the configured price data")
    v.add_argument("-c", "--config", required=True)
    v.add_argument("--strict", action="store_true", help="exit 1 if any errors")
    v.add_argument("--max-rows", type=int, default=50)
    v.set_defaults(func=_cmd_validate)

    b = sub.add_parser("backtest", help="run research backtest and write a report")
    b.add_argument("-c", "--config", required=True)
    b.add_argument("--runs-dir", default="runs")
    b.add_argument("--unlock-holdout", action="store_true", help="include the final holdout period (use once)")
    b.set_defaults(func=_cmd_backtest)

    ib = sub.add_parser("import-bhavcopy", help="parse downloaded NSE bhavcopy CSVs")
    ib.add_argument("--folder", required=True)
    ib.add_argument("--out", required=True)
    ib.set_defaults(func=_cmd_import_bhavcopy)

    fd = sub.add_parser("fetch-dhan", help="download daily bars from DhanHQ (needs Data API subscription)")
    fd.add_argument("--symbols", required=True, help="comma-separated NSE symbols, e.g. RELIANCE,TCS")
    fd.add_argument("--start", required=True)
    fd.add_argument("--end", required=True)
    fd.add_argument("--out", required=True)
    fd.add_argument("--scrip-master", default="data/dhan/api-scrip-master.csv")
    fd.set_defaults(func=_cmd_fetch_dhan)

    db = sub.add_parser("dashboard", help="open the local web dashboard (progress + results)")
    db.add_argument("--host", default="127.0.0.1")
    db.add_argument("--port", type=int, default=8765)
    db.add_argument("--runs-dir", default="runs")
    db.add_argument("--state", default="data/state")
    db.add_argument("--config", default="configs/nse.yaml")
    db.add_argument("--no-browser", action="store_true")
    db.set_defaults(func=_cmd_dashboard)

    kn = sub.add_parser("knowledge", help="test every knowledge entry and write the leaderboard")
    kn.add_argument("-c", "--config", required=True)
    kn.add_argument("--out", default="runs/knowledge")
    kn.set_defaults(func=_cmd_knowledge)

    for name, fn, hlp in (("train", _cmd_train, "knowledge tests + train/calibrate the meta-model"),
                          ("replay", _cmd_replay, "walk-forward paper track record with the frozen model"),
                          ("daily", _cmd_daily, "evening scan of the latest session (run after market close)")):
        sp = sub.add_parser(name, help=hlp)
        sp.add_argument("-c", "--config", required=True)
        sp.add_argument("--state", default="data/state")
        if name == "replay":
            sp.add_argument("--start")
            sp.add_argument("--end")
        if name == "daily":
            sp.add_argument("--import-bhavcopy", metavar="FOLDER", help="re-import bhavcopy CSVs first")
            sp.add_argument("--sync-nse", action="store_true", help="download the latest NSE archive files first")
            sp.add_argument("--nse-folder", default="data/bhavcopy")
            sp.add_argument("--nse-out", default="data/nse")
        sp.set_defaults(func=fn)

    ns = sub.add_parser("nse-sync", help="download free NSE bhavcopy/delivery/index archives and build data/nse")
    ns.add_argument("--start", default="2015-01-01")
    ns.add_argument("--end")
    ns.add_argument("--folder", default="data/bhavcopy", help="raw file cache")
    ns.add_argument("--out", default="data/nse")
    ns.add_argument("--universe", default="configs/universe_nifty200.txt", help="write current Nifty 200 list here")
    ns.set_defaults(func=_cmd_nse_sync)

    lg = sub.add_parser("logos", help="download company logos once (Wikidata by ISIN, else official site icon) into data/logos")
    lg.add_argument("--companies", default="data/nse/companies.csv")
    lg.add_argument("--all", action="store_true", help="every NSE-listed company (data/nse/equity_list.csv)")
    lg.add_argument("--out", default="data/logos")
    lg.add_argument("--no-upgrade", action="store_true", help="don't replace earlier favicon-quality logos")
    lg.set_defaults(func=_cmd_logos)

    it = sub.add_parser("intraday", help="download 5-min candles from Kotak Neo (read-only) and test intraday strategies")
    it.add_argument("--download", action="store_true", help="fetch/refresh candles first (resumable)")
    it.add_argument("--years", type=float, default=3.0)
    it.add_argument("--stocks", type=int, default=50, help="most-traded N stocks of the research universe")
    it.add_argument("--data", default="data/intraday/5min")
    it.add_argument("--out", default="data/state/intraday.json")
    it.add_argument("--fo", action="store_true", help="download every F&O stock (data/nse/fo_stocks.csv) instead of the top N")
    it.set_defaults(func=_cmd_intraday)

    fs = sub.add_parser("fo-sync", help="download free NSE F&O bhavcopy + participant OI and build data/nse/fo_daily.parquet")
    fs.add_argument("--years", type=float, default=3.1)
    fs.set_defaults(func=_cmd_fo_sync)

    ig = sub.add_parser("ipo-gmp", help="log today's grey-market premium for live IPOs (to check GMP against real listings)")
    ig.add_argument("--state", default="data/state")
    ig.set_defaults(func=_cmd_ipo_gmp)
    nh = sub.add_parser("nse-holidays", help="download NSE's official trading-holiday list for the year (data/nse/market_holidays.csv)")
    nh.set_defaults(func=_cmd_nse_holidays)
    rs = sub.add_parser("range-score", help="score the saved 80%% ranges against the real 5-min prices (data/state/range_score.json)")
    rs.add_argument("--state", default="data/state")
    rs.add_argument("--rescore", action="store_true", help="score every saved day again")
    rs.set_defaults(func=_cmd_range_score)

    fm = sub.add_parser("fo-model", help="train + honestly test the intraday F&O confidence model")
    fm.add_argument("--data", default="data/intraday/5min")
    fm.add_argument("--state", default="data/state")
    fm.add_argument("--reuse", action="store_true", help="reuse data/intraday/fo_features.parquet")
    fm.set_defaults(func=_cmd_fo_model)

    fst = sub.add_parser("fo-strategy", help="radar v2: events calendar + stop/target, long/short, futures-cost trade plans")
    fst.add_argument("--data", default="data/intraday/5min")
    fst.add_argument("--state", default="data/state")
    fst.add_argument("--events", action="store_true", help="download/refresh the NSE events calendar first")
    fst.add_argument("--resim", action="store_true", help="re-run the trade simulation even if cached")
    fst.set_defaults(func=_cmd_fo_strategy)

    pp = sub.add_parser("paper", help="live paper trading: settle finished days and print the record (never places orders)")
    pp.add_argument("--state", default="data/state")
    pp.add_argument("--settle", action="store_true", help="settle open paper trades with Kotak 5-min candles first")
    pp.set_defaults(func=_cmd_paper)

    sp = sub.add_parser("set-pin", help="set the login PIN (needed when the dashboard is reachable from the internet)")
    sp.add_argument("--off", action="store_true", help="remove the PIN (local PC use only)")
    sp.set_defaults(func=_cmd_set_pin)
    fop = sub.add_parser("fo-options", help="option-chain AI: index model + move distributions + honest checks")
    fop.add_argument("--state", default="data/state")
    fop.add_argument("--download", action="store_true", help="refresh index 5-min candles from Kotak first")
    fop.set_defaults(func=_cmd_fo_options)

    rd = sub.add_parser("radar", help="score F&O stocks now (market hours) and write data/state/radar.json")
    rd.add_argument("--state", default="data/state")
    rd.add_argument("--loop", action="store_true", help="keep running: score at every decision time until 15:15")
    rd.set_defaults(func=_cmd_radar)

    dm = sub.add_parser("demo", help="run everything on synthetic data (backtest, train, replay, scan)")
    dm.add_argument("--state", default="data/state")
    dm.add_argument("--fresh", action="store_true", help="delete existing state first")
    dm.set_defaults(func=_cmd_demo)
    return p


def _cmd_fo_options(args) -> int:
    import json
    from datetime import date, timedelta
    from pathlib import Path

    from backend.intraday import options

    if args.download:
        from backend.intraday.data import download_indices
        from backend.live.kotak_neo import from_env

        end = date.today() - timedelta(days=1)
        print(download_indices(from_env(Path("data/live")), options.IDX_KEYS, end - timedelta(days=3 * 365), end))
    rep = options.build_all(".", args.state)
    Path(args.state, "options_model.json").write_text(json.dumps(rep, default=str), encoding="utf-8")
    i = rep.get("indices", {})
    if i:
        print(f"Index model: AUC test {i['auc_test']:.3f} (val {i['auc_validation']:.3f}); up-rate top 10% {i['hit_rate_top10_test']:.1%}, "
              f"bottom 10% {i['hit_rate_bottom10_test']:.1%}, all {i['base_rate_test']:.1%}")
        for k, v in i.get("simulated_options_test", {}).items():
            print(f"  simulated {k}: {v['trades']} trades, win {v['win_rate']:.1%}, avg {v['avg_return_on_premium']:+.1%} of premium")
        print("  index move calibration: AI better than normal =", i["calibration_test"]["ai_better"])
    s = rep.get("stocks", {})
    if s:
        print("Stock move calibration: AI better than normal =", s["calibration_test"]["ai_better"])
    return 0


def _cmd_fo_model(args) -> int:
    import json
    import time
    from pathlib import Path

    from backend.intraday import data as idata
    from backend.intraday import features, model

    t0 = time.time()
    feat_path = Path(args.data).parent / "fo_features.parquet"
    if args.reuse and feat_path.exists():
        import pandas as pd

        X = pd.read_parquet(feat_path)
        print(f"Reusing {len(X):,} cached samples ...")
        bundle, rep = model.train(X)
        return _fo_model_report(args, bundle, rep, t0)
    data = idata.load(args.data)
    fo = Path("data/nse/fo_stocks.csv")
    if fo.exists():
        import pandas as pd

        keep = set(pd.read_csv(fo)["symbol"]) | {"NIFTY"}
        data = {k: v for k, v in data.items() if k in keep}
    print(f"Building features for {len(data) - 1} F&O stocks ...")
    X = features.build(data)
    X.to_parquet(feat_path, index=False)
    print(f"{len(X):,} samples x {len(features.feature_columns(X))} features ({time.time() - t0:.0f}s). Training ...")
    bundle, rep = model.train(X)
    return _fo_model_report(args, bundle, rep, t0)


def _fo_model_report(args, bundle, rep, t0) -> int:
    import json
    import time
    from pathlib import Path

    from backend.intraday import model

    st = Path(args.state)
    model.save(bundle, st / "fo_model" / "model.pkl")
    (st / "fo_model.json").write_text(json.dumps(rep, default=str), encoding="utf-8")
    t = rep["test"]
    print(f"Test {rep['periods']['test'][0]} -> {rep['periods']['test'][1]}: chosen {rep['chosen_model']} | "
          + ", ".join(f"{k} val {v['auc_validation']:.3f}/test {v['auc_test']:.3f}" for k, v in rep["model_comparison"].items()))
    print(f"AUC {t['auc']:.3f} (coin toss 0.500), hit rate top 10% {t['hit_rate_top10']:.1%} vs all {t['hit_rate_all']:.1%}.")
    b = t["buy_line_picks"]
    print(f"Buy line {rep['gate']['validation_threshold']}: {b.get('trades', 0)} test trades, "
          f"avg {(b.get('mean_net') or 0) * 100:+.3f}%/trade after costs, win {b.get('win_rate', 0):.1%}. "
          f"Gate {'OPEN' if rep['gate']['open'] else 'CLOSED'}: {'; '.join(rep['gate']['reasons']) or 'passed'} ({time.time() - t0:.0f}s)")
    return 0


def _cmd_fo_strategy(args) -> int:
    """Radar v2: events calendar + realistic trade plans (stop/target, long/short, futures costs, top 3 a day)."""
    import json
    import shutil
    import time
    from datetime import date
    from pathlib import Path

    import pandas as pd

    from backend.data.providers.nse_events import event_features, sync_events
    from backend.intraday import data as idata
    from backend.intraday import model, strategy

    t0 = time.time()
    st = Path(args.state)
    feat_path = Path(args.data).parent / "fo_features.parquet"
    if not feat_path.exists():
        print("Run `marketmind fo-model` first (builds the features).")
        return 1
    X = pd.read_parquet(feat_path)
    if args.events:
        sessions = sorted({d.date() for d in X["date"].unique()})
        sync_events(sessions[0], date.today(), sessions)
    X = event_features(X, ".")
    X.to_parquet(feat_path, index=False)
    print(f"{len(X):,} samples, {len(features_cols := model.feature_columns(X))} inputs incl. events ({time.time() - t0:.0f}s)")
    # 1) the radar model again, now with the events inputs (before/after on the same exam months)
    before = json.loads((st / "fo_model.json").read_text(encoding="utf-8")) if (st / "fo_model.json").exists() else None
    if before and not (st / "fo_model_v1.json").exists():
        shutil.copy(st / "fo_model.json", st / "fo_model_v1.json")
        shutil.copy(st / "fo_model" / "model.pkl", st / "fo_model" / "model_v1.pkl")
    bundle, rep = model.train(X)
    _fo_model_report(args, bundle, rep, t0)
    # 2) trade plans
    sims_path = Path(args.data).parent / "fo_sims.parquet"
    if sims_path.exists() and len(pd.read_parquet(sims_path, columns=["g_long_close"])) == len(X) and not args.resim:
        sims = pd.read_parquet(sims_path)
    else:
        print("Simulating stop/target exits for every moment (a few minutes) ...")
        sims = strategy.simulate(idata.load(args.data), X[["symbol", "date", "hm"]])
        sims.to_parquet(sims_path, index=False)
    print(f"Trade simulation ready ({time.time() - t0:.0f}s). Searching plans on validation ...")
    sb, sr = strategy.search(X, sims)
    v1 = json.loads((st / "fo_model_v1.json").read_text(encoding="utf-8")) if (st / "fo_model_v1.json").exists() else before
    sr["before_after"] = {
        "v1": _radar_summary(v1), "v1_events": _radar_summary(rep),
    }
    model.save(sb, st / "fo_strategy" / "model.pkl")
    (st / "fo_strategy.json").write_text(json.dumps(sr, default=str), encoding="utf-8")
    c = sr["chosen"]
    if c:
        v = sr["variants"][c]
        print(f"Chosen on validation: {c} (line {v['line']:.3f}) | exam: {v['test'].get('trades', 0)} trades, "
              f"{(v['test'].get('mean_net') or 0) * 100:+.3f}%/trade after costs, win {v['test'].get('win_rate', 0):.1%}, "
              f"t {v['test'].get('t') or 0:.2f}")
    print(f"Gate {'OPEN' if sr['gate']['open'] else 'CLOSED'}: {'; '.join(sr['gate']['reasons']) or 'passed'} ({time.time() - t0:.0f}s)")
    return 0




def _cmd_set_pin(args) -> int:
    import getpass
    import re as _re
    from pathlib import Path

    from backend.api.auth import hash_pin

    env = Path(".env")
    lines = [ln for ln in (env.read_text(encoding="utf-8").splitlines() if env.exists() else []) if not ln.startswith(("LT_PIN_HASH=", "LT_SECRET="))]
    if not args.off:
        pin = getpass.getpass("New PIN (4-12 digits): ")
        if not _re.fullmatch(r"\d{4,12}", pin) or pin != getpass.getpass("Repeat PIN: "):
            print("PIN must be 4-12 digits and both entries must match.")
            return 1
        import secrets

        lines += [f"LT_PIN_HASH={hash_pin(pin)}", f"LT_SECRET={secrets.token_hex(32)}"]
    env.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("PIN removed." if args.off else "PIN saved (hash only). Restart the dashboard.")
    return 0


def _cmd_paper(args) -> int:
    from pathlib import Path

    from backend.intraday import paper

    if args.settle:
        from backend.live.kotak_neo import from_env

        n = paper.settle(from_env(Path("data/live")), ".")
        print(f"Settled {n} paper trade(s).")
    rep = paper.report(".", Path(args.state))
    print(paper.summary_line(rep))
    for rule, st in rep["by_rule"].items():
        if st.get("trades"):
            print(f"  {rule:10s} {st['trades']} trades, win {st['win_rate']:.0%}, avg {st['mean_net'] * 100:+.3f}%/trade, total Rs {st['rs_total']:+,.0f}")
    return 0


def _radar_summary(rep: dict | None) -> dict | None:
    if not rep:
        return None
    t = rep.get("test") or {}
    top = t.get("top_decile_picks") or {}
    return {"auc": t.get("auc"), "hit_rate_top10": t.get("hit_rate_top10"), "hit_rate_all": t.get("hit_rate_all"),
            "top10_mean_net": top.get("mean_net"), "n_features": rep.get("n_features"), "gate_open": (rep.get("gate") or {}).get("open"),
            "costs_round_trip": rep.get("costs_round_trip")}


def _cmd_radar(args) -> int:
    from backend.intraday.radar import run_radar

    return run_radar(args.state, loop=args.loop)


def _cmd_nse_holidays(args) -> int:
    from backend.data import holidays as hol

    df = hol.fetch_official(".")
    nxt = [r for r in df.itertuples() if r.date >= __import__("datetime").date.today().isoformat()][:3]
    print(f"NSE holidays: {len(df)} saved; next: " + (", ".join(f"{r.date} {r.description}" for r in nxt) or "none listed"))
    return 0


def _cmd_range_score(args) -> int:
    from backend.intraday import range_score

    s = range_score.summary(range_score.score(".", args.state, rescore=args.rescore))
    a = s["all"]
    if not a["days"]:
        print("Range scorecard: no scored days yet.")
        return 0
    f = lambda k, b: "–" if a[k][b]["held"] is None else f"{a[k][b]['held']:.0%}"  # noqa: E731
    print(f"Range scorecard: {a['days']} days. 80% band held {f('hour', '80')} (next hour), {f('close', '80')} (by 15:15); "
          f"50% band {f('hour', '50')} / {f('close', '50')}; 90% band {f('hour', '90')} / {f('close', '90')}.")
    return 0


def _cmd_ipo_gmp(args) -> int:
    from datetime import date

    from backend.data.providers import ipo

    items = ipo.merge_gmp(ipo.list_ipos(ipo.NSE()), ipo.fetch_gmp())
    log = ipo.record_gmp(args.state, items, date.today().isoformat())
    print(f"GMP log: {len(log)} IPOs tracked, {sum(1 for i in items if i.get('gmp') is not None and i.get('status') != 'listed')} live readings today.")
    return 0


def _cmd_fo_sync(args) -> int:
    from datetime import date, timedelta

    from backend.data.providers.nse_fo import sessions_from_prices, sync_fo

    start = date.today() - timedelta(days=int(365 * args.years))
    sess = sessions_from_prices("data/nse/prices.parquet", start)
    print(f"F&O archive: {len(sess)} sessions from {start} (cached files are reused) ...")
    print(sync_fo(start, date.today(), sess))
    from backend.intraday import chain

    chain.update()  # option-chain patterns (walls, max pain, PCR, skew) for the new days
    return 0


def _cmd_intraday(args) -> int:
    import json
    from datetime import date, datetime, timedelta
    from pathlib import Path

    from backend.intraday import data as idata
    from backend.intraday.tester import run

    if args.download:
        from backend.live.kotak_neo import IST, from_env

        neo = from_env(Path("data/live"))
        syms = idata.pick_universe("data/nse/prices.parquet", "configs/universe_nifty200.txt", args.stocks)
        if args.fo:
            import pandas as pd

            fo = pd.read_csv("data/nse/fo_stocks.csv")["symbol"].tolist()
            syms = syms + [s for s in fo if s not in syms]
        now_ist = datetime.now(IST)
        # after the close (the evening job runs at 19:30) today's candles are final, so include today
        end = now_ist.date() - timedelta(days=0 if now_ist.hour * 100 + now_ist.minute >= 1545 else 1)
        start = max(end - timedelta(days=int(365 * args.years)), date.today() - timedelta(days=5 * 365 - 5))
        print(f"Downloading 5-min candles {start} -> {end} for NIFTY + {len(syms)} stocks (resumable) ...")
        idata.download(neo, syms, start, end, args.data)
        from backend.intraday import options as _opt

        print("indices:", idata.download_indices(neo, _opt.IDX_KEYS, start, end, args.data))
    data = idata.load(args.data)
    if not data:
        print("No intraday candles yet. Run: uv run marketmind intraday --download")
        return 1
    trades, rep = run(data)
    rep["generated"] = datetime.now().isoformat(timespec="seconds")
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(rep, default=str), encoding="utf-8")
    trades.to_parquet(Path(args.out).with_suffix(".trades.parquet"), index=False)
    c = rep["counts"]
    print(f"Intraday: {len(trades)} trades on {len(rep['symbols'])} stocks, {rep['first_date']} -> {rep['last_date']} "
          f"(unseen period from {rep['split_date']}). Works {c['validated']}, maybe {c['promising']}, "
          f"no edge {c['no_edge']}, loses {c['negative']}, too few {c['insufficient_data']}.")
    for r in rep["results"][:5]:
        o = r["out_of_sample"]
        print(f"  {r['name']}: {r['verdict']}, recent {o.get('trades', 0)} trades, avg {(o.get('mean_net') or 0) * 100:+.3f}%/trade after costs")
    return 0


def _cmd_logos(args) -> int:
    import os

    from dotenv import load_dotenv

    load_dotenv()
    from backend.data.logos import fetch_all, fetch_logos

    s = fetch_all("data/nse/equity_list.csv", args.out, upgrade=not args.no_upgrade)
    print(f"Broker logo files: {s['new']} new, {s['upgraded']} upgraded (old ones in {args.out}/_old), "
          f"{s['kept']} kept, {s['missing']} still missing.")
    if not s["missing"] or not os.environ.get("LOGO_CONTACT"):
        if s["missing"]:
            print("For the rest via Wikidata/websites, add LOGO_CONTACT=your-email to .env and rerun.")
        return 0
    try:
        stats = fetch_logos("data/nse/equity_list.csv" if args.all else args.companies, args.out)
    except RuntimeError as exc:
        print(exc)
        return 1
    print(f"Logos: {stats['wikidata']} from Wikidata, {stats['website']} from company websites, "
          f"{stats['missing']} not found (shown as initials), {stats['existing']} already present.")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    setup_logging(args.log_level)
    try:
        return args.func(args)
    except (FileNotFoundError, ValueError, KeyError) as exc:
        log.error("%s: %s", type(exc).__name__, exc)
        return 2
    except RuntimeError as exc:  # e.g. DhanAPIError
        log.error("%s", exc)
        return 3


if __name__ == "__main__":
    sys.exit(main())
