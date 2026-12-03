"""그달 이야기 후보(beat)를 만들고 가장 의외인 것을 고른다.

후보마다 크기(size)를 재고, 같은 종류의 지난달 크기들의 중앙값으로 나눠 놀라움(salience)을 매긴다.
지난 이력이 3개월보다 짧으면 종류별 기준값(BASE)으로 나눈다. 같은 스냅샷이면 같은 순서가 나온다.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Callable

from paper.facts import AGE_LABEL, Facts, _j, _table
from paper.model import AGES, Profile

PROFILES = (Profile.CONSERVATIVE, Profile.MODERATE, Profile.AGGRESSIVE)
LONG_INDICES = {"^GSPC": "S&P 500", "^IXIC": "나스닥 종합", "^KS11": "KOSPI"}
INDEX_HOLDING = {"^GSPC": "us_large", "^IXIC": "us_growth", "^KS11": "kr_equity"}
POLICY_DEFAULT, POLICY_MONTHLY = "daily_5_25_plus_quarterly", "monthly_flat_5"


def pid(age: str, p: Profile) -> str:
    return f"{age}-{p.value}"


def fkey(age: str, p: Profile) -> str:
    return f"age{age[:2]}.{p.value}"


def who(age: str, p: Profile) -> str:
    return f"{AGE_LABEL[age]} {p.label}안"


def _ports(snap: dict):
    return [(age, p, snap["portfolios"][pid(age, p)]) for age in AGES for p in PROFILES]


@dataclass(frozen=True)
class Beat:
    kind: str
    size: float
    salience: float
    headline: str  # 결론형 장면 제목
    claim: str  # 반론이 가능한 주장 한 문장
    question: str  # 훅의 질문
    label: str  # 장면 라벨(eyebrow)
    picture: str  # ystudio 레이아웃 이름(principle show-dont-tabulate)
    body: str  # 그림 데이터 표(7행 이하)와 서술 근거


# ---- 크기: 스냅샷 하나에서 그 종류의 크기. 해당 없으면 None ----

def _fx_mean(snap):
    xs = [100 * (s["attribution_month"]["fx"] + s["attribution_month"]["cross"]) for _, _, s in _ports(snap)]
    return sum(xs) / len(xs)


def _fx_same_way(prev, snap) -> bool:
    """환율 몫이 지난달과 같은 방향인가. 이어지는 환율 추세는 반복이 아니라 커지는 이야기라 할인하지 않는다."""
    return _fx_mean(prev) * _fx_mean(snap) > 0


def fx_streak(snaps) -> tuple[int, float]:
    """이번 달까지 원/달러가 같은 방향으로 움직인 달 수와 그 기간 누적 변화(비율)."""
    sign = lambda x: (x > 0) - (x < 0)  # noqa: E731
    way = sign(snaps[-1]["markets"]["fx"]["change"])
    n, growth = 0, 1.0
    for s in reversed(snaps):
        c = s["markets"]["fx"]["change"]
        if not way or sign(c) != way:
            break
        n, growth = n + 1, growth * (1 + c)
    return n, growth - 1


def m_fx_drag(snap):
    return abs(_fx_mean(snap))


def _exposure(snap, holding: str) -> float:
    """15개 계좌의 그 행 평균 비중(비율, 월말). 편입하지 않은 계좌는 0."""
    return sum(s["weights"].get(holding, {}).get("actual_pct", 0.0) for _, _, s in _ports(snap)) / 1500


def _index_impacts(snap) -> dict[str, float]:
    """지수별 계좌 영향(%p) = 지수 월간 변화 × 그 지수를 따르는 행의 평균 비중. 환율을 뺀 현지 가격 영향의 근사다.
    지수 변화 자체(%)를 크기로 쓰면 계좌에 조금만 담긴 지수의 큰 움직임이 계좌 기여(%p)로 잰 환율 몫을 이긴다."""
    idx = snap["markets"].get("indices", {})
    return {s: 100 * idx[s]["change"] * _exposure(snap, INDEX_HOLDING[s]) for s in LONG_INDICES if s in idx}


def m_index_shock(snap):
    xs = [abs(v) for v in _index_impacts(snap).values()]
    return max(xs) if xs else None


def m_drawdown(snap):
    xs = [-100 * s["drawdown"]["current"] for _, _, s in _ports(snap) if s.get("drawdown")]
    return max(xs) if xs else None


def m_bench_gap(snap):
    sp = snap["benchmarks"]["bench-sp500-krw"]["month"]
    return abs(100 * statistics.median(s["returns"]["month"]["krw"] - sp for _, _, s in _ports(snap)))


def m_profile_spread(snap):
    d = [snap["portfolios"][pid(a, Profile.AGGRESSIVE)]["returns"]["month"]["krw"]
         - snap["portfolios"][pid(a, Profile.CONSERVATIVE)]["returns"]["month"]["krw"] for a in AGES]
    return abs(100 * sum(d) / len(d))


def m_age_contrast(snap):
    xs = [snap["portfolios"][pid(a, Profile.MODERATE)]["returns"]["month"]["krw"] for a in AGES]
    return 100 * (max(xs) - min(xs))


def m_rebalance(snap):
    sold = sum(x["krw"] for _, _, s in _ports(snap) for x in s["month_events"]["sells"])
    total = sum(s["value_krw"] for _, _, s in _ports(snap))
    return 100 * sold / total if sold else None


def _gain_flips(snap, prev):
    if prev is None:
        return []
    return [(a, p) for a, p, s in _ports(snap)
            if (s["gain_krw"] < 0) != (prev["portfolios"][pid(a, p)]["gain_krw"] < 0)]


def _rule_gaps(snap):
    pc = snap.get("policy_comparison")
    if not pc:
        return {}
    out = {}
    for a, p, _ in _ports(snap):
        row = pc.get(pid(a, p)) or {}
        if row.get(POLICY_DEFAULT) and row.get(POLICY_MONTHLY):
            out[(a, p)] = 100 * (row[POLICY_DEFAULT]["net_twr"] - row[POLICY_MONTHLY]["net_twr"])
    return out


def m_rule_compare(snap):
    gaps = _rule_gaps(snap)
    return max(abs(g) for g in gaps.values()) if gaps and any(gaps.values()) else None


# ---- 장면: 그달의 사실을 Facts로 등록하고 Beat를 만든다 ----

def b_fx_drag(F: Facts, snaps, ctx) -> dict:
    snap = snaps[-1]
    fx = snap["markets"]["fx"]
    mean = _fx_mean(snap)
    rets = [100 * s["returns"]["month"]["krw"] for _, _, s in _ports(snap)]
    mean_ret = sum(rets) / len(rets)
    a, p, s = max(_ports(snap), key=lambda t: abs(t[2]["attribution_month"]["fx"] + t[2]["attribution_month"]["cross"]))
    k, w = fkey(a, p), who(a, p)
    at = s["attribution_month"]
    m_d = F.pp("story.fx.mean", "환율 몫 + 교차항 평균(15개 계좌)", mean, "계좌별 attr_fx + attr_cross 평균")
    chg = F.pct("fx_change", "원/달러 월간 변화율", fx["change"], "월말 ÷ 전월말 − 1")
    rows = [["현지 가격 몫", F.pp(f"{k}.attr_local", f"{w} 현지 가격 몫", 100 * at["local"], "일별 기여 연결, 환율 고정")],
            ["환율 몫", F.pp(f"{k}.attr_fx", f"{w} 환율 몫", 100 * at["fx"], "보유 단위 × 전일 가격 × 환율 변화")],
            ["교차항", F.pp(f"{k}.attr_cross", f"{w} 교차항", 100 * at["cross"], "가격 변화 × 환율 변화")],
            ["원화 수익률", F.pct(f"{k}.return_month_krw", f"{w} 이번 달 수익률(원화)", s["returns"]["month"]["krw"], "일별 TWR 연결")]]
    cum_k = F.pct(f"{k}.return_cum_krw", f"{w} 누적 수익률(원화)", s["returns"]["cumulative"]["krw"], "시작일부터 일별 TWR 연결")
    cum_u = F.pct(f"{k}.return_cum_usd", f"{w} 누적 수익률(달러)", s["returns"]["cumulative"]["usd"], "시작일부터 달러 TWR")
    if mean_ret and mean * mean_ret > 0 and abs(mean) > abs(mean_ret):
        r_d = F.pct("story.ret.mean", "이번 달 원화 수익률 평균(15개 계좌)", mean_ret / 100, "계좌별 이번 달 원화 수익률 평균")
        l_d = F.pp("story.local.mean", "현지 가격 몫 평균(15개 계좌)", mean_ret - mean, "원화 수익률 평균 − 환율 몫 평균")
        claim = (f"주가만 보면 15개 계좌는 평균 {l_d}였다. 그런데 환율 몫 {_j(m_d, '이/가')} 더해져 원화 수익률은 평균 {_j(r_d, '이/가')} 됐다.")
    elif mean_ret and mean * mean_ret > 0 and abs(mean) >= 0.3 * abs(mean_ret):
        share = F.pct("story.fx.share", "평균 수익률 중 환율 몫 비중", mean / mean_ret, "환율 몫 평균 ÷ 수익률 평균", signed=False, digits=0)
        claim = f"이번 달 {'손실' if mean_ret < 0 else '수익'}의 {share}는 주가가 아니라 환율에서 나왔다."
    else:
        claim = f"원/달러가 {chg} 움직이면서 15개 계좌 수익률이 평균 {m_d} 바뀌었다."
    headline = f"원/달러 {chg}, 환율이 15개 계좌 수익률을 평균 {m_d} 바꿨다"
    streak, cum = fx_streak(snaps)
    if streak >= 2:
        way = "하락" if cum < 0 else "상승"
        cum_d = F.pct("fx_change_streak", f"원/달러 {streak}개월 누적 변화율", cum, f"최근 {streak}개 월말 변화율의 곱 − 1")
        headline = f"원/달러 {streak}개월 연속 {way}(누적 {cum_d}), 이번 달 환율 몫은 평균 {m_d}"
        claim = f"원/달러가 {streak}개월째 같은 방향으로 움직여 누적 {_j(cum_d, '이다/다')}. " + claim
    return dict(
        headline=headline,
        claim=claim, question="내 계좌 손익에서 환율 몫은 얼마일까요?", label="환율 효과", 
        body="\n".join([f"환율 영향이 가장 컸던 {w}의 이번 달 원화 수익률을 나눴다(합이 원화 수익률).", "",
                        _table(["구성", w], rows), "",
                        f"- 같은 계좌의 누적 수익률은 원화 {cum_k}, 달러 {_j(cum_u, '이다/다')}. 둘의 차이가 시작일부터 환율이 한 일이다."]))


def b_index_shock(F: Facts, snaps, ctx) -> dict:
    snap = snaps[-1]
    idx = snap["markets"]["indices"]
    names = ctx["names"]
    impacts = _index_impacts(snap)
    big = max(impacts, key=lambda s: abs(impacts[s]))
    rows = [[LONG_INDICES[s], F.pct(f"mkt.{s.lstrip('^').lower()}.change", f"{LONG_INDICES[s]} 월간 변화", idx[s]["change"],
                                    f"Yahoo {s} 월말 ÷ 전월말 − 1")] for s in LONG_INDICES if s in idx]
    moves = {h: x for h, x in snap["markets"].items() if h in names}
    for h in sorted(moves, key=lambda h: -abs(moves[h]["change"]))[:4]:
        rows.append([names[h], F.pct(f"move.{h}", f"{names[h]} 월간 현지 종가 변화", moves[h]["change"],
                                     f"{moves[h]['ticker']} 월말 ÷ 전월말 종가 − 1(분배 제외)")])
    avg: dict[str, float] = {}
    for _, _, x in _ports(snap):
        for h, c in x["attribution_month"]["by_holding"].items():
            if h in names:
                avg[h] = avg.get(h, 0.0) + 100 * c / 15
    big_d = F.get(f"mkt.{big.lstrip('^').lower()}.change")
    own = INDEX_HOLDING[big]
    own_d = F.pp(f"story.contrib_avg.{own}", f"{names[own]} 기여 평균(15개 계좌)", avg.get(own, 0.0), "계좌별 행 기여 합 ÷ 15")
    top = max(avg, key=lambda h: abs(avg[h]))
    if top == own:
        tail = f"15개 계좌에서도 {_j(names[own], '이/가')} 가장 크게 기여했다. 평균 기여는 {_j(own_d, '이다/다')}."
    else:
        top_d = F.pp(f"story.contrib_avg.{top}", f"{names[top]} 기여 평균(15개 계좌)", avg[top], "계좌별 행 기여 합 ÷ 15")
        tail = (f"그런데 15개 계좌에서 {names[own]}의 평균 기여는 {own_d}에 그쳤다. "
                f"계좌를 가장 크게 움직인 행은 평균 기여 {top_d}인 {_j(names[top], '이다/다')}.")
    return dict(
        headline=f"{_j(LONG_INDICES[big], '이/가')} 한 달 {big_d} 움직였다",
        claim=f"{_j(LONG_INDICES[big], '이/가')} 한 달 {big_d} 움직였다. {tail}",
        question=f"{_j(LONG_INDICES[big], '이/가')} 크게 움직인 달, 15개 계좌는 얼마나 따라 움직였을까요?", label="시장 충격",
        body="\n".join(["지수와 편입 ETF의 한 달 변화(현지 통화, 분배 제외):", "", _table(["구분", "월간 변화"], rows), "",
                        "- 행 기여는 15개 계좌의 이번 달 기여 평균이다. 그 행을 편입하지 않은 계좌는 0으로 넣었다."]))


def b_drawdown(F: Facts, snaps, ctx) -> dict:
    snap = snaps[-1]
    a, p, s = min(_ports(snap), key=lambda t: t[2]["drawdown"]["current"])
    k, w = fkey(a, p), who(a, p)
    dd = s["drawdown"]
    rows = []
    for age in AGES:
        cells = [AGE_LABEL[age]]
        for pp in (Profile.CONSERVATIVE, Profile.AGGRESSIVE):
            x = snap["portfolios"][pid(age, pp)]["drawdown"]["current"]
            cells.append(F.pct(f"{fkey(age, pp)}.dd_now", f"{who(age, pp)} 고점 대비 현재 낙폭", x, "수익률 지수 고점 대비 월말"))
        rows.append(cells)
    at_peak = sum(1 for _, _, x in _ports(snap) if x["drawdown"]["current"] > -1e-9)
    depth = F.pct(f"{k}.dd_depth", f"{w} 고점 대비 낙폭 크기", -dd["current"], "수익률 지수 고점 대비 월말, 부호 뺌", signed=False)
    won = F.won(f"{k}.dd_won", f"{w} 고점 대비 원화 환산 감소액", -dd["won"], "평가액 ÷ (1 + 낙폭) − 월말 평가액")
    peak = F.date(f"{k}.dd_peak", f"{w} 수익률 지수 고점일", dd["peak_date"], "일별 수익률 지수 최고일")
    n = F.count("story.at_peak", "월말에 고점인 계좌 수", at_peak, "수익률 지수가 최고치인 계좌", "개")
    return dict(
        headline=f"{_j(w, '은/는')} 고점보다 {depth} 낮은 곳에 있다",
        claim=f"{_j(w, '은/는')} {peak} 고점보다 {depth} 낮다. 지금 평가액으로 치면 약 {_j(won, '이/가')} 줄어든 셈이다. 15개 계좌 중 고점에 있는 계좌는 {_j(n, '이다/다')}.",
        question="고점에서 내려온 계좌, 원화로는 얼마나 줄었을까요?", label="고점 대비", 
        body="\n".join(["연령별 보수안과 공격안의 월말 고점 대비 낙폭(수익률 지수 기준, 불입 효과 제외):", "",
                        _table(["연령", "보수안", "공격안"], rows), "",
                        "- 원화 환산 손실은 지금 평가액을 고점 지수 수준으로 되돌렸을 때와의 차이다. 불입금은 빼고 잰다."]))


def b_bench_gap(F: Facts, snaps, ctx) -> dict:
    snap = snaps[-1]
    b = snap["benchmarks"]
    sp = F.pct("bench.sp500_krw.month", "S&P 500 원화 환산 이번 달", b["bench-sp500-krw"]["month"], "같은 엔진, VOO 100%")
    kr = F.pct("bench.kr_baseline.month", "원화 기준선 이번 달", b["bench-kr-baseline"]["month"], "같은 엔진, 개인투자용 국채 100%")
    above = sum(s["returns"]["month"]["krw"] > b["bench-sp500-krw"]["month"] for _, _, s in _ports(snap))
    above_kr = sum(s["returns"]["month"]["krw"] > b["bench-kr-baseline"]["month"] for _, _, s in _ports(snap))
    n = F.count("story.above_sp", "S&P 500 원화 환산보다 나은 계좌 수", above, "15개 계좌 이번 달 수익률 비교", "개")
    n_kr = F.count("story.above_kr", "원화 기준선보다 나은 계좌 수", above_kr, "15개 계좌 이번 달 수익률 비교", "개")
    rows = [[f"{AGE_LABEL[a]} 중립안", F.pct(f"{fkey(a, Profile.MODERATE)}.return_month_krw", f"{who(a, Profile.MODERATE)} 이번 달 수익률(원화)",
                                          snap["portfolios"][pid(a, Profile.MODERATE)]["returns"]["month"]["krw"], "일별 TWR 연결")] for a in AGES]
    rows += [["S&P 500 원화 환산", sp], ["원화 기준선(개인투자용 국채)", kr]]
    verdict = (" 모두 나았다" if above == 15 else " 모두 못했다" if above == 0 else f" 중 {n}가 나았다")
    return dict(
        headline=f"15개 계좌 중 {n}가 S&P 500 원화 환산({sp})보다 나았다",
        claim=f"S&P 500 하나만 산 경우({sp})와 비교하면 분산한 15개 계좌{verdict}. 원화 기준선({kr})보다 나은 계좌는 {_j(n_kr, '이다/다')}.",
        question="S&P 500 하나만 샀다면 더 나았을까요?", label="기준선", 
        body="\n".join(["연령별 중립안과 두 기준선(같은 엔진, 같은 날 시작)의 이번 달 원화 수익률:", "",
                        _table(["구분", "이번 달(원화)"], rows), "",
                        "- S&P 500 원화 환산은 VOO 100%에 분배금을 원천징수 후 재투자한 값이다. 원화 기준선은 개인투자용 국채 10년 100%다."]))


def b_profile_spread(F: Facts, snaps, ctx) -> dict:
    snap = snaps[-1]
    rows, diffs = [], []
    for a in AGES:
        c = snap["portfolios"][pid(a, Profile.CONSERVATIVE)]["returns"]["month"]["krw"]
        g = snap["portfolios"][pid(a, Profile.AGGRESSIVE)]["returns"]["month"]["krw"]
        diffs.append(100 * (g - c))
        rows.append([AGE_LABEL[a],
                     F.pct(f"{fkey(a, Profile.CONSERVATIVE)}.return_month_krw", f"{who(a, Profile.CONSERVATIVE)} 이번 달 수익률(원화)", c, "일별 TWR 연결"),
                     F.pct(f"{fkey(a, Profile.AGGRESSIVE)}.return_month_krw", f"{who(a, Profile.AGGRESSIVE)} 이번 달 수익률(원화)", g, "일별 TWR 연결"),
                     F.pp(f"age{a[:2]}.spread", f"{AGE_LABEL[a]} 공격안 − 보수안", 100 * (g - c), "이번 달 원화 수익률 차이")])
    mean = F.pp("story.spread.mean", "공격안 − 보수안 평균(5개 연령)", sum(diffs) / 5, "연령별 차이 평균")
    better = "공격안" if sum(diffs) > 0 else "보수안"
    same = sum((d > 0) == (sum(diffs) > 0) for d in diffs)
    where = "5개 연령 모두" if same == 5 else f"5개 연령 중 {same}곳에서"
    return dict(
        headline=f"이번 달은 {_j(better, '이/가')} 앞섰다, 성향 차이 평균 {mean}",
        claim=f"같은 연령에서 성향만 바꿨을 때 이번 달 수익률은 평균 {mean} 갈렸다. {where} {_j(better, '이/가')} 앞섰다.",
        question="같은 나이, 성향만 다르면 얼마나 갈릴까요?", label="성향 차이", 
        body="\n".join(["연령별 보수안과 공격안의 이번 달 원화 수익률:", "", _table(["연령", "보수안", "공격안", "차이"], rows)]))


def b_age_contrast(F: Facts, snaps, ctx) -> dict:
    snap = snaps[-1]
    r = {a: snap["portfolios"][pid(a, Profile.MODERATE)]["returns"]["month"]["krw"] for a in AGES}
    hi, lo = max(r, key=r.get), min(r, key=r.get)
    rows = [[f"{AGE_LABEL[a]} 중립안", F.pct(f"{fkey(a, Profile.MODERATE)}.return_month_krw", f"{who(a, Profile.MODERATE)} 이번 달 수익률(원화)",
                                          r[a], "일별 TWR 연결")] for a in AGES]
    gap = F.pp("story.age_gap", "연령별 중립안 이번 달 수익률 최고 − 최저", 100 * (r[hi] - r[lo]), "5개 연령 중립안 비교", signed=False)
    return dict(
        headline=f"같은 중립안도 연령에 따라 {gap} 갈렸다",
        claim=f"같은 중립안이라도 {who(hi, Profile.MODERATE)} {F.get(f'{fkey(hi, Profile.MODERATE)}.return_month_krw')}, {who(lo, Profile.MODERATE)} {F.get(f'{fkey(lo, Profile.MODERATE)}.return_month_krw')}로 갈렸다. 차이는 연령별 배분표의 비중에서 나온다.",
        question="같은 '중립'인데 왜 연령마다 다를까요?", label="연령 차이", 
        body="\n".join(["연령별 중립안의 이번 달 원화 수익률:", "", _table(["계좌", "이번 달(원화)"], rows)]))


def b_milestone(F: Facts, snaps, ctx) -> dict:
    snap, prev = snaps[-1], snaps[-2]
    flips = _gain_flips(snap, prev)
    rows = []
    for a, p in flips[:6]:
        s, ps = snap["portfolios"][pid(a, p)], prev["portfolios"][pid(a, p)]
        rows.append([who(a, p), F.won(f"{fkey(a, p)}.gain_prev", f"{who(a, p)} 전월말 원금 대비 손익", ps["gain_krw"], "전월말 평가액 − 누적 불입", signed=True),
                     F.won(f"{fkey(a, p)}.gain", f"{who(a, p)} 원금 대비 손익", s["gain_krw"], "평가액 − 누적 불입", signed=True)])
    down = sum(snap["portfolios"][pid(a, p)]["gain_krw"] < 0 for a, p in flips)
    up = len(flips) - down
    nd = F.count("story.flips_down", "원금 아래로 내려간 계좌 수", down, "원금 대비 손익이 양에서 음으로", "개")
    nu = F.count("story.flips_up", "원금 위로 올라선 계좌 수", up, "원금 대비 손익이 음에서 양으로", "개")
    if up == 0:
        what = f"{nd} 계좌가 이번 달 원금 아래로 내려갔다"
    elif down == 0:
        what = f"{nu} 계좌가 이번 달 원금 위로 올라섰다"
    else:
        what = f"이번 달 {nd} 계좌는 원금 아래로 내려가고 {nu} 계좌는 원금 위로 올라섰다"
    return dict(
        headline=what,
        claim=f"15개 계좌 중 {what.replace('이번 달 ', '')}. 수익률이 아니라 넣은 돈과 지금 평가액을 비교한 결과다.",
        question="넣은 돈보다 계좌가 작아졌을까요?" if down >= up else "계좌가 다시 넣은 돈 위로 올라왔을까요?",
        label="원금 대비",
        body="\n".join(["원금 대비 손익의 부호가 바뀐 계좌(평가액 − 누적 불입):", "",
                        _table(["계좌", "전월말", "이번 달 말"], rows)]
                       + (["", f"- 나머지 {len(flips) - 6}개 계좌는 부록 A1에 있다."] if len(flips) > 6 else [])))


def b_rule_compare(F: Facts, snaps, ctx) -> dict:
    snap = snaps[-1]
    gaps = _rule_gaps(snap)
    a, p = max(gaps, key=lambda t: abs(gaps[t]))
    pc = snap["policy_comparison"]
    rows = []
    for age in AGES:
        row = pc[pid(age, Profile.MODERATE)]
        rows.append([f"{AGE_LABEL[age]} 중립안",
                     F.pct(f"{fkey(age, Profile.MODERATE)}.policy.default.twr", f"{who(age, Profile.MODERATE)} 기본 규칙 순수익률", row[POLICY_DEFAULT]["net_twr"], "같은 구간·같은 엔진, 비용·세금 차감 후"),
                     F.pct(f"{fkey(age, Profile.MODERATE)}.policy.monthly.twr", f"{who(age, Profile.MODERATE)} 월간 일괄 ±5%p 순수익률", row[POLICY_MONTHLY]["net_twr"], "같은 구간·같은 엔진, 비용·세금 차감 후")])
    g = F.pp(f"{fkey(a, p)}.policy.gap", f"{who(a, p)} 기본 규칙과 월간 일괄 규칙의 순수익률 차이 크기", abs(gaps[(a, p)]),
             "시작일부터 순수익률 차이, 부호 뺌", signed=False)
    side = "낮았다" if gaps[(a, p)] < 0 else "높았다"
    lead = "뒤졌다" if gaps[(a, p)] < 0 else "앞섰다"
    return dict(
        headline=f"규칙을 자주 지킨 쪽이 {lead}, 차이는 최대 {g}",
        claim=f"{who(a, p)}의 시작일부터 순수익률은 매일 5/25 규칙이 월 1회 ±5%p 규칙보다 {g} {side}. 이 구간의 경로에서 나온 차이라 일반적인 우위로 읽지 않는다.",
        question="리밸런싱을 자주 하면 정말 좋을까요?", label="규칙 비교", 
        body="\n".join(["연령별 중립안의 시작일부터 순수익률, 기본 규칙(매일 5/25 + 분기 점검) 대 월간 일괄 ±5%p:", "",
                        _table(["계좌", "기본 규칙", "월간 일괄"], rows)]))


@dataclass(frozen=True)
class Kind:
    measure: Callable[[dict], float | None] | None
    base: float
    build: Callable
    picture: str  # ystudio 레이아웃 이름(principle show-dont-tabulate)


# 순서가 동점일 때의 우선순위다.
KINDS: dict[str, Kind] = {
    "fx_drag": Kind(m_fx_drag, 0.5, b_fx_drag, "waterfall-wide"),
    "index_shock": Kind(m_index_shock, 0.5, b_index_shock, "diverging-columns-wide"),
    "drawdown": Kind(m_drawdown, 5.0, b_drawdown, "paired-columns-wide"),
    "milestone": Kind(None, 3.0, b_milestone, "unit-meter"),
    "rule_compare": Kind(m_rule_compare, 1.0, b_rule_compare, "two-sides-wide"),
    "bench_gap": Kind(m_bench_gap, 1.0, b_bench_gap, "level-columns-wide"),
    "profile_spread": Kind(m_profile_spread, 1.0, b_profile_spread, "paired-columns-wide"),
    "age_contrast": Kind(m_age_contrast, 0.5, b_age_contrast, "diverging-columns-wide"),
}
FIXED_SCENES = {"bench_gap"}  # 고정 장면이 따로 있는 종류. 근거 장면 후보에서 뺀다
MIN_HISTORY = 3
REPEAT_AT, REPEAT_DISCOUNT = 1.5, 0.6


def _size(kind: str, snaps: list[dict], i: int) -> float | None:
    if kind == "milestone":
        return float(len(_gain_flips(snaps[i], snaps[i - 1] if i else None))) or None
    return KINDS[kind].measure(snaps[i])


def _raw(kind: str, snaps: list[dict]) -> float | None:
    x = _size(kind, snaps, len(snaps) - 1)
    if x is None:
        return None
    hist = [h for i in range(len(snaps) - 1) if (h := _size(kind, snaps, i)) is not None]
    typical = statistics.median(hist) if len(hist) >= MIN_HISTORY else 0.0
    # 기준값은 "평범한 크기"의 바닥이다. 대부분 0인 이력(고점에 있던 달들)이 놀라움을 부풀리지 않게 한다.
    return x / max(typical, KINDS[kind].base)


def salience(kind: str, snaps: list[dict]) -> tuple[float, float] | None:
    """(크기, 놀라움). 이번 달 크기 ÷ max(지난달들 크기의 중앙값, 기준값).
    지난달에도 이야기였던 종류(놀라움 REPEAT_AT 이상)는 REPEAT_DISCOUNT를 곱한다. 같은 이야기를 매달 반복하지 않게 한다."""
    x = _raw(kind, snaps)
    if x is None:
        return None
    prev = _raw(kind, snaps[:-1]) if len(snaps) > 1 else None
    repeat = prev is not None and prev >= REPEAT_AT and not (kind == "fx_drag" and _fx_same_way(snaps[-2], snaps[-1]))
    return _size(kind, snaps, len(snaps) - 1), x * (REPEAT_DISCOUNT if repeat else 1.0)


@dataclass(frozen=True)
class Candidate:
    kind: str
    size: float
    salience: float

    @property
    def picture(self) -> str:
        return KINDS[self.kind].picture


# 계좌 수익률을 직접 움직인 크기(15개 계좌 평균 %p)로 재는 종류. 놀라움은 종류마다 자기 이력에 견준 값이라,
# 그달 손익의 대부분을 설명한 요인이 다른 종류의 놀라움에 밀릴 수 있다. 그런 달에는 그 요인을 리드로 올린다.
DRIVERS = ("fx_drag", "index_shock")
DRIVER_MIN_PP, DRIVER_SHARE = 2.0, 0.5


def _mean_return_pp(snap) -> float:
    xs = [100 * s["returns"]["month"]["krw"] for _, _, s in _ports(snap)]
    return sum(xs) / len(xs)


def dominant(c: "Candidate", snap) -> bool:
    """c가 그달 15개 계좌 평균 수익률의 절반 이상을 설명하고 2%p 이상인가. 부호가 반대여도(달러로는 올랐는데 원화로는 내린 달) 해당한다."""
    return c.kind in DRIVERS and c.size >= DRIVER_MIN_PP and c.size >= DRIVER_SHARE * abs(_mean_return_pp(snap))


def rank(snaps: list[dict]) -> list[Candidate]:
    """snaps는 시작 월부터 이번 달까지(월 순서). 그달 손익을 주도한 요인이 먼저, 그다음 놀라움이 큰 순서.
    사실은 아직 등록하지 않는다."""
    out = [Candidate(kind, *s) for kind in KINDS if (s := salience(kind, snaps)) is not None]
    order = list(KINDS)
    return sorted(out, key=lambda c: (not dominant(c, snaps[-1]), -round(c.salience, 9), order.index(c.kind)))


def build(F: Facts, c: Candidate, snaps: list[dict], ctx: dict) -> Beat:
    return Beat(c.kind, c.size, c.salience, picture=c.picture, **KINDS[c.kind].build(F, snaps, ctx))


def pick(ranked: list[Candidate], n: int = 3, taken: set[str] = frozenset()) -> list[Candidate]:
    """근거 장면 n개. 고정 장면이 있는 종류와 이미 쓴 그림은 건너뛴다(한 덱에 같은 그림 반복 금지)."""
    out, used = [], set(taken)
    for c in ranked:
        if c.kind in FIXED_SCENES or c.picture in used:
            continue
        out.append(c)
        used.add(c.picture)
        if len(out) == n:
            break
    return out
