import argparse
import datetime as dt
import sys
import warnings
from pathlib import Path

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
    cmp_ = sub.add_parser("compare", help="세 리밸런싱 정책을 같은 구간으로 비교한다")
    cmp_.add_argument("--from", dest="start", type=dt.date.fromisoformat)
    cmp_.add_argument("--through", type=dt.date.fromisoformat)
    rep = sub.add_parser("report", help="통합 월간(분기 점검월이면 연령별 분기 5개 추가) 또는 백테스트 총정리")
    what = rep.add_mutually_exclusive_group(required=True)
    what.add_argument("--month", help="월간 리포트 YYYY-MM (out/live 스냅샷)")
    what.add_argument("--recap", action="store_true", help="백테스트 총정리 1편(시작 월부터 라이브 직전 월까지)")
    rep.add_argument("--source", default="live", help="--month가 읽을 out/ 아래 스냅샷 폴더(live 또는 backtest-YYYY-MM-DD)")
    res = sub.add_parser("research", help="그달 시장 사건과 다음 달 일정을 모으고 출처를 검증한다")
    res.add_argument("--month", required=True, help="YYYY-MM")
    res.add_argument("--verify", action="store_true", help="수집 없이 inputs/monthly/YYYY-MM.yaml만 다시 검증한다")
    res.add_argument("--source", default="live", help="스냅샷 폴더(live 또는 backtest-YYYY-MM-DD)")
    sub.add_parser("run", help="월 배치: fetch, 재생, 전월 리포트, briefing 게시")
    fxc = sub.add_parser("fxchart", help="미국 상장 종목의 누적 총수익률을 달러와 원화로 비교하는 차트(SVG, PNG)")
    fxc.add_argument("symbol", help="Yahoo 티커, 예 BRHY")
    fxc.add_argument("--from", dest="start", type=dt.date.fromisoformat, help="시작일(기본: 끝 날짜 2년 전)")
    fxc.add_argument("--to", dest="end", type=dt.date.fromisoformat, default=None, help="끝 날짜(기본: 오늘)")
    fxc.add_argument("--name", help="제목에 쓸 이름(기본: 티커)")
    fxc.add_argument("--out", type=Path, default=None, help="출력 폴더(기본: out/fxcharts)")
    fxc.add_argument("--no-png", action="store_true", help="SVG만 쓴다")
    fxc.add_argument("--large", action="store_true", help="글씨를 1.5배로 키운 슬라이드용(파일명 끝에 -large). 작은 화면에서 읽히게 부제를 줄인다")
    fxc.add_argument("--after-tax", action="store_true",
                     help="분배금에서 미국 원천징수(assumptions.yaml tax.us_dividend_withholding_rate)를 떼고 재투자한다")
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
        sim = snapshot.simulate(start, args.through, live=args.cmd == "simulate")
        paths = snapshot.write(sim, out)
        print(f"start={sim['start']} end={sim['end']} cutoff={sim['cutoff']} scenario={sim['scenario']}")
        if not sim["runs"]["40s-conservative"].days:
            print("no processable day yet")
            return 0
        for rid, run in sim["runs"].items():
            last = run.days[-1]
            print(f"{rid:18} value={last.value:>15,.0f} twr={period(run.days, None, last.date).twr:+.4%}")
        print(f"wrote {len(paths)} snapshots and ledger.jsonl to {out.relative_to(snapshot.ROOT)}")
    if args.cmd == "compare":
        import json

        from paper import compare, snapshot

        start = args.start or snapshot.load_assumptions()["start_date"]
        result = compare.compare(start, args.through)
        out = snapshot.ROOT / "out" / f"compare-{start.isoformat()}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
        print(f"start={result['start']} end={result['end']}  net TWR / 매도 회전율 / 최대 이탈 %p / 리밸런싱 횟수(연)")
        for pid, row in result["portfolios"].items():
            cells = []
            for pol, m in row.items():
                cells.append("-" if m is None else
                             f"{m['net_twr']:+7.2%} {m['turnover']:5.1%} {m['max_abs_drift_pp']:5.2f} "
                             f"{m['rebalances']:2d}({m['rebalances_per_year']:.1f})")
            print(f"{pid:18} " + " | ".join(cells))
        print("columns:", " | ".join(next(iter(result["portfolios"].values())).keys()))
        print(f"wrote {out.relative_to(snapshot.ROOT)}")
    if args.cmd == "run":
        from paper import batch

        return batch.main()
    if args.cmd == "research":
        import json

        from paper import research, snapshot

        if not args.verify:
            snap = snapshot.ROOT / "out" / args.source / "snapshots" / f"{args.month}.json"
            print(research.collect(args.month, json.loads(snap.read_text(encoding="utf-8"))).relative_to(snapshot.ROOT))
        counts = research.verify(args.month)
        print(f"verified={counts['verified']} rejected={counts['rejected']}")
        for key, _, _ in research.SECTIONS:
            for item in research.load(args.month).get(key) or []:
                print(f"{item.get('id')} {item.get('date')} {'ok ' if item.get('verified') else 'REJ'} {item.get('url')} {item.get('reason')}")
    if args.cmd == "fxchart":
        from paper import fxchart

        end = args.end or dt.date.today()
        start = args.start or end.replace(year=end.year - 2)
        rate = 0.0
        if args.after_tax:
            from paper import snapshot

            rate = snapshot.load_assumptions()["tax"]["us_dividend_withholding_rate"]
        s, paths = fxchart.write(args.symbol, start, end, args.out or fxchart.OUT, args.name,
                                 png=not args.no_png, withholding=rate, large=args.large)
        print(f"{s.symbol} {s.dates[0]} ~ {s.dates[-1]}, 거래일 {len(s.dates)}일, 분배금 {s.basis}")
        print(f"달러 {fxchart.signed(100 * s.usd[-1], 2)}%, 원화 {fxchart.signed(100 * s.krw[-1], 2)}%, "
              f"환율 몫 {fxchart.signed(s.fx_effect_pp, 2)}%p, 원/달러 {fxchart.won(s.fx[0])} → {fxchart.won(s.fx[-1])}")
        for path in paths:
            print(path)
        return 0
    if args.cmd == "report":
        from paper import monthly, recap, report

        paths = monthly.write_all(args.month, args.source) if args.month else recap.write(args.source)
        for path in paths:
            print(path.relative_to(report.ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
