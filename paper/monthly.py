"""15개 계좌 통합 월간 리포트. 시작 월부터 이번 달까지의 스냅샷으로 만든다.

앞부분은 ystudio /draft가 장면으로 옮기는 스토리 본문(paper/story.py가 고른 주장과 근거), 뒷부분은 데이터 부록이다.
형식은 templates/age-portfolio-monthly-template.md에만 있다. 본문의 숫자는 모두 Facts를 거친다.
"""
from __future__ import annotations

import datetime as dt
import json
from dataclasses import asdict
from pathlib import Path

import yaml

from paper import charts, guards, market, story
from paper.facts import AGE_LABEL, Facts, ReportError, _iso, _j, _md, _table, render
from paper.model import AGES, Profile, load_holdings
from paper.report import (BENCH_LABEL, CHECK_LABEL, CLASS_LABEL, INDEX_LABEL, REASON_LABEL, REPORTS, TEMPLATES,
                          _data_checks, _next_review, _start_note)
from paper.snapshot import ROOT, load_assumptions
from paper.story import PROFILES, fkey, pid, who

RESEARCH = ROOT / "inputs" / "monthly"
PREFIX = "art.pm"


def stem(month: str) -> str:
    return f"age-portfolio-monthly-{month}"


def load_research(month: str, root: Path = RESEARCH) -> dict | None:
    """리서치 단계의 결과. 검증 게이트를 통과한 항목(verified: true)만 쓴다."""
    path = root / f"{month}.yaml"
    if not path.exists():
        return None
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    for key in ("events", "calendar", "views"):
        data[key] = [x for x in data.get(key) or [] if x.get("verified")]
    return data


def _ports(snap):
    return [(a, p, snap["portfolios"][pid(a, p)]) for a in AGES for p in PROFILES]


def _ret(F, a, p, s, which="month"):
    k, w = fkey(a, p), who(a, p)
    r = s["returns"]
    if which == "month":
        return F.pct(f"{k}.return_month_krw", f"{w} 이번 달 수익률(원화)", r["month"]["krw"], "일별 TWR 연결")
    if which == "month_usd":
        return F.pct(f"{k}.return_month_usd", f"{w} 이번 달 수익률(달러)", r["month"]["usd"], "평가액 ÷ 환율의 일별 TWR")
    if which == "ytd":
        return F.pct(f"{k}.return_ytd_krw", f"{w} 연초 대비 수익률(원화)", r["ytd"]["krw"], "일별 TWR 연결")
    if which == "cum":
        return F.pct(f"{k}.return_cum_krw", f"{w} 누적 수익률(원화)", r["cumulative"]["krw"], "시작일부터 일별 TWR 연결")
    return F.pct(f"{k}.return_cum_usd", f"{w} 누적 수익률(달러)", r["cumulative"]["usd"], "시작일부터 달러 TWR")


def _section(b: story.Beat) -> str:
    return "\n".join([f"**주장.** {b.claim}", "", f"**그림.** `{b.picture}`", "", b.body])


def _heatmap(F, snap) -> str:
    rows = [[AGE_LABEL[a], *(_ret(F, a, p, snap["portfolios"][pid(a, p)]) for p in PROFILES)] for a in AGES]
    return _table(["연령", *(p.label + "안" for p in PROFILES)], rows)


def _market_line(F, snap) -> str:
    idx = snap["markets"].get("indices", {})
    parts = [f"{INDEX_LABEL[s]} {F.pct(f'mkt.{s.lstrip(chr(94)).lower()}.change', f'{INDEX_LABEL[s]} 월간 변화', idx[s]['change'], f'Yahoo {s} 월말 ÷ 전월말 − 1')}"
             for s in ("^GSPC", "^IXIC", "^KS11") if s in idx]
    parts.append(f"원/달러 {F.pct('fx_change', '원/달러 월간 변화율', snap['markets']['fx']['change'], '월말 ÷ 전월말 − 1')}")
    return ", ".join(parts)


EVENT_LABEL = {**INDEX_LABEL, market.FX: "원/달러"}


def event_prices() -> dict:
    """사건 옆 하루 변화용 가격. 원/달러는 평가용 정산 환율이 아니라 네이버 원 시리즈다.
    정산 환율은 한국 휴일의 미국 거래일에 연휴 뒤 값을 채워 넣어 하루 변화가 0이나 이틀 치로 보인다."""
    return {**market.load_prices(), market.FX: market.Cache().read("prices", market.FX)}


