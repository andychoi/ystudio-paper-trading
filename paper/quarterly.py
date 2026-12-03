"""분기 점검월(2·5·8·11월)의 연령별 리포트 5개. 그 연령 3안의 석 달과 분기 점검을 다룬다.

통합 월간 리포트(paper/monthly.py)가 15개 계좌의 그달 이야기를 맡고, 이 리포트는 한 연령의 분기 판단을 맡는다.
다른 연령의 숫자는 싣지 않는다(guards). 형식은 templates/age-portfolio-quarterly-template.md에만 있다.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import asdict
from pathlib import Path

from paper import charts, guards, market
from paper.facts import AGE_LABEL, Fact, Facts, ReportError, _iso, _j, _md, _table, render
from paper.model import AGES, Profile, load_holdings
from paper.rebalance import rebalance_targets
from paper.report import (BENCH_LABEL, CHECK_LABEL, CLASS_LABEL, POLICY_LABEL, REASON_LABEL, REPORTS, TEMPLATES,
                          _assumptions, _data_checks, _next_review)
from paper.research import SIDES
from paper.snapshot import ROOT, load_assumptions

PROFILES = (Profile.CONSERVATIVE, Profile.MODERATE, Profile.AGGRESSIVE)
LABEL = {p: p.label + "안" for p in PROFILES}
POLICIES = ("daily_5_25_plus_quarterly", "monthly_flat_5", "quarterly_fixed")
SCENE_ROWS = 7  # ystudio mobile 표 한도


def stem(age: str, month: str) -> str:
    return f"age-portfolio-quarterly-{age}-{month}"


def is_review(snap: dict) -> bool:
    """분기 점검월 스냅샷에는 규칙 비교가 붙는다(snapshot.py)."""
    return bool(snap.get("policy_comparison"))


def _chain(xs) -> float:
    out = 1.0
    for x in xs:
        out *= 1 + x
    return out - 1


class Quarter:
    """그 연령 3안의 석 달(시작 월이 분기 안이면 시작 월부터)."""

    def __init__(self, snaps: list[dict], age: str):
        y, m = (int(x) for x in snaps[-1]["month"].split("-"))
        k = y * 12 + m - 1 - 2
        lo = f"{k // 12:04d}-{k % 12 + 1:02d}"
        self.snaps = [s for s in snaps if s["month"] >= lo]
        self.age = age
        self.months = [s["month"] for s in self.snaps]

    def port(self, p: Profile, i: int = -1) -> dict:
        return self.snaps[i]["portfolios"][f"{self.age}-{p.value}"]

    def ret(self, p: Profile, cur: str = "krw") -> float:
        return _chain(s["portfolios"][f"{self.age}-{p.value}"]["returns"]["month"][cur] for s in self.snaps)

    def bench(self, bid: str) -> float:
        return _chain(s["benchmarks"][bid]["month"] for s in self.snaps)

    def fx(self) -> tuple[float, float]:
        return self.snaps[0]["markets"]["fx"]["prev_close"], self.snaps[-1]["markets"]["fx"]["close"]

    def pnl(self, p: Profile) -> dict[str, float]:
        out: dict[str, float] = {}
        for s in self.snaps:
            for h, w in s["portfolios"][f"{self.age}-{p.value}"]["attribution_month"]["by_holding_krw"].items():
                out[h] = out.get(h, 0.0) + w
        return out

    @property
    def span(self) -> str:
        a, b = self.months[0], self.months[-1]
        return f"{int(a[:4])}년 {int(a[5:])}월 ~ {int(b[5:])}월" if a[:4] == b[:4] else \
            f"{int(a[:4])}년 {int(a[5:])}월 ~ {int(b[:4])}년 {int(b[5:])}월"


# ---- 훅: 그 연령 분기의 가장 큰 이야기 하나 ----
# 크기 ÷ 기준값이 가장 큰 후보가 리드다. 기준값은 "평범한 분기"의 크기다(%p). 동점이면 이 순서다.
LEAD_BASE = {"rule_gap": 1.0, "fx_gap": 2.0, "profile_spread": 3.0, "drawdown": 5.0}


def _rule_gap(snap: dict | None, age: str) -> dict:
    """성향별 (기본 규칙 − 월간 일괄) 시작일부터 순수익률 차이. 규칙 비교가 없는 달이면 빈 dict."""
    pc = (snap or {}).get("policy_comparison") or {}
    out = {}
    for p in PROFILES:
        row = pc.get(f"{age}-{p.value}") or {}
        if row.get(POLICIES[0]) and row.get(POLICIES[1]):
            out[p] = row[POLICIES[0]]["net_twr"] - row[POLICIES[1]]["net_twr"]
    return out


def _prev_review(snaps: list[dict]) -> dict | None:
    return next((s for s in reversed(snaps[:-1]) if is_review(s)), None)


def _lead_sizes(q: Quarter, snaps: list[dict]) -> dict[str, float]:
    out = {}
    now, before = _rule_gap(snaps[-1], q.age), _rule_gap(_prev_review(snaps), q.age)
    # 규칙 차이는 시작일부터 쌓이므로 이번 분기에 벌어진 만큼만 잰다. 그래야 매 분기 같은 이야기가 리드가 되지 않는다.
    widen = [abs(100 * (abs(now[p]) - abs(before.get(p, 0.0)))) for p in now]
    if widen and any(widen):
        out["rule_gap"] = max(widen)
    out["fx_gap"] = abs(100 * (q.ret(Profile.MODERATE) - q.ret(Profile.MODERATE, "usd")))
    out["profile_spread"] = abs(100 * (q.ret(Profile.AGGRESSIVE) - q.ret(Profile.CONSERVATIVE)))
    dd = q.port(Profile.AGGRESSIVE).get("drawdown")
    if dd and dd["current"] < 0:
        out["drawdown"] = -100 * dd["current"]
    return out


def _lead(F: Facts, q: Quarter, snaps: list[dict]) -> tuple[str, str, str, str]:
    """(kind, 결론형 제목, 주장, 질문)."""
    sizes = _lead_sizes(q, snaps)
    kind = max(LEAD_BASE, key=lambda k: (sizes.get(k, 0) / LEAD_BASE[k], -list(LEAD_BASE).index(k)))
    age = AGE_LABEL[q.age]
    if kind == "rule_gap":
        now, before = _rule_gap(snaps[-1], q.age), _rule_gap(_prev_review(snaps), q.age)
        p = max(now, key=lambda x: abs(abs(now[x]) - abs(before.get(x, 0.0))))
        g = F.pp(f"{p.value}.policy.gap", f"{LABEL[p]} 기본 규칙과 월간 일괄 규칙의 순수익률 차이 크기", 100 * abs(now[p]),
                 "시작일부터 순수익률 차이, 부호 뺌", signed=False)
        delta = abs(now[p]) - abs(before.get(p, 0.0))
        w = F.pp(f"{p.value}.policy.gap_q", f"{LABEL[p]} 이번 분기 규칙 차이 변화 크기", abs(100 * delta),
                 "|기본 − 월간 일괄| 이번 점검 − 지난 점검, 부호 뺌", signed=False)
        moved = f"{w} 더 벌어졌다" if delta > 0 else f"{w} 좁혀졌다"
        side = "낮았다" if now[p] < 0 else "높았다"
        return (kind, f"규칙을 자주 지킨 쪽이 {'뒤졌다' if now[p] < 0 else '앞섰다'}, 차이는 이번 분기에 {moved}",
                f"{age} {LABEL[p]}의 시작일부터 순수익률은 매일 5/25 규칙이 월 1회 ±5%p 규칙보다 {g} {side}. "
                f"그 차이는 이번 분기에 {moved}. 이 구간의 경로에서 나온 차이라 일반적인 우위로 읽지 않는다.",
                "리밸런싱을 자주 하면 정말 좋을까요?")
    if kind == "fx_gap":
        p = Profile.MODERATE
        k_ = F.get(f"{p.value}.q_krw")
        u_ = F.get(f"{p.value}.q_usd")
        d = F.get(f"{p.value}.q_fx_gap")
        return (kind, f"같은 {LABEL[p]}, 원화와 달러로 보면 {d} 달랐다",
                f"{age} {LABEL[p]}의 이번 분기 수익률은 원화 {k_}, 달러 {_j(u_, '이다/다')}. 차이 {_j(d, '은/는')} 환율이 만든 몫이다.",
                "같은 계좌, 원화와 달러로 보면 얼마나 다를까요?")
    if kind == "profile_spread":
        a_, c_ = F.get("aggressive.q_krw"), F.get("conservative.q_krw")
        d = F.pp("q_spread", "분기 공격안 − 보수안", 100 * (q.ret(Profile.AGGRESSIVE) - q.ret(Profile.CONSERVATIVE)),
                 "분기 원화 TWR 차이")
        return (kind, f"성향만 바꿔도 석 달에 {d} 갈렸다",
                f"같은 {age}라도 이번 분기 공격안은 {a_}, 보수안은 {_j(c_, '이다/다')}. 성향 선택이 석 달 만에 {d}의 차이를 만들었다.",
                "성향만 바꾸면 석 달 동안 얼마나 달라질까요?")
    dd = q.port(Profile.AGGRESSIVE)["drawdown"]
    depth = F.pct("aggressive.dd_depth", "공격안 고점 대비 낙폭 크기", -dd["current"], "수익률 지수 고점 대비 분기말, 부호 뺌", signed=False)
    won = F.won("aggressive.dd_won", "공격안 고점 대비 원화 환산 감소액", -dd["won"], "평가액 ÷ (1 + 낙폭) − 분기말 평가액")
    peak = F.date("aggressive.dd_peak", "공격안 수익률 지수 고점일", dd["peak_date"], "일별 수익률 지수 최고일")
    return (kind, f"공격안은 고점보다 {depth} 낮은 곳에서 분기를 마쳤다",
            f"{age} 공격안은 {peak} 고점보다 {depth} 낮다. 지금 평가액으로 치면 약 {_j(won, '이/가')} 줄어든 셈이다.",
            "고점에서 내려온 계좌, 원화로는 얼마나 줄었을까요?")


# ---- 장면 ----

def _scorecard(F: Facts, q: Quarter) -> tuple[str, str]:
    rows = []
    for p in PROFILES:
        s = q.port(p)
        rows.append([LABEL[p],
                     F.pct(f"{p.value}.q_krw", f"{LABEL[p]} 분기 수익률(원화)", q.ret(p), "월별 TWR 연결"),
                     F.pct(f"{p.value}.q_usd", f"{LABEL[p]} 분기 수익률(달러)", q.ret(p, "usd"), "월별 달러 TWR 연결"),
                     F.won(f"{p.value}.value", f"{LABEL[p]} 평가액", s["value_krw"], "분기말 종가 평가액"),
                     F.won(f"{p.value}.gain", f"{LABEL[p]} 원금 대비 손익", s["gain_krw"], "평가액 − 누적 불입", signed=True)])
    for bid in ("bench-sp500-krw", "bench-kr-baseline"):
        key = bid.removeprefix("bench-").replace("-", "_")
        rows.append([BENCH_LABEL[bid], F.pct(f"bench.{key}.q", f"{BENCH_LABEL[bid]} 분기 수익률", q.bench(bid), "같은 엔진, 월별 연결"),
                     "", "", ""])
    r = {p: q.ret(p) for p in PROFILES}
    best = max(PROFILES, key=r.get)
    sp = q.bench("bench-sp500-krw")
    above = sum(r[p] > sp for p in PROFILES)
    title = (f"{_j(LABEL[best], '이/가')} 가장 높았다({F.get(f'{best.value}.q_krw')}), "
             f"S&P 500 원화 환산({F.get('bench.sp500_krw.q')})보다 나은 안은 " + (f"{above}개" if above else "없었다"))
    return title, "\n".join(["**그림.** `level-columns-wide`", "",
                             f"{q.span}, 비용·세금 차감 후 원화 기준:", "",
                             _table(["구분", "분기(원화)", "분기(달러)", "평가액", "원금 대비 손익"], rows), "",
                             "- 수익률은 시간가중수익률(TWR, 불입 시점과 크기의 영향을 뺀 운용 성과)이다. 기준선은 같은 엔진, 같은 날 시작이다."])


def _fx_scene(F: Facts, q: Quarter) -> tuple[str, str]:
    lo, hi = q.fx()
    a = F.rate("q_fx_open", "분기 시작 전월말 원/달러", lo, "네이버 원/달러 종가")
    b = F.rate("q_fx_close", "분기말 원/달러", hi, "네이버 원/달러 종가")
    c = F.pct("q_fx_change", "분기 원/달러 변화율", hi / lo - 1, "분기말 ÷ 분기 시작 전월말 − 1")
    rows = []
    for p in PROFILES:
        d = 100 * (q.ret(p) - q.ret(p, "usd"))
        rows.append([LABEL[p], F.get(f"{p.value}.q_krw"), F.get(f"{p.value}.q_usd"),
                     F.pp(f"{p.value}.q_fx_gap", f"{LABEL[p]} 분기 원화 − 달러 수익률", d, "분기 원화 TWR − 달러 TWR"),
                     F.pct(f"{p.value}.usd_exposure", f"{LABEL[p]} 달러 노출 비중", q.port(p)["classes"]["usd_exposure"]["actual_pct"] / 100,
                           "분기말 평가액 기준", signed=False, digits=1)])
    return (f"원/달러 {c}, 원화와 달러 수익률이 갈렸다",
            "\n".join(["**그림.** `waterfall-wide`", "",
                       f"원/달러는 {a}에서 {_j(b, '으로/로')} {c} 움직였다. 달러 노출이 클수록 원화와 달러 수익률 차이가 크다.", "",
                       _table(["성향", "원화", "달러", "차이", "달러 노출"], rows)]))


def _drivers(F: Facts, q: Quarter, names: dict) -> tuple[str, str]:
    pnl = {p: q.pnl(p) for p in PROFILES}
    held = [h for h in names if any(h in pnl[p] for p in PROFILES)]
    order = sorted(held, key=lambda h: -abs(pnl[Profile.MODERATE].get(h, 0.0)))
    rows = []
    for h in order[:SCENE_ROWS]:
        cells = [names[h]]
        for p in PROFILES:
            x = pnl[p].get(h)
            cells.append("-" if x is None else F.won(f"{p.value}.q_pnl.{h}", f"{LABEL[p]} {names[h]} 분기 손익", x, "월별 행 손익 합", signed=True))
        rows.append(cells)
    top = order[0]
    mod = pnl[Profile.MODERATE]
    tail = "" if len(order) <= SCENE_ROWS else f"\n\n- 나머지 {len(order) - SCENE_ROWS}개 행은 부록 A2에 있다."
    return (f"중립안에서 가장 크게 움직인 행은 {names[top]}, 석 달 {F.get(f'moderate.q_pnl.{top}')}",
            "\n".join(["**그림.** `diverging-columns-wide`", "",
                       "석 달 동안 행별로 번 돈과 잃은 돈(원화, 중립안 크기 순):", "",
                       _table(["행", *(LABEL[p] for p in PROFILES)], rows)]) + tail
            + ("\n\n- 개인투자용 국채와 원화 CMA·MMF는 가격이 없고 약정 이자로만 쌓인다." if any(h in mod for h in ("kr_retail_bond", "kr_cash")) else ""))


def _balance(F: Facts, q: Quarter, snap: dict, chart: str) -> tuple[str, str]:
    rows = []
    for c in ("equity", "bond", "cash", "usd_exposure"):
        cells = [CLASS_LABEL[c]]
        for p in PROFILES:
            x = q.port(p)["classes"][c]
            tgt = F.pct(f"{p.value}.class_target.{c}", f"{LABEL[p]} {CLASS_LABEL[c]} 목표", x["target_pct"] / 100, "배분표 집계", signed=False, digits=1)
            act = F.pct(f"{p.value}.class_actual.{c}", f"{LABEL[p]} {CLASS_LABEL[c]} 분기말", x["actual_pct"] / 100, "분기말 평가액 집계", signed=False, digits=1)
            cells.append(f"{tgt} → {act}")
        rows.append(cells)
    eq_gap = max(abs(q.port(p)["classes"]["equity"]["actual_pct"] - q.port(p)["classes"]["equity"]["target_pct"]) for p in PROFILES)
    g = F.pp("equity_gap_max", "주식 비중 목표 대비 최대 이탈(3안)", eq_gap, "자산군 집계 분기말 − 목표", signed=False)
    pend = sorted({pr["executes_on"] for p in PROFILES for pr in q.port(p)["pending_rebalances"] if pr["reason"] == "quarterly"})
    when = f"{_md(_iso(pend[0]))} 종가로 3안 모두 목표 비중으로 되돌린다" if pend else "분기 점검 리밸런싱은 이미 실행됐다"
    done = sum(1 for s in q.snaps for p in PROFILES for r in s["portfolios"][f"{q.age}-{p.value}"]["month_events"]["rebalances"])
    n = F.count("q_rebalances", "분기 중 실행한 리밸런싱(3안 합)", done, "분기 석 달 실행 이벤트 수", "회")
    return (f"주식 비중은 목표에서 최대 {g} 벗어났다, {when}",
            "\n".join([chart, "", "**그림.** `paired-columns-wide`", "", "자산군 목표 → 분기말(달러 노출은 미국 상장 ETF 중 환노출 행의 합):", "",
                       _table(["자산군", *(f"{LABEL[p]}" for p in PROFILES)], rows), "",
                       f"- 분기 동안 3안 합계 리밸런싱 {_j(n, '이/가')} 실행됐다(5/25 밴드 이탈과 분기 점검). 내역은 부록 A3에 있다.",
                       f"- 분기 점검월 말에는 이탈이 없어도 목표 비중으로 되돌린다. {when}."]))


def _rules(F: Facts, q: Quarter, snap: dict) -> tuple[str, str, str]:
    pc = snap["policy_comparison"]
    rows, detail = [], []
    for p in PROFILES:
        row = pc[f"{q.age}-{p.value}"]
        cells = [LABEL[p]]
        for pol in POLICIES:
            m = row.get(pol)
            if m is None:
                cells.append("-")
                continue
            key = f"{p.value}.policy.{pol}"
            cells.append(F.pct(f"{key}.twr", f"{LABEL[p]} {POLICY_LABEL[pol]} 순수익률", m["net_twr"], "같은 구간·같은 엔진, 비용·세금 차감 후"))
            detail.append([LABEL[p], POLICY_LABEL[pol], F.get(f"{key}.twr"),
                           F.pct(f"{key}.turnover", f"{LABEL[p]} {POLICY_LABEL[pol]} 매도 회전율", m["turnover"], "매도 금액 ÷ 평균 평가액", signed=False),
                           F.pp(f"{key}.max_drift", f"{LABEL[p]} {POLICY_LABEL[pol]} 최대 이탈", m["max_abs_drift_pp"], "일별 행 비중 − 목표 최대", signed=False),
                           F.count(f"{key}.rebalances", f"{LABEL[p]} {POLICY_LABEL[pol]} 리밸런싱 횟수", m["rebalances"], "실행 횟수", "회")])
        rows.append(cells)
    best = {p: max((x for x in POLICIES if pc[f"{q.age}-{p.value}"].get(x)), key=lambda x: pc[f"{q.age}-{p.value}"][x]["net_twr"]) for p in PROFILES}
    same = all(len({round(m["net_twr"], 10) for m in pc[f"{q.age}-{p.value}"].values() if m}) == 1 for p in PROFILES)
    if same:
        title = "세 규칙의 결과가 아직 같다"
    elif len(set(best.values())) == 1:
        title = f"3안 모두 {POLICY_LABEL[next(iter(best.values()))]} 규칙이 가장 높았다"
    else:
        title = "성향마다 가장 나은 규칙이 달랐다"
    body = "\n".join(["**그림.** `heatmap-wide`", "",
                      "세 가지 리밸런싱 규칙을 시작일부터 같은 구간, 같은 엔진으로 다시 돌린 순수익률이다:", "",
                      _table(["성향", *(POLICY_LABEL[x] for x in POLICIES)], rows), "",
                      "- 차이는 이 구간의 시장 경로에서 나온 것이라 일반적인 우위로 읽지 않는다. 규칙은 바꾸지 않는다."])
    return title, body, _table(["성향", "규칙", "순수익률", "매도 회전율", "최대 이탈", "횟수"], detail)


RATE_SHIFT_PP = 0.5  # 분기 사이 시장금리가 이만큼 움직이면 전제가 바뀐 것으로 본다


def _premises(F: Facts, q: Quarter, rates: dict, assumptions: dict, live: bool) -> tuple[list[list[str]], list[str], list[str]]:
    """분기 초(직전 분기말)와 분기말의 전제 값. 모두 as_of 이전 기록만 읽는다(market.rate_on)."""
    as_of = _iso(q.port(Profile.MODERATE)["as_of"])
    q0 = dt.date(int(q.months[0][:4]), int(q.months[0][5:]), 1) - dt.timedelta(days=1)
    rows, changed, unknown = [], [], []

    def level(name, label, series, basis, decision=False):
        series = series or {}
        a, b = market.rate_on(series, q0), market.rate_on(series, as_of)
        if b is None:
            rows.append([label, "기록 없음", "기록 없음", "-"])
            unknown.append(label)
            return
        now = F.pct(f"premise.{name}.now", f"{label} 분기말", b[1] / 100, basis, signed=False)
        start = "기록 없음" if a is None else F.pct(f"premise.{name}.start", f"{label} 분기 초", a[1] / 100, basis, signed=False)
        if decision:
            # 분기 초 값을 몰라도, 분기 안에 기록된 결정(직전 기록과 값이 다른 날)은 변화로 센다
            days = sorted(d for d in series if d <= as_of)
            moves = [(d, series[d] - series[p]) for p, d in zip(days, days[1:]) if q0 < d and abs(series[d] - series[p]) > 1e-9]
            d = sum(x for _, x in moves)
            now += f" ({F.date(f'premise.{name}.decided', f'{label} 마지막 결정일', b[0].isoformat(), '네이버 정책금리 결정일')} 결정)"
            change = F.pp(f"premise.{name}.change", f"{label} 분기 중 결정 변화", d, "분기 안 결정의 변화폭 합") if moves else (
                "결정 없음" if a is not None else "-")
            rows.append([label, start, now, change])
            if moves:
                changed.append(f"{label} {'인상' if d > 0 else '인하' if d < 0 else '변경'}")
            return
        if a is None:
            rows.append([label, start, now, "-"])
            return
        d = b[1] - a[1]
        rows.append([label, start, now, F.pp(f"premise.{name}.change", f"{label} 분기 변화", d, "분기말 − 분기 초")])
        if abs(d) >= RATE_SHIFT_PP:
            changed.append(f"{label} {'상승' if d > 0 else '하락'}")

    for code, label in market.POLICY_RATES.items():
        level(code.split("=")[0].lower(), label, rates.get(code), "네이버 정책금리(결정일 기준)", decision=True)
    level("kr3y", "한국 국채 3년 금리", rates.get(market.KR3Y), "네이버 한국 국채 3년 일별 종가")
    tnx = [s["markets"].get("indices", {}).get("^TNX") for s in q.snaps]
    if tnx[0] and tnx[-1]:
        d = tnx[-1]["close"] - tnx[0]["prev_close"]
        rows.append(["미국 10년물 금리", F.pct("premise.tnx.start", "미국 10년물 금리 분기 초", tnx[0]["prev_close"] / 100, "Yahoo ^TNX", signed=False),
                     F.pct("premise.tnx.now", "미국 10년물 금리 분기말", tnx[-1]["close"] / 100, "Yahoo ^TNX", signed=False),
                     F.pp("premise.tnx.change", "미국 10년물 금리 분기 변화", d, "분기말 − 분기 초")])
        if abs(d) >= RATE_SHIFT_PP:
            changed.append(f"미국 10년물 금리 {'상승' if d > 0 else '하락'}")
    lo, hi = q.fx()
    fx_days = [v for d, v in (rates.get("fx") or {}).items() if q0 < d <= as_of]
    rng = (f"{F.rate('premise.fx.low', '분기 원/달러 최저', min(fx_days), '네이버 원/달러 일별 종가')}~"
           f"{F.rate('premise.fx.high', '분기 원/달러 최고', max(fx_days), '네이버 원/달러 일별 종가')}") if fx_days else "-"
    rows.append(["원/달러(분기 범위)", F.get("q_fx_open"), F.get("q_fx_close"), rng])
    if live:
        fxc = assumptions["fx"]
        out = [x for x in (lo, hi) if not fxc["trigger_low"] <= x <= fxc["trigger_high"]]
        if hi != lo and (fxc["trigger_low"] <= lo <= fxc["trigger_high"]) != (fxc["trigger_low"] <= hi <= fxc["trigger_high"]) or out:
            changed.append("원/달러 트리거 구간 이탈" if not fxc["trigger_low"] <= hi <= fxc["trigger_high"] else "원/달러 트리거 구간 복귀")
    return rows, changed, unknown


def _outlook(F: Facts, q: Quarter, research: dict | None, rates: dict, assumptions: dict, live: bool) -> tuple[str, str, str]:
    """전망 장면. 사람의 입력 없이 만든다: 전제 값은 캐시, 엇갈리는 견해는 검증을 통과한 기사(paper/research.py)."""
    rows, changed, unknown = _premises(F, q, rates, assumptions, live)
    policy_unknown = [x for x in unknown if x in market.POLICY_RATES.values()]
    checked = ("정책금리는 기록이 없어 판단하지 않았다" if len(policy_unknown) == len(market.POLICY_RATES) else
               "분기 안에 기록된 정책금리 변경 없음" + (f"({', '.join(policy_unknown)}는 기록 없음)" if policy_unknown else ""))
    views = {v["side"]: v for v in (research or {}).get("views", [])}
    lines = ["**그림.** `two-sides-wide`", "", "분기 초(직전 분기말)와 분기말의 전제 값:", "",
             _table(["전제", "분기 초", "분기말", "변화"], rows), ""]
    for side, label in SIDES.items():
        v = views.get(side)
        lines.append(f"- **{label}.** " + (f"{v['summary']} ⚠️ 견해 (출처: {v['id']})" if v else
                                           "검증을 통과한 기사가 없어 싣지 않는다."))
    if live:
        fxc = assumptions["fx"]
        lines.append(f"- **원/달러 트리거.** {fxc['trigger_low']:,}원 하회 또는 {fxc['trigger_high']:,}원 상회면 배분 전제를 다시 본다.")
    else:
        lines.append("- 원/달러 트리거는 2026년 11월 기준이라 백테스트 구간에는 적용하지 않는다.")
    lines.append("- **전제 변화.** " + (", ".join(changed) + "." if changed else
                                       f"확인된 변화는 없다({checked}, 시장금리 변화 {RATE_SHIFT_PP}%p 미만{', 트리거 구간 안' if live else ''}).")
                 + " 이 리포트는 다음 분기 수익률을 예상하지 않는다.")
    title = ("전제 변화 있음, " + ", ".join(changed)) if changed else "확인된 전제 변화 없음, 배분 전제를 그대로 둔다"
    src = ["- 정책금리: 네이버 증권 시장지표(한국은행 KROCRT=ECIX, 미국 연준 USFOMC=ECIX), 결정일 기준 기록",
           f"- 한국 국채 3년: 네이버 증권 시장지표({market.KR3Y}) 일별 종가",
           "- 미국 10년물: Yahoo ^TNX 확정 종가 · 원/달러: 네이버 원/달러 종가"]
    if views:
        src += ["", _table(["id", "측", "발행처", "제목", "URL", "게시일", "발췌"],
                           [[v["id"], SIDES[v["side"]], v["publisher"], v["title"], v["url"], str(v["published"]),
                             v["excerpt"].replace("|", "/")] for v in views.values()])]
    return title, "\n".join(lines), "\n".join(src)


def _adjust(F: Facts, q: Quarter, holdings: dict) -> tuple[str, str]:
    """분기 점검 리밸런싱은 다음 공통 거래일 종가로 실행된다. 여기서는 분기말 평가액으로 거래 크기를 어림한다."""
    lines = []
    for p in PROFILES:
        s, n = q.port(p), p.value
        values = {h: w["value_krw"] for h, w in s["weights"].items()}
        frozen = {h for h in values if not holdings[h].sellable}  # 개인투자용 국채는 팔지 않는다(engine._rebalance와 같은 목표)
        goal = rebalance_targets(values, {h: w["target_pct"] for h, w in s["weights"].items()}, frozen)
        trade = {h: goal[h] - values[h] for h in values}
        sell, buy = min(trade, key=trade.get), max(trade, key=trade.get)
        if trade[buy] < 1 and trade[sell] > -1:
            lines.append(f"- **{LABEL[p]}.** 이미 목표 비중이라 되돌릴 거래가 없다.")
            continue
        basis = "엔진 리밸런싱 목표 금액 − 분기말 행 평가액(실행일 가격 전 추정)"
        names = {h: holdings[h].name for h in values}
        lines.append(f"- **{LABEL[p]}.** 가장 많이 파는 행은 {names[sell]}"
                     f"({F.won(f'{n}.rebal_sell.{sell}', f'{LABEL[p]} 분기 점검 매도 추정 {names[sell]}', -trade[sell], basis, verdict='⚠️')}), "
                     f"가장 많이 사는 행은 {names[buy]}({F.won(f'{n}.rebal_buy.{buy}', f'{LABEL[p]} 분기 점검 매수 추정 {names[buy]}', trade[buy], basis, verdict='⚠️')})이다(추정).")
    pend = sorted({(pr["executes_on"], pr["reason"]) for p in PROFILES for pr in q.port(p)["pending_rebalances"]})
    when = ", ".join(f"{_md(_iso(d))} {REASON_LABEL[r]}" for d, r in pend)
    head = (f"{when} 리밸런싱을 그날 종가로 실행한다. 목표 비중으로 되돌리는 거래를 분기말 평가액으로 어림하면:"
            if pend else "판정된 리밸런싱은 없다. 분기말 기준 목표 비중과의 차이를 어림하면:")
    lines.append("- 배분표와 규칙은 바꾸지 않는다. 이탈 발생으로 실행하는 것이지, 상승이나 하락을 예상해서 실행하는 것이 아니다.")
    return ("배분은 그대로, 목표 비중으로 되돌린다", "\n".join([head, "", *lines]))


def _appendix(F: Facts, q: Quarter, names: dict) -> dict[str, str]:
    v = {}
    head = ["월", *(LABEL[p] for p in PROFILES), "S&P 500 원화 환산", "원/달러"]
    rows = []
    for s in q.snaps:
        mo = s["month"]
        rows.append([mo, *(F.pct(f"{p.value}.month.{mo}", f"{LABEL[p]} {mo} 월간 수익률(원화)", s["portfolios"][f"{q.age}-{p.value}"]["returns"]["month"]["krw"], "일별 TWR 연결")
                           for p in PROFILES),
                     F.pct(f"bench.sp500_krw.month.{mo}", f"S&P 500 원화 환산 {mo} 월간", s["benchmarks"]["bench-sp500-krw"]["month"], "같은 엔진, VOO 100%"),
                     F.pct(f"fx.{mo}", f"{mo} 원/달러 월간 변화", s["markets"]["fx"]["change"], "월말 ÷ 전월말 − 1")])
    cum = [["시작일부터(원화)", *(F.pct(f"{p.value}.return_cum_krw", f"{LABEL[p]} 누적 수익률(원화)", q.port(p)["returns"]["cumulative"]["krw"], "시작일부터 일별 TWR 연결") for p in PROFILES), "", ""],
           ["시작일부터(달러)", *(F.pct(f"{p.value}.return_cum_usd", f"{LABEL[p]} 누적 수익률(달러)", q.port(p)["returns"]["cumulative"]["usd"], "시작일부터 달러 TWR") for p in PROFILES), "", ""],
           ["누적 불입", *(F.won(f"{p.value}.contributed", f"{LABEL[p]} 누적 불입", q.port(p)["contributed_krw"], "시작금액 + 월 불입 합") for p in PROFILES), "", ""]]
    v["APPX_MONTHS"] = _table(head, rows + cum)
    pnl = {p: q.pnl(p) for p in PROFILES}
    extra = {"cash_krw": "대기 분배금(원화)", "cash_usd": "대기 분배금(달러, 환율 변화)", "fees_taxes": "비용·세금"}
    keys = [h for h in names if any(h in pnl[p] for p in PROFILES)] + [k for k in extra if any(k in pnl[p] for p in PROFILES)]
    arows = []
    for h in keys:
        label = names.get(h, extra.get(h, h))
        arows.append([label, *("-" if pnl[p].get(h) is None else
                               F.won(f"{p.value}.q_pnl.{h}", f"{LABEL[p]} {label} 분기 손익", pnl[p][h], "월별 행 손익 합", signed=True) for p in PROFILES)])
    v["APPX_PNL"] = _table(["행", *(LABEL[p] for p in PROFILES)], arows)
    drift = []
    for h in names:
        if not any(h in q.port(p)["weights"] for p in PROFILES):
            continue
        cells = [names[h]]
        for p in PROFILES:
            w = q.port(p)["weights"].get(h)
            cells.append("없음" if w is None else
                         F.pct(f"{p.value}.target.{h}", f"{LABEL[p]} {names[h]} 목표 비중", w["target_pct"] / 100, "배분표", signed=False, digits=1)
                         + " → " + F.pct(f"{p.value}.actual.{h}", f"{LABEL[p]} {names[h]} 분기말 비중", w["actual_pct"] / 100, "분기말 평가액 ÷ 총 평가액", signed=False, digits=1))
        drift.append(cells)
    log = [[LABEL[p], r["decided"], r["date"], REASON_LABEL[r["reason"]]]
           for s in q.snaps for p in PROFILES for r in s["portfolios"][f"{q.age}-{p.value}"]["month_events"]["rebalances"]]
    v["APPX_WEIGHTS"] = (_table(["행", *(f"{LABEL[p]} 목표 → 분기말" for p in PROFILES)], drift) + "\n\n분기 중 리밸런싱 실행:\n\n"
                         + (_table(["성향", "판정일", "실행일", "사유"], log) if log else "없음"))
    rrows = []
    for p in PROFILES:
        rk = q.port(p)["risk"]

        def cell(name, lbl, x, basis, signed=False, num=False):
            if x is None:
                return "표본 부족"
            return F._add(name, lbl, round(x, 2), "배", f"{x:.2f}", basis) if num else F.pct(name, lbl, x, basis, signed=signed)
        rrows.append([LABEL[p], cell(f"{p.value}.vol", f"{LABEL[p]} 변동성(연율)", rk["volatility"], "일별 수익률 표준편차 × √252"),
                      cell(f"{p.value}.mdd", f"{LABEL[p]} 최대낙폭", rk["max_drawdown"], "수익률 지수 고점 대비", signed=True),
                      cell(f"{p.value}.sharpe", f"{LABEL[p]} 샤프지수", rk["sharpe"], "원화 기준선 대비 초과수익 ÷ 변동성", num=True),
                      cell(f"{p.value}.beta", f"{LABEL[p]} 베타", rk["beta"], "주간 수익률, S&P 500 원화 환산 대비", num=True)])
    v["APPX_RISK"] = _table(["성향", "변동성(연율)", "최대낙폭", "샤프지수", "베타"], rrows)
    return v


def _sensitivity(F: Facts, q: Quarter, assumptions: dict) -> str:
    cost = assumptions["costs"]["scenarios"]
    rows = []
    for p in PROFILES:
        sens = q.port(p)["sensitivity"]
        rows.append([LABEL[p],
                     F.won(f"{p.value}.sens.contribution_low.value", f"{LABEL[p]} 월 불입 저 평가액", sens["contribution_low"]["value_krw"], "같은 엔진, 불입만 변경"),
                     F.won(f"{p.value}.sens.contribution_high.value", f"{LABEL[p]} 월 불입 고 평가액", sens["contribution_high"]["value_krw"], "같은 엔진, 불입만 변경"),
                     F.pct(f"{p.value}.sens.costs_low.twr", f"{LABEL[p]} 비용 {cost['low']['label']} 누적 수익률", sens["costs_low"]["twr_cumulative"], "같은 엔진, 비용률만 변경"),
                     F.pct(f"{p.value}.sens.costs_high.twr", f"{LABEL[p]} 비용 {cost['high']['label']} 누적 수익률", sens["costs_high"]["twr_cumulative"], "같은 엔진, 비용률만 변경")])
    return ("한 가지만 바꾸고 나머지는 그대로 같은 엔진으로 다시 계산했다.\n\n"
            + _table(["성향", "월 불입 저 평가액", "월 불입 고 평가액", f"비용 {cost['low']['label']} 누적", f"비용 {cost['high']['label']} 누적"], rows))


def build(snaps: list[dict], age: str, assumptions: dict | None = None, holdings=None, checks: list[dict] | None = None,
          research: dict | None = None, rates: dict | None = None) -> tuple[str, list[Fact]]:
    """snaps는 시작 월부터 분기 점검월까지(월 순서)."""
    assumptions = assumptions or load_assumptions()
    holdings = holdings or load_holdings()
    snap = snaps[-1]
    if not snap["complete"]:
        raise ReportError(f"{snap['month']} 스냅샷이 아직 완결되지 않았다(월말 종가 미확정)")
    if not is_review(snap):
        raise ReportError(f"{snap['month']}은 분기 점검월이 아니다")
    y, m = (int(x) for x in snap["month"].split("-"))
    live = snap.get("live", True)
    q = Quarter(snaps, age)
    as_of = q.port(Profile.MODERATE)["as_of"]
    F = Facts(f"art.age{age[:2]}", as_of)
    names = {hid: h.name for hid, h in holdings.items()}
    start = _iso(snap["start"])
    v: dict[str, str] = {"AGE_LABEL": AGE_LABEL[age], "YEAR": str(y), "MONTH": str(m), "QUARTER": q.span}
    issued = dt.date(y + (m == 12), m % 12 + 1, 2)
    v["ISSUED"] = f"{issued.year}년 {_md(issued)}" if live else "백테스트 소급 작성"
    v["AS_OF"] = F.date("as_of", "평가 기준일(확정 종가)", as_of, "분기 점검월 마지막 거래일")
    v["PERIOD"] = f"{start.year}년 {_md(start)} ~ {y}년 {_md(_iso(as_of))}" + ("" if live else " (백테스트)")
    v["BACKTEST_NOTE"] = ("" if live else "> 백테스트다. 2026년 11월 26일에 공개된 시리즈 배분안을 과거에 같은 규칙으로 적용한 가상 결과다. "
                          "당시 이 배분을 알고 운용할 수는 없었다.")

    v["S2_TITLE"], v["S2_BODY"] = _scorecard(F, q)
    v["S3_TITLE"], v["S3_BODY"] = _fx_scene(F, q)
    kind, headline, claim, question = _lead(F, q, snaps)
    v["MESSAGE"] = claim
    v["S1_TITLE"] = question
    v["S1_BODY"] = f"**{headline}.**\n\n{claim}"
    v["S4_TITLE"], v["S4_BODY"] = _drivers(F, q, names)
    spans = charts.periods(snap["start"][:7], snap["month"])
    chart = {k: "\n\n".join(f"![{charts.alt(k, AGE_LABEL[age], p)}]({stem(age, snap['month'])}-{k}{p.suffix}.svg)" for p in spans)
             for k in charts.KINDS}
    v["S5_TITLE"], v["S5_BODY"] = _balance(F, q, snap, chart["composition"])
    v["S6_TITLE"], v["S6_BODY"], v["APPX_RULES"] = _rules(F, q, snap)
    v["S7_TITLE"], v["S7_BODY"], v["SOURCES"] = _outlook(F, q, research, rates or {}, assumptions, live)
    v["S8_TITLE"], v["S8_BODY"] = _adjust(F, q, holdings)
    nxt = _next_review(y, m, assumptions)
    fxc = assumptions["fx"]
    v["S9_TITLE"] = f"다음 판단일은 {nxt.year}년 {_md(nxt)}"
    v["S9_BODY"] = "\n".join(["**그림.** `watch-board-wide`", "",
                              f"- **{F.date('next_review', '다음 분기 점검 평가일(월말)', nxt.isoformat(), '분기 점검월 2·5·8·11월 말')}.** 다음 분기 점검.",
                              "- **매일.** 모든 행의 5/25 밴드 이탈.",
                              *([f"- **조건.** 원/달러 {fxc['trigger_low']:,}원 하회 또는 {fxc['trigger_high']:,}원 상회면 분기 점검 전이라도 배분 전제를 다시 본다."] if live else [])])
    v["VALUE_CHART"] = chart["value"]
    v["SCENE_MAP"] = "\n".join(f"{i}. {v[f'S{i}_TITLE']}" for i in range(1, 10)) + "\n10. 면책"
    v["EXEC_SUMMARY"] = "\n".join([f"- **{headline}.** {claim}", f"- **{v['S2_TITLE']}.**", f"- **{v['S5_TITLE']}.**",
                                   f"- **{v['S6_TITLE']}.**", f"- **{v['S8_TITLE']}.**"])
    v.update(_appendix(F, q, names))
    v["SENSITIVITY_TABLE"] = _sensitivity(F, q, assumptions)
    ports = {p: q.port(p) for p in PROFILES}
    v["ASSUMPTIONS"] = _assumptions(F, age, assumptions["ages"][age], snap["scenario"], assumptions, snap, ports, LABEL, holdings, y)
    rows_chk = checks if checks is not None else [c for mo in q.months for c in _data_checks(int(mo[:4]), int(mo[5:]))]
    v["DATA_CHECKS"] = ("분기 데이터 점검 경고:\n\n" + _table(
        ["날짜", "심볼", "내용", "세부"], [[c["date"], c["symbol"], CHECK_LABEL.get(c["kind"], c["kind"]), c["detail"]] for c in rows_chk])
        if rows_chk else "분기 데이터 점검 경고는 없다.")
    v["FACTS_TABLE"] = F.table()
    text = render((TEMPLATES / "age-portfolio-quarterly-template.md").read_text(encoding="utf-8"), v)
    guards.check(text, age)
    return text, list(F.rows.values())


def outputs(path: Path) -> list[Path]:
    """리포트 하나가 게시하는 파일: 본문, 사실 목록, 본문이 링크하는 차트 SVG와 그 PNG."""
    svgs = re.findall(r"!\[[^\]]*\]\(([^)]+\.svg)\)", path.read_text(encoding="utf-8"))
    return [path, path.with_suffix(".facts.json"),
            *(path.with_name(n).with_suffix(ext) for n in svgs for ext in (".svg", ".png"))]


def write(month: str, source: str = "live", out_dir: Path = REPORTS, snap_dir: Path | None = None) -> list[Path]:
    """분기 점검월이 아니면 아무것도 쓰지 않는다."""
    snap_dir = snap_dir or ROOT / "out" / source / "snapshots"
    last = json.loads((snap_dir / f"{month}.json").read_text(encoding="utf-8"))
    if not is_review(last):
        return []
    try:
        snaps = charts.load(snap_dir, last["start"][:7], month)
    except charts.ChartError as e:
        raise ReportError(str(e)) from e
    assumptions, holdings = load_assumptions(), load_holdings()
    cache = market.Cache()
    rates = {code: cache.read("rates", code) for code in (market.KR3Y, *market.POLICY_RATES)} | {"fx": cache.read("prices", market.FX)}
    from paper.monthly import load_research

    research = load_research(month)
    built = {age: build(snaps, age, assumptions, holdings, research=research, rates=rates) for age in AGES}
    series = charts.series(snaps)
    out = out_dir / month[:4]
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for age, (text, facts) in built.items():
        svgs = charts.render(series[age], AGE_LABEL[age])
        for svg in svgs.values():
            guards.check(svg, age)
        path = out / f"{stem(age, month)}.md"
        path.write_text(text, encoding="utf-8")
        path.with_suffix(".facts.json").write_text(json.dumps([asdict(f) for f in facts], ensure_ascii=False, indent=1), encoding="utf-8")
        for kind, svg in svgs.items():
            svg_path = out / f"{stem(age, month)}-{kind}.svg"
            svg_path.write_text(svg, encoding="utf-8")
            charts.png(svg_path, svg_path.with_suffix(".png"))
        paths.append(path)
    return paths
