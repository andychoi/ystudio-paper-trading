"""백테스트 총정리 1편. 시작 월부터 마지막 완결 월까지 15개 계좌의 경로를 하나의 이야기로 만든다.

정기 월간(paper/monthly.py)과 같은 Facts·차트·가드를 쓴다. 형식은 templates/age-portfolio-recap-template.md에만 있다.
마지막 월 말이 기준일이다. 그 뒤의 기록은 읽지 않는다(스냅샷은 월말까지, 리서치는 각 달 검증분).
"""
from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from paper import charts, guards
from paper.facts import AGE_LABEL, Fact, Facts, ReportError, _iso, _j, _md, _table, render
from paper.model import AGES, Profile
from paper.monthly import _assumptions, load_research
from paper.report import BENCH_LABEL, POLICY_LABEL, REPORTS, TEMPLATES, _next_review
from paper.snapshot import ROOT, load_assumptions
from paper.story import PROFILES, _fx_mean, fkey, pid, who

PREFIX = "art.recap"
DEFAULT, MONTHLY = "daily_5_25_plus_quarterly", "monthly_flat_5"
EXTREMES = 2  # 가장 좋았던 달과 나빴던 달을 몇 개씩


def stem(first: str, last: str) -> str:
    return f"age-portfolio-recap-{first}-{last}"


def _avg(snap: dict, key: str, cur: str = "krw") -> float:
    xs = [p["returns"][key][cur] for p in snap["portfolios"].values()]
    return sum(xs) / len(xs)


def _cum(F, a, p, s, cur="krw"):
    w = who(a, p)
    return F.pct(f"{fkey(a, p)}.cum_{cur}", f"{w} 누적 수익률({'원화' if cur == 'krw' else '달러'})",
                 s["returns"]["cumulative"][cur], "시작일부터 일별 TWR 연결" if cur == "krw" else "시작일부터 달러 TWR")


def _hook(F, snaps) -> tuple[str, str, str]:
    last, first = snaps[-1], snaps[0]
    ports = last["portfolios"]
    cum = {k: v["returns"]["cumulative"]["krw"] for k, v in ports.items()}
    gap = [100 * (v["returns"]["cumulative"]["usd"] - v["returns"]["cumulative"]["krw"]) for v in ports.values()]
    sp = last["benchmarks"]["bench-sp500-krw"]["cumulative"]
    lo = F.pct("cum_krw.min", "15개 계좌 누적 수익률(원화) 최저", min(cum.values()), "시작일부터 일별 TWR 연결")
    hi = F.pct("cum_krw.max", "15개 계좌 누적 수익률(원화) 최고", max(cum.values()), "시작일부터 일별 TWR 연결")
    sp_d = F.pct("bench.sp500_krw.cum", "S&P 500 원화 환산 누적", sp, "같은 엔진, VOO 100%")
    above = sum(x > sp for x in cum.values())
    n = F.count("above_sp", "S&P 500 원화 환산보다 누적 수익률이 높은 계좌 수", above, "15개 계좌 비교", "개")
    g = F.pp("fx_gap.mean", "누적 수익률 달러 − 원화 평균(15개 계좌)", sum(gap) / len(gap), "계좌별 달러 TWR − 원화 TWR 평균")
    f0 = F.rate("fx.start", "시작 전월말 원/달러", first["markets"]["fx"]["prev_close"], "네이버 원/달러 종가")
    f1 = F.rate("fx.end", "기준일 원/달러", last["markets"]["fx"]["close"], "네이버 원/달러 종가")
    beat = "모두" if above == 15 else f"15개 중 {n}가"
    headline = f"15개 계좌는 원화로 {lo}~{hi}, S&P 500 원화 환산({sp_d})보다 나은 계좌 {n}"
    fx_word = "높았다" if sum(gap) > 0 else "낮았다"
    claim = (f"{len(snaps)}개월 동안 15개 계좌는 원화로 {lo}~{_j(hi, '을/를')} 벌어 S&P 500 하나만 산 경우({sp_d})보다 {beat} 나았다. "
             f"원/달러가 {f0}에서 {_j(f1, '으로/로')} 움직인 탓에, 같은 계좌를 달러로 재면 수익률이 평균 {g} {fx_word}.")
    ex = ports[pid("40s", Profile.MODERATE)]
    w = who("40s", Profile.MODERATE)
    claim += (f" 예를 들어 {_j(w, '은/는')} 모두 {_j(F.won('example.contributed', f'{w} 누적 불입', ex['contributed_krw'], '시작금액 + 월 불입 합'), '을/를')} 넣어 "
              f"{F.won('example.value', f'{w} 평가액', ex['value_krw'], '기준일 종가 평가액')}이 됐다.")
    return headline, claim, f"{int(first['month'][:4])}년 {int(first['month'][5:])}월에 시작했다면 지금 얼마일까요?"