def event_moves(e: dict, prices: dict, base: dt.date) -> list[tuple[str, float | None, tuple[str, float] | None]]:
    """사건이 난 시장 지수의 그날 변화와 다음 거래일 변화. 장 마감 뒤 사건은 다음 거래일에 반영된다.
    다음 거래일이 기준일(월말 평가일) 뒤면 싣지 않는다. 기준일 뒤의 가격은 그달 리포트가 알 수 없다."""
    from paper.research import MARKET_SYMBOLS

    day = _iso(str(e["date"]))
    out = []
    for sym in MARKET_SYMBOLS.get(e.get("market"), ()):
        s = prices.get(sym) or {}
        days = sorted(s)

        def change(d):
            prev = [x for x in days if x < d]
            return s[d] / s[prev[-1]] - 1 if prev else None
        same = change(day) if day in s else None
        after = [x for x in days if day < x <= base]
        nxt = (after[0].isoformat(), change(after[0])) if after and change(after[0]) is not None else None
        out.append((sym, same, nxt))
    return out


def _why(F, snap, research, prices=None, as_of=None) -> tuple[str, str]:
    idx = snap["markets"].get("indices", {})
    rows = []
    for s in ("^GSPC", "^IXIC", "^KS11", "^TNX"):
        if s not in idx:
            continue
        x = idx[s]
        key = s.lstrip("^").lower()
        if s == "^TNX":
            rows.append([INDEX_LABEL[s], F.pct(f"mkt.{key}.close", f"{INDEX_LABEL[s]} 월말", x["close"] / 100, f"Yahoo {s}", signed=False),
                         F.pp(f"mkt.{key}.change", f"{INDEX_LABEL[s]} 월간 변화", x["change_pp"], f"Yahoo {s} 월말 − 전월말")])
        else:
            rows.append([INDEX_LABEL[s], f"{x['close']:,.2f}",
                         F.pct(f"mkt.{key}.change", f"{INDEX_LABEL[s]} 월간 변화", x["change"], f"Yahoo {s} 월말 ÷ 전월말 − 1")])
    fx = snap["markets"]["fx"]
    rows.append(["원/달러", F.rate("fx_close", "월말 원/달러", fx["close"], "네이버 원/달러 월말 종가"),
                 F.pct("fx_change", "원/달러 월간 변화율", fx["change"], "월말 ÷ 전월말 − 1")])
    events = (research or {}).get("events", [])
    if events:
        lines = ["**그림.** `event-timeline-wide`", "", "그달 시장을 움직인 사건(보도 기준, 출처 id):", ""]
        for e in events:
            parts = []
            for sym, same, nxt in event_moves(e, prices or {}, _iso(as_of)):
                name, key = EVENT_LABEL[sym], f"event.{e['id']}.{sym.lstrip('^').lower()}"
                src = "네이버 원/달러" if sym == market.FX else f"Yahoo {sym}"
                cell = []
                if same is not None:
                    cell.append("그날 " + F.pct(f"{key}.day", f"{e['date']} {name} 하루 변화", same, f"{src} 그날 종가 ÷ 전 거래일 종가 − 1"))
                if nxt is not None:
                    cell.append("다음 거래일 " + F.pct(f"{key}.next", f"{e['date']} 다음 거래일 {name} 변화", nxt[1],
                                                   f"{src} {nxt[0]} 종가 ÷ 전 거래일 종가 − 1"))
                if cell:
                    parts.append(f"{name} {'·'.join(cell)}")
            day = f" {', '.join(parts)}." if parts else ""
            lines.append(f"- **{_md(_iso(str(e['date'])))}.** {e['summary']} ⚠️ 보도 (출처: {e['id']}){day}")
        title = "이번 달 시장을 움직인 것"
    else:
        lines = ["- 이번 달 사건 정리는 없다. 리서치 단계 결과가 없거나 검증을 통과한 항목이 없다."]
        title = "이번 달 시장 숫자"
    return title, "\n".join(lines + ["", _table(["지표", "월말", "월간 변화"], rows)])


