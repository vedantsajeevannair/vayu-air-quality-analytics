"""Command-line entry point: vayu <ingest|build|test|model|forecast|report|run>."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date

import pandas as pd

from . import forecast as FC
from . import models as M
from . import quality as Q
from . import report as R
from . import warehouse as W
from .config import REPORT_DIR, ensure_dirs
from .ingest import ingest_forecast, ingest_history


def _log(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(message)s",
        stream=sys.stdout,
    )


def cmd_ingest(args) -> int:
    if args.forecast_only:
        df = ingest_forecast(days=args.days)
        print(f"forecast rows: {len(df):,}")
        return 0
    counts = ingest_history(
        start=date.fromisoformat(args.start) if args.start else None,
        refresh=args.refresh,
        city_ids=args.cities,
    )
    print(f"history rows: {counts}")
    df = ingest_forecast(days=args.days, city_ids=args.cities)
    print(f"forecast rows: {len(df):,}")
    return 0


def cmd_build(args) -> int:
    counts = W.build(rebuild_index=not args.skip_index)
    print("\nwarehouse tables")
    for name, n in counts.items():
        print(f"  {name:24s} {n:>10,}")
    return 0


def cmd_test(args) -> int:
    results = Q.run()
    passed, warned, failed = Q.summarise(results)
    results.to_csv(REPORT_DIR / "data_quality.csv", index=False)
    print(f"\n{passed} passed · {warned} warnings · {failed} failures")
    if failed:
        print("\nfailures:")
        for _, r in results[results.status == Q.ERROR].iterrows():
            print(f"  {r['check']}: {r['description']} ({r['offending_rows']} rows)")
    return 1 if failed and not args.no_fail else 0


def cmd_model(args) -> int:
    daily = W.query("SELECT * FROM fct_aqi_daily ORDER BY city_id, obs_date")
    result = M.backtest(daily, n_folds=args.folds)
    M.save(result)
    pd.set_option("display.width", 200)
    print("\npoint forecast")
    print(M.summarise(result.metrics).to_string(index=False))
    print("\nexceedance alerts")
    print(M.summarise_alerts(result.alerts).to_string(index=False))
    return 0


def cmd_forecast(args) -> int:
    outlook = FC.build_outlook(days=args.days)
    FC.save(outlook)
    cols = ["city_name", "obs_date", "cams_aqi", "aqi_category", "model_aqi", "p_severe", "grap_stage"]
    tomorrow = outlook[outlook.horizon_days == 1][cols].sort_values("cams_aqi", ascending=False)
    print("\ntomorrow's outlook")
    print(tomorrow.to_string(index=False))
    return 0


def cmd_report(args) -> int:
    outlook = None
    try:
        outlook = pd.read_csv(REPORT_DIR / "forecast_outlook.csv")
    except FileNotFoundError:
        pass
    quality = None
    try:
        quality = pd.read_csv(REPORT_DIR / "data_quality.csv")
    except FileNotFoundError:
        pass
    path = R.build(outlook=outlook, quality=quality)
    print(f"dashboard: {path}")
    return 0


def cmd_run(args) -> int:
    """Full pipeline, in dependency order."""
    steps = [
        ("ingest", lambda: cmd_ingest(argparse.Namespace(
            forecast_only=False, start=None, refresh=False, cities=None, days=5))),
        ("build", lambda: cmd_build(argparse.Namespace(skip_index=False))),
        ("test", lambda: cmd_test(argparse.Namespace(no_fail=False))),
        ("model", lambda: cmd_model(argparse.Namespace(folds=8))),
        ("forecast", lambda: cmd_forecast(argparse.Namespace(days=5))),
        ("report", lambda: cmd_report(argparse.Namespace())),
    ]
    if args.skip_ingest:
        steps = [s for s in steps if s[0] != "ingest"]
    for name, fn in steps:
        print(f"\n{'=' * 62}\n  {name}\n{'=' * 62}")
        rc = fn()
        if rc:
            print(f"\npipeline halted at '{name}' (exit {rc})")
            return rc
    print("\npipeline complete")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="vayu", description="Urban air quality intelligence pipeline")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    i = sub.add_parser("ingest", help="download history and forecast")
    i.add_argument("--start", help="history start date (YYYY-MM-DD)")
    i.add_argument("--refresh", action="store_true", help="re-fetch cached city-years")
    i.add_argument("--forecast-only", action="store_true")
    i.add_argument("--days", type=int, default=5)
    i.add_argument("--cities", nargs="*")
    i.set_defaults(fn=cmd_ingest)

    b = sub.add_parser("build", help="build the DuckDB warehouse")
    b.add_argument("--skip-index", action="store_true", help="reuse the existing AQI fact table")
    b.set_defaults(fn=cmd_build)

    t = sub.add_parser("test", help="run data quality checks")
    t.add_argument("--no-fail", action="store_true", help="always exit 0")
    t.set_defaults(fn=cmd_test)

    m = sub.add_parser("model", help="walk-forward backtest")
    m.add_argument("--folds", type=int, default=8)
    m.set_defaults(fn=cmd_model)

    f = sub.add_parser("forecast", help="score the live forecast")
    f.add_argument("--days", type=int, default=5)
    f.set_defaults(fn=cmd_forecast)

    r = sub.add_parser("report", help="build the HTML dashboard")
    r.set_defaults(fn=cmd_report)

    a = sub.add_parser("run", help="run the full pipeline")
    a.add_argument("--skip-ingest", action="store_true")
    a.set_defaults(fn=cmd_run)

    args = p.parse_args(argv)
    _log(args.verbose)
    ensure_dirs()
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