def _scoreboard(F, last) -> str:
    rows = [[AGE_LABEL[a], *(_cum(F, a, p, last["portfolios"][pid(a, p)]) for p in PROFILES)] for a in AGES]
    return "\n".join(["**그림.** `heatmap-wide`", "", "시작일부터 기준일까지 원화 누적 수익률(비용·세금 차감 후):", "",
                      _table(["연령", *(p.label + "안" for p in PROFILES)], rows)])


def _extremes(F, snaps) -> tuple[str, str, list[dict]]:
    avg = {s["month"]: _avg(s, "month") for s in snaps}
    order = sorted(avg, key=avg.get)
    picks = order[-EXTREMES:][::-1] + order[:EXTREMES]
    lines, cited = ["**그림.** `event-timeline-wide`", "", "15개 계좌 평균 월간 수익률이 가장 높았던 달과 낮았던 달, 그달 검증된 사건:", ""], []
    for mo in picks:
        d = F.pct(f"month_avg.{mo}", f"{mo} 15개 계좌 평균 월간 수익률(원화)", avg[mo], "계좌별 월간 TWR 평균")
        snap = next(s for s in snaps if s["month"] == mo)
        fx_d = F.pp(f"month_fx.{mo}", f"{mo} 15개 계좌 평균 환율 몫", _fx_mean(snap), "계좌별 attr_fx + attr_cross 평균")
        chg = F.pct(f"fx_change.{mo}", f"{mo} 원/달러 월간 변화율", snap["markets"]["fx"]["change"], "월말 ÷ 전월말 − 1")
        fx_line = f"환율 몫 평균 {fx_d}(원/달러 {chg})."
        events = (load_research(mo) or {}).get("events", [])
        why = " ".join(f"{e['summary']} ⚠️ 보도 (출처: {mo}.{e['id']})" for e in events[:2]) or "검증된 사건 기록이 없다."
        lines.append(f"- **{int(mo[:4])}년 {int(mo[5:])}월 {d}.** {fx_line} {why}")
        cited += [{**e, "id": f"{mo}.{e['id']}"} for e in events[:2]]
    best, worst = order[-1], order[0]
    title = (f"가장 좋았던 달은 {int(best[:4])}년 {int(best[5:])}월({F.get(f'month_avg.{best}')}), "
             f"가장 나빴던 달은 {int(worst[:4])}년 {int(worst[5:])}월({F.get(f'month_avg.{worst}')})")
    return title, "\n".join(lines), cited


def _fx(F, last) -> str:
    rows = []
    for a in AGES:
        s = last["portfolios"][pid(a, Profile.MODERATE)]
        r = s["returns"]["cumulative"]
        rows.append([who(a, Profile.MODERATE), _cum(F, a, Profile.MODERATE, s), _cum(F, a, Profile.MODERATE, s, "usd"),
                     F.pp(f"{fkey(a, Profile.MODERATE)}.fx_gap", f"{who(a, Profile.MODERATE)} 누적 원화 − 달러", 100 * (r["krw"] - r["usd"]),
                          "원화 TWR − 달러 TWR")])
    return "\n".join(["**그림.** `waterfall-wide`", "", "연령별 중립안의 누적 수익률을 원화와 달러로 나란히 놓았다. 차이가 원/달러 변화가 한 일이다:", "",
                      _table(["계좌", "원화", "달러", "원화 − 달러"], rows)])