def _rules(F, snap) -> tuple[str, str]:
    rows, sold, fees, breaches, pend = [], 0.0, 0.0, 0, {}
    for a, p, s in _ports(snap):
        ev = s["month_events"]
        sold += sum(x["krw"] for x in ev["sells"])
        fees += ev["fees_krw"]
        breaches += len(ev["band_breaches"])
        for r in ev["rebalances"]:
            amt = sum(x["krw"] for x in ev["sells"] if x["date"] == r["date"])
            rows.append([who(a, p), f"{_md(_iso(r['decided']))} → {_md(_iso(r['date']))}", REASON_LABEL[r["reason"]],
                         F.won(f"{fkey(a, p)}.sold.{r['date']}", f"{who(a, p)} {r['date']} 리밸런싱 매도", amt, "실행일 종가 매도 금액")])
        for pr in s["pending_rebalances"]:
            pend.setdefault((pr["executes_on"], pr["reason"]), []).append(who(a, p))
    n = F.count("rules.executed", "이번 달 실행된 리밸런싱(15개 계좌 합)", len(rows), "실행 이벤트 수", "회")
    b = F.count("rules.breaches", "이번 달 밴드 이탈 판정(15개 계좌 합)", breaches, "일별 종가 판정 행 수", "건")
    f = F.won("rules.fees", "이번 달 비용(15개 계좌 합)", fees, "수수료 + 환전 스프레드")
    lines = []
    if rows:
        title = f"리밸런싱 {n}, 매도 {F.won('rules.sold', '이번 달 리밸런싱 매도(15개 계좌 합)', sold, '실행일 종가 매도 금액')}"
        lines += [_table(["계좌", "판정 → 실행", "사유", "매도"], rows[:7]), ""]
        if len(rows) > 7:
            lines.append(f"- 나머지 {len(rows) - 7}회는 부록 A의 계좌별 표에 있다.")
    else:
        title = "매도 없이 불입금으로만 비중을 맞췄다"
    lines.append(f"- 밴드 이탈 판정은 {b}, 15개 계좌의 이번 달 비용은 합해서 {_j(f, '이다/다')}.")
    for (d, r), ws in sorted(pend.items()):
        who_ = "15개 계좌 모두" if len(ws) == 15 else (", ".join(ws) if len(ws) <= 3 else f"{len(ws)}개 계좌")
        lines.append(f"- {REASON_LABEL[r]} 판정으로 {who_} {_md(_iso(d))} 종가에 목표 비중으로 되돌릴 예정이다.")
    return title, "\n".join(lines)


AGE_METRICS = [
    # (이름, 값, 큰 쪽 문장, 작은 쪽 문장). 각 연령은 5개 연령 중 1위나 5위인 지표 하나로 소개한다.
    ("month", lambda P: P[Profile.MODERATE]["returns"]["month"]["krw"], "이번 달 중립안 수익률이 5개 연령 중 가장 높았다", "이번 달 중립안 수익률이 5개 연령 중 가장 낮았다"),
    ("cum", lambda P: P[Profile.MODERATE]["returns"]["cumulative"]["krw"], "시작일부터 중립안 누적 수익률이 가장 높다", "시작일부터 중립안 누적 수익률이 가장 낮다"),
    ("dd", lambda P: P[Profile.AGGRESSIVE]["drawdown"]["current"], "공격안의 고점 대비 낙폭이 가장 얕다", "공격안의 고점 대비 낙폭이 가장 깊다"),
    ("spread", lambda P: P[Profile.AGGRESSIVE]["returns"]["month"]["krw"] - P[Profile.CONSERVATIVE]["returns"]["month"]["krw"],
     "이번 달 공격안이 보수안을 가장 크게 앞섰다", "이번 달 보수안이 공격안을 가장 크게 앞섰다"),
    ("fx", lambda P: P[Profile.MODERATE]["attribution_month"]["fx"] + P[Profile.MODERATE]["attribution_month"]["cross"],
     "중립안 수익률에서 환율 몫이 가장 컸다", "중립안 수익률에서 환율 몫이 가장 작았다"),
]


def _age_fact(F, name, a, P):
    m = P[Profile.MODERATE]
    if name == "month":
        return _ret(F, a, Profile.MODERATE, m)
    if name == "cum":
        return _ret(F, a, Profile.MODERATE, m, "cum")
    if name == "dd":
        return F.pct(f"{fkey(a, Profile.AGGRESSIVE)}.dd_now", f"{who(a, Profile.AGGRESSIVE)} 고점 대비 현재 낙폭",
                     P[Profile.AGGRESSIVE]["drawdown"]["current"], "수익률 지수 고점 대비 월말")
    if name == "spread":
        c = P[Profile.CONSERVATIVE]["returns"]["month"]["krw"]
        g = P[Profile.AGGRESSIVE]["returns"]["month"]["krw"]
        return F.pp(f"age{a[:2]}.spread", f"{AGE_LABEL[a]} 공격안 − 보수안", 100 * (g - c), "이번 달 원화 수익률 차이")
    at = m["attribution_month"]
    return F.pp(f"{fkey(a, Profile.MODERATE)}.fx_effect", f"{who(a, Profile.MODERATE)} 환율 몫 + 교차항", 100 * (at["fx"] + at["cross"]),
                "attr_fx + attr_cross")


