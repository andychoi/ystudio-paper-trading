import argparse
import datetime as dt
import sys
import warnings

from paper import market


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="paper")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("fetch", help="확정 종가와 분배금을 캐시에 추가한다")
    args = ap.parse_args(argv)
    warnings.filterwarnings("ignore", module="yfinance")
    if args.cmd == "fetch":
        cache = market.Cache()
        summary = market.fetch(dt.datetime.now(dt.timezone.utc), cache=cache)
        for sym, s in summary.items():
            print(f"{sym:10} last={s['last']} added={s['added']} source={s['source']}")
        for c in cache.checks:
            print(f"check {c.date} {c.symbol} {c.kind}: {c.detail}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