def _drawdown(F, last) -> tuple[str, str]:
    rows, worst = [], (None, 0.0)
    for a in AGES:
        cells = [AGE_LABEL[a]]
        for p in (Profile.CONSERVATIVE, Profile.AGGRESSIVE):
            x = last["portfolios"][pid(a, p)]["risk"]["max_drawdown"]
            cells.append(F.pct(f"{fkey(a, p)}.mdd", f"{who(a, p)} 최대낙폭", x, "수익률 지수 고점 대비 최대 하락"))
            if x < worst[1]:
                worst = ((a, p), x)
        rows.append(cells)
    (a, p), _ = worst
    title = f"가장 깊었던 낙폭은 {who(a, p)}의 {F.get(f'{fkey(a, p)}.mdd')}"
    return title, "\n".join(["**그림.** `paired-columns-wide`", "", "연령별 보수안과 공격안의 최대낙폭(수익률 지수 기준, 불입 효과 제외):", "",
                             _table(["연령", "보수안", "공격안"], rows), "",
                             "- 최대낙폭은 기간 중 수익률 지수가 고점에서 가장 깊게 내려간 순간의 크기다."])


def _rules(F, snaps) -> tuple[str, str]:
    review = next((s for s in reversed(snaps) if s.get("policy_comparison")), None)
    if review is None:
        return "규칙 비교 기록이 없다", "- 분기 점검월이 없는 구간이라 규칙 비교를 싣지 않는다."
    rows, gaps = [], []
    for a in AGES:
        row = review["policy_comparison"][pid(a, Profile.MODERATE)]
        d, m = row[DEFAULT]["net_twr"], row[MONTHLY]["net_twr"]
        gaps.append(100 * (d - m))
        rows.append([who(a, Profile.MODERATE),
                     F.pct(f"{fkey(a, Profile.MODERATE)}.policy.default", f"{who(a, Profile.MODERATE)} {POLICY_LABEL[DEFAULT]} 순수익률", d, "같은 구간·같은 엔진"),
                     F.pct(f"{fkey(a, Profile.MODERATE)}.policy.monthly", f"{who(a, Profile.MODERATE)} {POLICY_LABEL[MONTHLY]} 순수익률", m, "같은 구간·같은 엔진")])
    lead = "월 1회 일괄 규칙" if sum(gaps) < 0 else "매일 5/25 규칙"
    g = F.pp("policy.gap.mean", "기본 − 월간 일괄 순수익률 평균(연령별 중립안)", sum(gaps) / len(gaps), "같은 구간·같은 엔진")
    return (f"규칙 비교는 {_j(lead, '이/가')} 앞섰다, 중립안 평균 차이 {g}",
            "\n".join(["**그림.** `two-sides-wide`", "", f"{review['month']} 말까지 같은 구간을 두 규칙으로 다시 돌린 연령별 중립안 순수익률:", "",
                       _table(["계좌", POLICY_LABEL[DEFAULT], POLICY_LABEL[MONTHLY]], rows), "",
                       "- 이 구간의 시장 경로에서 나온 차이다. 일반적인 우위로 읽지 않고, 시리즈 규칙은 바꾸지 않는다."]))


def _bench(F, last) -> str:
    rows = [[who(a, Profile.MODERATE), F.get(f"{fkey(a, Profile.MODERATE)}.cum_krw")] for a in AGES]
    b = last["benchmarks"]
    rows += [[BENCH_LABEL["bench-sp500-krw"], F.get("bench.sp500_krw.cum")],
             [BENCH_LABEL["bench-kr-baseline"], F.pct("bench.kr_baseline.cum", "원화 기준선 누적", b["bench-kr-baseline"]["cumulative"], "같은 엔진, 개인투자용 국채 100%")]]
    return "\n".join(["**그림.** `level-columns-wide`", "", "연령별 중립안과 두 기준선의 원화 누적 수익률(같은 엔진, 같은 날 시작):", "",
                      _table(["구분", "누적(원화)"], rows)])


def _activity(F, snaps) -> tuple[str, str]:
    rows, total = [], 0
    for a in AGES:
        n = sum(len(s["portfolios"][pid(a, p)]["month_events"]["rebalances"]) for s in snaps for p in PROFILES)
        fees = sum(snaps[-1]["portfolios"][pid(a, p)]["fees_cumulative_krw"] for p in PROFILES)
        total += n
        rows.append([AGE_LABEL[a], F.count(f"age{a[:2]}.rebalances", f"{AGE_LABEL[a]} 3안 리밸런싱 실행 합", n, "기간 중 실행 이벤트 수", "회"),
                     F.won(f"age{a[:2]}.fees", f"{AGE_LABEL[a]} 3안 누적 비용 합", fees, "수수료 + 환전 스프레드")])
    t = F.count("rebalances.total", "15개 계좌 리밸런싱 실행 합", total, "기간 중 실행 이벤트 수", "회")
    return (f"15개 계좌가 리밸런싱을 모두 {t} 실행했다",
            "\n".join(["**그림.** `unit-meter`", "", _table(["연령", "리밸런싱(3안 합)", "누적 비용(3안 합)"], rows), "",
                       "- 리밸런싱은 5/25 밴드 이탈과 분기 점검으로만 실행했다. 상승이나 하락을 예상해서 실행하지 않았다."]))