def _ages(F, snap) -> str:
    """연령마다 5개 연령 중 두드러지는(1위나 5위) 지표 하나. 같은 지표는 되도록 한 번만 쓴다."""
    P = {a: {p: snap["portfolios"][pid(a, p)] for p in PROFILES} for a in AGES}
    used, lines = set(), []
    for a in AGES:
        options = []
        for k, (name, fn, hi_txt, lo_txt) in enumerate(AGE_METRICS):
            vals = {x: fn(P[x]) for x in AGES}
            if vals[a] == max(vals.values()):
                options.append((name in used, k, name, hi_txt))
            elif vals[a] == min(vals.values()):
                options.append((name in used, k, name, lo_txt))
        gain = F.won(f"{fkey(a, Profile.MODERATE)}.gain", f"{who(a, Profile.MODERATE)} 원금 대비 손익", P[a][Profile.MODERATE]["gain_krw"],
                     "평가액 − 누적 불입", signed=True)
        if options:
            _, _, name, txt = min(options)
            used.add(name)
            lines.append(f"- **{AGE_LABEL[a]}.** {txt}({_age_fact(F, name, a, P[a])}). 중립안은 원금 대비 {_j(gain, '이다/다')}.")
        else:
            lines.append(f"- **{AGE_LABEL[a]}.** 이번 달 중립안 {_ret(F, a, Profile.MODERATE, P[a][Profile.MODERATE])}, 원금 대비 {_j(gain, '이다/다')}.")
    return "\n".join(lines)


def _watch(F, snap, research, assumptions, live) -> tuple[str, str]:
    y, m = (int(x) for x in snap["month"].split("-"))
    nxt = _next_review(y, m, assumptions)
    d = F.date("next_review", "다음 분기 점검 평가일(월말)", nxt.isoformat(), "분기 점검월 2·5·8·11월 말")
    lines = ["**그림.** `watch-board-wide`", ""]
    for c in sorted((research or {}).get("calendar", []), key=lambda c: str(c["date"])):  # 일정은 다음 달이라 분기 점검일보다 앞선다
        lines.append(f"- **{_md(_iso(str(c['date'])))}.** {c['what']} ⚠️ 일정 보도 (출처: {c['id']})")
    lines.append(f"- **{d}.** 다음 분기 점검. 모든 계좌를 목표 비중으로 되돌린다.")
    fxc = assumptions["fx"]
    if live:
        lines.append(f"- **조건.** 원/달러 {fxc['trigger_low']:,}원 하회 또는 {fxc['trigger_high']:,}원 상회면 분기 점검 전이라도 배분 전제를 다시 본다.")
    lines.append("- **매일.** 15개 계좌 모든 행의 5/25 밴드 이탈.")
    return f"다음 판단일은 {nxt.year}년 {_md(nxt)}", "\n".join(lines)


