import argparse
import datetime as dt
import sys
import warnings

from paper import market


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="paper")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("fetch", help="확정 종가와 분배금을 캐시에 추가한다")
    sim = sub.add_parser("simulate", help="라이브 가상투자(assumptions.yaml start_date부터)를 재생한다")
    sim.add_argument("--through", type=dt.date.fromisoformat)
    bt = sub.add_parser("backtest", help="같은 엔진으로 과거 시작일부터 재생한다")
    bt.add_argument("--from", dest="start", type=dt.date.fromisoformat, required=True)
    bt.add_argument("--through", type=dt.date.fromisoformat)
    args = ap.parse_args(argv)
    warnings.filterwarnings("ignore", module="yfinance")
    if args.cmd == "fetch":
        cache = market.Cache()
        summary = market.fetch(dt.datetime.now(dt.timezone.utc), cache=cache)
        for sym, s in summary.items():
            print(f"{sym:10} last={s['last']} added={s['added']} source={s['source']}")
        for c in cache.checks:
            print(f"check {c.date} {c.symbol} {c.kind}: {c.detail}")
    if args.cmd in ("simulate", "backtest"):
        from paper import snapshot
        from paper.returns import period

        start = args.start if args.cmd == "backtest" else snapshot.load_assumptions()["start_date"]
        out = snapshot.ROOT / "out" / ("live" if args.cmd == "simulate" else f"backtest-{start.isoformat()}")
        sim = snapshot.simulate(start, args.through)
        paths = snapshot.write(sim, out)
        print(f"start={sim['start']} end={sim['end']} cutoff={sim['cutoff']} scenario={sim['scenario']}")
        if not sim["runs"]["40s-conservative"].days:
            print("no processable day yet")
            return 0
        for rid, run in sim["runs"].items():
            last = run.days[-1]
            print(f"{rid:18} value={last.value:>15,.0f} twr={period(run.days, None, last.date).twr:+.4%}")
        print(f"wrote {len(paths)} snapshots and ledger.jsonl to {out.relative_to(snapshot.ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