def _appendix(F, snaps) -> tuple[str, str]:
    path = []
    for s in snaps:
        mo = s["month"]
        path.append([mo, F.get(f"month_avg.{mo}") if f"{F.prefix}.month_avg.{mo}" in F.rows else
                     F.pct(f"month_avg.{mo}", f"{mo} 15개 계좌 평균 월간 수익률(원화)", _avg(s, "month"), "계좌별 월간 TWR 평균"),
                     F.pct(f"month_avg_usd.{mo}", f"{mo} 15개 계좌 평균 월간 수익률(달러)", _avg(s, "month", "usd"), "계좌별 월간 달러 TWR 평균"),
                     F.pct(f"bench.sp500_krw.month.{mo}", f"S&P 500 원화 환산 {mo} 월간", s["benchmarks"]["bench-sp500-krw"]["month"], "같은 엔진, VOO 100%"),
                     F.pct(f"fx.month.{mo}", f"{mo} 원/달러 월간 변화", s["markets"]["fx"]["change"], "월말 ÷ 전월말 − 1")])
    last = snaps[-1]
    acc = []
    for a in AGES:
        for p in PROFILES:
            s = last["portfolios"][pid(a, p)]
            k, w = fkey(a, p), who(a, p)
            acc.append([w, F.won(f"{k}.value", f"{w} 평가액", s["value_krw"], "기준일 종가 평가액"),
                        F.won(f"{k}.contributed", f"{w} 누적 불입", s["contributed_krw"], "시작금액 + 월 불입 합"),
                        F.won(f"{k}.gain", f"{w} 원금 대비 손익", s["gain_krw"], "평가액 − 누적 불입", signed=True),
                        F.get(f"{k}.cum_krw"), _cum(F, a, p, s, "usd")])
    return (_table(["월", "15개 계좌 평균(원화)", "15개 계좌 평균(달러)", "S&P 500 원화 환산", "원/달러"], path),
            _table(["계좌", "평가액", "누적 불입", "원금 대비 손익", "누적(원화)", "누적(달러)"], acc))


def _sources(cited) -> str:
    if not cited:
        return "이 리포트에 인용한 기사 출처는 없다. 숫자는 모두 가격 캐시와 엔진 계산이다."
    return _table(["id", "발행처", "제목", "URL", "게시일", "발췌"],
                  [[x["id"], x["publisher"], x["title"], x["url"], str(x["published"]), x["excerpt"].replace("|", "/")] for x in cited])