def _appendix(F, snap, first_year, holdings) -> dict[str, str]:
    v = {}
    head = ["계좌", "평가액", "누적 불입", "원금 대비 손익", "이번 달(원화)", "이번 달(달러)",
            *([] if first_year else ["연초 대비(원화)"]), "누적(원화)", "누적(달러)"]
    rows = []
    for a, p, s in _ports(snap):
        k, w = fkey(a, p), who(a, p)
        rows.append([w, F.won(f"{k}.value", f"{w} 평가액", s["value_krw"], "월말 종가 평가액"),
                     F.won(f"{k}.contributed", f"{w} 누적 불입", s["contributed_krw"], "시작금액 + 월 불입 합"),
                     F.won(f"{k}.gain", f"{w} 원금 대비 손익", s["gain_krw"], "평가액 − 누적 불입", signed=True),
                     _ret(F, a, p, s), _ret(F, a, p, s, "month_usd"), *([] if first_year else [_ret(F, a, p, s, "ytd")]),
                     _ret(F, a, p, s, "cum"), _ret(F, a, p, s, "cum_usd")])
    bench_month = {"sp500_krw": ("S&P 500 원화 환산 이번 달", "같은 엔진, VOO 100%"),
                   "kr_baseline": ("원화 기준선 이번 달", "같은 엔진, 개인투자용 국채 100%")}
    for bid, b in snap["benchmarks"].items():
        key = bid.removeprefix("bench-").replace("-", "_")
        rows.append([BENCH_LABEL[bid], "", "", "", F.pct(f"bench.{key}.month", *bench_month[key][:1], b["month"], bench_month[key][1]),
                     "", *([] if first_year else [F.pct(f"bench.{key}.ytd", f"{BENCH_LABEL[bid]} 연초 대비", b["ytd"], "같은 엔진, 전년말부터")]),
                     F.pct(f"bench.{key}.cum", f"{BENCH_LABEL[bid]} 누적", b["cumulative"], "같은 엔진, 시작일부터"), ""])
    v["APPX_RETURNS"] = _table(head, rows) + ("\n\n- 시작 연도라 연초 대비가 누적과 같다." if first_year else "")

    rows = []
    for a, p, s in _ports(snap):
        k, w, at = fkey(a, p), who(a, p), s["attribution_month"]
        rows.append([w, _ret(F, a, p, s),
                     F.pp(f"{k}.attr_local", f"{w} 현지 가격 몫", 100 * at["local"], "일별 기여 연결, 환율 고정"),
                     F.pp(f"{k}.attr_fx", f"{w} 환율 몫", 100 * at["fx"], "보유 단위 × 전일 가격 × 환율 변화"),
                     F.pp(f"{k}.attr_cross", f"{w} 교차항", 100 * at["cross"], "가격 변화 × 환율 변화"),
                     F.pct(f"{k}.usd_exposure", f"{w} 달러 노출 비중", s["classes"]["usd_exposure"]["actual_pct"] / 100,
                           "월말 평가액 기준", signed=False, digits=1)])
    v["APPX_FX"] = "원화 수익률은 현지 가격 몫, 환율 몫, 교차항의 합이다.\n\n" + _table(
        ["계좌", "원화 수익률", "현지 가격 몫", "환율 몫", "교차항", "달러 노출"], rows)

    def cell(name, lbl, x, basis, kind="pct"):
        if x is None:
            return "표본 부족"
        if kind == "num":
            return F._add(name, lbl, round(x, 2), "배", f"{x:.2f}", basis)
        return F.pct(name, lbl, x, basis, signed=kind == "signed")

    rows, sample = [], None
    targets = [(who(a, p), s["risk"], fkey(a, p), s) for a, p, s in _ports(snap)]
    targets += [("S&P 500 원화 환산", snap["benchmarks"]["bench-sp500-krw"].get("risk"), "bench.sp500_krw", None),
                ("원화 기준선", snap["benchmarks"]["bench-kr-baseline"].get("risk"), "bench.kr_baseline", None)]
    for w, rk, n, s in targets:
        if not rk:
            continue
        sample = sample or rk
        rows.append([w, cell(f"{n}.vol", f"{w} 변동성(연율)", rk["volatility"], "일별 수익률 표준편차 × √252"),
                     cell(f"{n}.mdd", f"{w} 최대낙폭", rk["max_drawdown"], "수익률 지수 고점 대비", "signed"),
                     cell(f"{n}.dd_now", f"{w} 고점 대비 현재 낙폭", s["drawdown"]["current"], "수익률 지수 고점 대비 월말", "pct") if s else "",
                     cell(f"{n}.sharpe", f"{w} 샤프지수", rk["sharpe"], "원화 기준선 대비 초과수익 ÷ 변동성", "num"),
                     cell(f"{n}.beta", f"{w} 베타", rk["beta"], "주간 수익률, S&P 500 원화 환산 대비", "num")])
    v["APPX_RISK"] = (f"시작일부터 이번 달 말까지 {sample['sample_days']}거래일, 주간 표본 {sample['sample_weeks']}주다.\n\n"
                      + _table(["계좌", "변동성(연율)", "최대낙폭", "현재 낙폭", "샤프지수", "베타"], rows))

    rows = []
    for a, p, s in _ports(snap):
        k, w = fkey(a, p), who(a, p)
        cells = [w]
        for c in ("equity", "bond", "cash", "usd_exposure"):
            x = s["classes"][c]
            cells.append(F.pct(f"{k}.class_target.{c}", f"{w} {CLASS_LABEL[c]} 목표", x["target_pct"] / 100, "배분표 집계", signed=False, digits=1)
                         + " → " + F.pct(f"{k}.class_actual.{c}", f"{w} {CLASS_LABEL[c]} 월말", x["actual_pct"] / 100, "월말 평가액 집계", signed=False, digits=1))
        rows.append(cells)
    v["APPX_CLASSES"] = "목표 → 월말. 달러 노출은 미국 상장 ETF 중 환노출 행의 합이다.\n\n" + _table(
        ["계좌", *(CLASS_LABEL[c] for c in ("equity", "bond", "cash", "usd_exposure"))], rows)

    names = {hid: h.name for hid, h in holdings.items()}
    extra = {"cash_krw": "대기 분배금(원화)", "cash_usd": "대기 분배금(달러, 환율 변화)", "fees_taxes": "비용·세금"}
    blocks = []
    for a in AGES:
        ports = {p: snap["portfolios"][pid(a, p)] for p in PROFILES}
        keys = [h for h in holdings if any(h in ports[p]["weights"] for p in PROFILES)]
        keys += [k for k in extra if any(k in ports[p]["attribution_month"]["by_holding"] for p in PROFILES)]
        rows = []
        for key in keys:
            cells = [names.get(key, extra.get(key, key))]
            for p in PROFILES:
                c = ports[p]["attribution_month"]["by_holding"].get(key)
                cells.append("-" if c is None else F.pp(f"{fkey(a, p)}.attr.{key}", f"{who(a, p)} {cells[0]} 기여", 100 * c,
                                                         "일별 기여를 누적 성장률로 연결"))
            rows.append(cells)
        rows.append(["**합계 = 이번 달 수익률**", *(f"**{_ret(F, a, p, ports[p])}**" for p in PROFILES)])
        blocks.append(f"**{AGE_LABEL[a]}**\n\n" + _table(["행", *(f"{p.label}안(%p)" for p in PROFILES)], rows))
    v["APPX_ATTRIBUTION"] = "\n\n".join(blocks)
    return v


def _sensitivity(F, snap, assumptions) -> str:
    cost = assumptions["costs"]["scenarios"]
    rows = []
    for a, p, s in _ports(snap):
        k, w = fkey(a, p), who(a, p)
        sens = s["sensitivity"]
        rows.append([w,
                     F.won(f"{k}.sens.contribution_low.value", f"{w} 월 불입 저 평가액", sens["contribution_low"]["value_krw"], "같은 엔진, 불입만 변경"),
                     F.won(f"{k}.sens.contribution_high.value", f"{w} 월 불입 고 평가액", sens["contribution_high"]["value_krw"], "같은 엔진, 불입만 변경"),
                     F.pct(f"{k}.sens.costs_low.twr", f"{w} 비용 {cost['low']['label']} 누적 수익률", sens["costs_low"]["twr_cumulative"], "같은 엔진, 비용률만 변경"),
                     F.pct(f"{k}.sens.costs_high.twr", f"{w} 비용 {cost['high']['label']} 누적 수익률", sens["costs_high"]["twr_cumulative"], "같은 엔진, 비용률만 변경")])
    base = cost[snap["cost_scenario"]]["label"]
    return (f"기본값은 월 불입 중, 비용 {_j(base, '이다/다')}. 한 가지만 바꾸고 나머지는 그대로 같은 엔진으로 다시 계산했다.\n\n"
            + _table(["계좌", "월 불입 저 평가액", "월 불입 고 평가액", f"비용 {cost['low']['label']} 누적", f"비용 {cost['high']['label']} 누적"], rows))


def _assumptions(F, snap, assumptions) -> str:
    cost = assumptions["costs"]["scenarios"][snap["cost_scenario"]]
    tax = assumptions["tax"]
    rows = []
    for a in AGES:
        cfg = assumptions["ages"][a]
        rows.append([AGE_LABEL[a],
                     F.won(f"age{a[:2]}.start_krw", f"{AGE_LABEL[a]} 시작금액", cfg["start_krw"], "가정표 §1, 2024년 증권계좌 평균 × 1.2", verdict="⚠️"),
                     F.won(f"age{a[:2]}.monthly_krw", f"{AGE_LABEL[a]} 월 불입(기본)", cfg["contribution_krw"][snap["scenario"]], "가정표 §1 중 시나리오", verdict="⚠️")])
    rb = assumptions["rates"]["kr_retail_bond_rate"][-1]["annual_pct"]
    cma = assumptions["rates"]["kr_cash_rate"][-1]["annual_pct"]
    return "\n".join([
        _table(["연령", "시작금액", "월 불입"], rows), "",
        "- 시작금액과 월 불입은 공식 통계가 아닌 추정치다. 실제 개인의 금액이 아니다. 증권계좌 안의 투자 자산만 다룬다.",
        "- 가상투자이며 실제 매매가 아니다. 매수·매도·평가는 모두 확정 종가와 그날 원/달러 종가로 한다. 소수 단위 매수를 허용한다.",
        "- 원/달러는 네이버 원/달러 종가(서울 날짜별)다. 미국 D일 종가에는 같은 날짜 값을 쓴다. 한국 휴일이라 그 값이 없는 미국 거래일은 연휴 뒤 첫 영업일 값으로 정산한 것으로 본다. 국내 증권사가 휴일 해외 매매를 임시 환율로 결제한 뒤 첫 영업일 환율로 차액을 정산하는 방식을 따른 것이다.",
        f"- 월 불입은 매월 1일 이후 미국·한국이 모두 열리는 첫 거래일에 넣는다. 분배금은 원천징수(미국 {tax['us_dividend_withholding_rate']:.0%}, 국내 {tax['kr_dividend_rate']:.1%}) 후 다음 불입일에 재투자한다.",
        f"- 비용은 '{cost['label']}' 시나리오다. 국내 수수료 {cost['kr_commission_rate']:.4%}, 해외 수수료 {cost['us_commission_rate']:.2%}, 환전 스프레드 {cost['fx_spread_rate']:.1%}. 증권사마다 다르므로 추정치다.",
        f"- 세금은 일반 규정 기준 추정치다. 해외 ETF 매매차익은 연 250만원 공제 후 {tax['foreign_etf_gain_rate']:.0%}를 다음 해 첫 거래일에 낸 것으로 계산한다. 국내 주식형 ETF 매매차익은 비과세, 국내 채권형 ETF 매매차익은 {tax['kr_bond_etf_gain_rate']:.1%}다.",
        f"- 개인투자용 국채 10년은 연 {rb}%(2026년 10~11월 발행 조건) 약정 이자로 쌓고 중도 매도하지 않는다. 원화 CMA·MMF는 연 {cma}%(가정)에서 이자소득세를 뺀다.",
        "- 국고채 3년 행은 시리즈 문서의 KODEX 국고채3년(114260) 대신 TIGER 국채3년(114820)으로 운용한다. 비중과 역할은 같다.",
        "- QQQI 분배율 14.7%는 세전 추정치이며 원금 반환이 포함된다. 분배금은 매달 달라진다.",
        "- 과거 가상 성과는 미래 수익을 보장하지 않는다.",
    ])