def build(snaps: list[dict], assumptions: dict | None = None) -> tuple[str, list[Fact]]:
    """snaps는 시작 월부터 마지막 월까지(월 순서). 완결된 월까지만 쓴다."""
    assumptions = assumptions or load_assumptions()
    snaps = [s for s in snaps if s["complete"]]
    if not snaps:
        raise ReportError("완결된 월이 없다")
    last = snaps[-1]
    as_of = last["portfolios"][pid("40s", Profile.MODERATE)]["as_of"]
    F = Facts(PREFIX, as_of)
    start, end = _iso(last["start"]), _iso(as_of)
    v = {"FIRST": f"{start.year}년 {start.month}월", "LAST": f"{end.year}년 {end.month}월", "MONTHS": str(len(snaps)),
         "AS_OF": F.date("as_of", "기준일(마지막 월말 확정 종가)", as_of, "마지막 완결 월의 마지막 거래일"),
         "PERIOD": f"{start.year}년 {_md(start)} ~ {end.year}년 {_md(end)}"}
    headline, claim, question = _hook(F, snaps)
    v["MESSAGE"], v["S1_TITLE"], v["S1_BODY"] = claim, question, f"**{headline}.**\n\n{claim}"
    v["S2_TITLE"] = "15개 계좌 평균, 원화와 달러의 경로"
    chart = {k: f"![{charts.monthly_alt('paths', snaps[0]['month'], last['month'])}]({stem(snaps[0]['month'], last['month'])}-paths.svg)"
             for k in ("paths",)}
    v["S2_BODY"] = (chart["paths"] + "\n\n- 실선은 원화, 점선은 달러 기준 15개 계좌 평균 누적 수익률이다. 두 선의 간격이 원/달러 변화가 한 일이다.")
    v["S3_TITLE"] = "15개 계좌 누적 성적표"
    v["S3_BODY"] = _scoreboard(F, last)
    v["S4_TITLE"], v["S4_BODY"], cited = _extremes(F, snaps)
    v["S5_TITLE"] = "환율이 누적으로 한 일"
    v["S5_BODY"] = _fx(F, last)
    v["S6_TITLE"], v["S6_BODY"] = _drawdown(F, last)
    v["S7_TITLE"], v["S7_BODY"] = _rules(F, snaps)
    v["S8_TITLE"] = "기준선과 비교하면"
    v["S8_BODY"] = _bench(F, last)
    v["S9_TITLE"], v["S9_BODY"] = _activity(F, snaps)
    y, m = int(last["month"][:4]), int(last["month"][5:])
    nxt = _next_review(y, m, assumptions)
    live_from = assumptions.get("live_from")
    v["S10_TITLE"] = "여기부터는 라이브다"
    v["S10_BODY"] = "\n".join(["**그림.** `watch-board-wide`", "",
                               *([f"- **{live_from.year}년 {_md(live_from)}.** 라이브 가상투자 시작. 이후 매달 2일 전월 리포트를 낸다."] if live_from else []),
                               f"- **{F.date('next_review', '다음 분기 점검 평가일(월말)', nxt.isoformat(), '분기 점검월 2·5·8·11월 말')}.** 다음 분기 점검과 연령별 분기 리포트.",
                               "- **매일.** 15개 계좌 모든 행의 5/25 밴드 이탈."])
    v["SCENE_MAP"] = "\n".join(f"{i}. {v[f'S{i}_TITLE']}" for i in range(1, 11)) + "\n11. 면책"
    v["EXEC_SUMMARY"] = "\n".join(f"- **{v[k]}.**" for k in ("S4_TITLE", "S6_TITLE", "S7_TITLE", "S9_TITLE"))
    v["EXEC_SUMMARY"] = f"- **{headline}.** {claim}\n" + v["EXEC_SUMMARY"]
    v["APPX_PATH"], v["APPX_ACCOUNTS"] = _appendix(F, snaps)
    v["ASSUMPTIONS"] = _assumptions(F, last, assumptions)
    v["SOURCES_TABLE"] = _sources(cited)
    v["FACTS_TABLE"] = F.table()
    text = render((TEMPLATES / "age-portfolio-recap-template.md").read_text(encoding="utf-8"), v)
    guards.check(text, None)
    return text, list(F.rows.values())


def write(source: str = "live", out_dir: Path = REPORTS / "backtest", through: str | None = None) -> list[Path]:
    """시작 월부터 through(기본: 라이브 직전 월)까지의 총정리."""
    snap_dir = ROOT / "out" / source / "snapshots"
    assumptions = load_assumptions()
    if through is None:
        lf = assumptions["live_from"]
        through = f"{lf.year - (lf.month == 1):04d}-{(lf.month - 2) % 12 + 1:02d}"
    first = json.loads(sorted(snap_dir.glob("*.json"))[0].read_text(encoding="utf-8"))
    try:
        snaps = charts.load(snap_dir, first["start"][:7], through)
    except charts.ChartError as e:
        raise ReportError(str(e)) from e
    text, facts = build(snaps, assumptions)
    svg = charts.paths_svg(snaps)
    guards.check(svg, None)
    out_dir.mkdir(parents=True, exist_ok=True)
    name = stem(snaps[0]["month"], snaps[-1]["month"])
    path = out_dir / f"{name}.md"
    path.write_text(text, encoding="utf-8")
    path.with_suffix(".facts.json").write_text(json.dumps([asdict(f) for f in facts], ensure_ascii=False, indent=1), encoding="utf-8")
    svg_path = out_dir / f"{name}-paths.svg"
    svg_path.write_text(svg, encoding="utf-8")
    charts.png(svg_path, svg_path.with_suffix(".png"))
    return [path]


def outputs(path: Path) -> list[Path]:
    return [path, path.with_suffix(".facts.json"), path.with_name(f"{path.stem}-paths.svg"), path.with_name(f"{path.stem}-paths.png")]