def _sources(research) -> str:
    items = [*(research or {}).get("events", []), *(research or {}).get("calendar", [])]
    if not items:
        return "이번 달 리포트에 인용한 기사 출처는 없다. 숫자는 모두 가격 캐시와 엔진 계산이다."
    return _table(["id", "발행처", "제목", "URL", "게시일", "발췌"],
                  [[x["id"], x["publisher"], x["title"], x["url"], str(x["published"]), x["excerpt"].replace("|", "/")] for x in items])


def build(snaps: list[dict], assumptions: dict | None = None, holdings=None, research: dict | None = None,
          checks: list[dict] | None = None, prices: dict | None = None) -> tuple[str, list]:
    """snaps는 시작 월부터 이번 달까지(월 순서). 마지막 스냅샷의 달 리포트를 만든다."""
    assumptions = assumptions or load_assumptions()
    holdings = holdings or load_holdings()
    snap = snaps[-1]
    if not snap["complete"]:
        raise ReportError(f"{snap['month']} 스냅샷이 아직 완결되지 않았다(월말 종가 미확정)")
    y, m = (int(x) for x in snap["month"].split("-"))
    any_port = snap["portfolios"][pid("40s", Profile.MODERATE)]
    as_of = any_port["as_of"]
    F = Facts(PREFIX, as_of)
    start = _iso(snap["start"])
    live = snap.get("live", True)
    ctx = {"names": {hid: h.name for hid, h in holdings.items()}}
    v: dict[str, str] = {"YEAR": str(y), "MONTH": str(m)}
    issued = dt.date(y + (m == 12), m % 12 + 1, 2)
    v["ISSUED"] = f"{issued.year}년 {_md(issued)}" if live else "백테스트 소급 작성"
    v["AS_OF"] = F.date("as_of", "평가 기준일(확정 종가)", as_of, "월말 마지막 거래일")
    v["PERIOD"] = f"{start.year}년 {_md(start)} ~ {y}년 {_md(_iso(as_of))}" + ("" if live else " (백테스트)")
    v["FX_CLOSE"] = F.rate("fx_close", "월말 원/달러", snap["markets"]["fx"]["close"], "네이버 원/달러 월말 종가")

    ranked = story.rank(snaps)
    lead_c = ranked[0]
    bench = story.build(F, next(c for c in ranked if c.kind == "bench_gap"), snaps, ctx)
    fixed_pictures = {"heatmap-wide", "event-timeline-wide", bench.picture, "watch-board-wide"}
    evidence = [story.build(F, c, snaps, ctx) for c in story.pick(ranked, 3, fixed_pictures)]
    lead = bench if lead_c.kind == "bench_gap" else next(b for b in evidence if b.kind == lead_c.kind)

    v["MESSAGE"] = lead.claim
    v["S1_TITLE"] = lead.question
    v["S1_BODY"] = "\n".join([f"**{lead.headline}.**", "", lead.claim, "",
                              f"- 근거 장면: {'장면 7' if lead is bench else '장면 4'}."])
    v["S2_TITLE"] = "15개 계좌, 이번 달 원화 수익률"
    v["S2_BODY"] = "\n".join(["**그림.** `heatmap-wide`", "", _heatmap(F, snap), "",
                              f"- 시장 맥락: {_market_line(F, snap)}."])
    v["S3_TITLE"], v["S3_BODY"] = _why(F, snap, research, prices, as_of)
    for i, b in enumerate(evidence, start=4):
        v[f"S{i}_TITLE"], v[f"S{i}_LABEL"], v[f"S{i}_BODY"] = b.headline, b.label, _section(b)
    for i in range(4 + len(evidence), 7):
        v[f"S{i}_TITLE"], v[f"S{i}_LABEL"], v[f"S{i}_BODY"] = "이번 달 추가 근거 없음", "근거", "- 이야기 후보가 더 없다."
    v["S7_TITLE"], v["S7_BODY"] = bench.headline, _section(bench)
    v["S8_TITLE"], v["S8_BODY"] = _rules(F, snap)
    v["S9_TITLE"] = "연령별로 보면"
    v["S9_BODY"] = _ages(F, snap)
    v["S10_TITLE"], v["S10_BODY"] = _watch(F, snap, research, assumptions, live)
    v["SCENE_MAP"] = "\n".join(f"{i}. {t}" for i, t in enumerate(
        [v["S1_TITLE"], v["S2_TITLE"], v["S3_TITLE"], v["S4_TITLE"], v["S5_TITLE"], v["S6_TITLE"], v["S7_TITLE"],
         v["S8_TITLE"], v["S9_TITLE"], v["S10_TITLE"], "면책"], start=1))
    v["EXEC_SUMMARY"] = "\n".join([
        f"- **{lead.headline}.** {lead.claim}",
        f"- **시장은 {_market_line(F, snap)}.**",
        *(f"- **{b.headline}.**" for b in evidence if b is not lead),
        f"- **{bench.headline}.**",
        f"- **{v['S8_TITLE']}.**",
    ])
    first_buy = min((b["date"] for b in any_port["month_events"]["buys"] if b["reason"] == "contribution"), default=None)
    v["START_NOTE"] = _start_note(start, y, m, first_buy, live)
    v.update(_appendix(F, snap, start.year == y, holdings))
    v["SENSITIVITY_TABLE"] = _sensitivity(F, snap, assumptions)
    v["ASSUMPTIONS"] = _assumptions(F, snap, assumptions)
    rows_chk = checks if checks is not None else _data_checks(y, m)
    v["DATA_CHECKS"] = ("이번 달 데이터 점검 경고:\n\n" + _table(
        ["날짜", "심볼", "내용", "세부"], [[c["date"], c["symbol"], CHECK_LABEL.get(c["kind"], c["kind"]), c["detail"]] for c in rows_chk])
        if rows_chk else "이번 달 데이터 점검 경고는 없다.")
    v["SOURCES_TABLE"] = _sources(research)
    for kind in charts.MONTHLY_KINDS:
        v[f"{kind.upper()}_CHART"] = f"![{charts.monthly_alt(kind, snap['start'][:7], snap['month'])}]({stem(snap['month'])}-{kind}.svg)"
    v["FACTS_TABLE"] = F.table()
    text = render((TEMPLATES / "age-portfolio-monthly-template.md").read_text(encoding="utf-8"), v)
    guards.check(text, None)
    return text, list(F.rows.values())


def write(month: str, source: str = "live", out_dir: Path = REPORTS, snap_dir: Path | None = None) -> list[Path]:
    snap_dir = snap_dir or ROOT / "out" / source / "snapshots"
    first = json.loads((snap_dir / f"{month}.json").read_text(encoding="utf-8"))
    try:
        snaps = charts.load(snap_dir, first["start"][:7], month)
    except charts.ChartError as e:
        raise ReportError(str(e)) from e
    text, facts = build(snaps, research=load_research(month), prices=event_prices())
    svgs = {"heatmap": charts.heatmap_svg(snaps[-1], AGE_LABEL), "paths": charts.paths_svg(snaps)}
    for svg in svgs.values():
        guards.check(svg, None)
    out = out_dir / month[:4]
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{stem(month)}.md"
    path.write_text(text, encoding="utf-8")
    path.with_suffix(".facts.json").write_text(json.dumps([asdict(f) for f in facts], ensure_ascii=False, indent=1),
                                               encoding="utf-8")
    for kind, svg in svgs.items():
        svg_path = out / f"{stem(month)}-{kind}.svg"
        svg_path.write_text(svg, encoding="utf-8")
        charts.png(svg_path, svg_path.with_suffix(".png"))
    return [path]


def outputs(path: Path) -> list[Path]:
    """통합 월간 리포트 하나가 게시하는 파일: 본문, 사실 목록, 차트 SVG와 PNG."""
    return [path, path.with_suffix(".facts.json"),
            *(path.with_name(f"{path.stem}-{k}{ext}") for k in charts.MONTHLY_KINDS for ext in (".svg", ".png"))]


def write_all(month: str, source: str = "live", out_dir: Path = REPORTS, snap_path: Path | None = None) -> list[Path]:
    """그달 게시할 리포트 전부. 통합 월간 1개, 분기 점검월이면 연령별 분기 5개를 더한다."""
    from paper import quarterly

    snap_dir = (snap_path.parent if snap_path else ROOT / "out" / source / "snapshots")
    return write(month, source, out_dir, snap_dir) + quarterly.write(month, source, out_dir, snap_dir)


def files_of(path: Path) -> list[Path]:
    from paper import quarterly

    return quarterly.outputs(path) if path.name.startswith("age-portfolio-quarterly-") else outputs(path)
