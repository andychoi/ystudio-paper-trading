"""수익률. TWR은 일별 연결이고, 기여도는 G(t−1)·r(t)로 연결해 합이 기간 TWR과 정확히 같다."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from paper.engine import Day


@dataclass(frozen=True)
class Period:
    twr: float
    twr_usd: float
    contrib: dict[str, float]  # 행별 기여(수익률 %p가 아니라 비율). 합 = twr
    fx: float
    cross: float
    won: dict[str, float]  # 행별 기여(원)


def period(days: list[Day], start: dt.date | None, end: dt.date) -> Period:
    """(start, end] 구간. start가 None이면 처음부터."""
    g = g_usd = 1.0
    contrib: dict[str, float] = {}
    won: dict[str, float] = {}
    fx = cross = 0.0
    prev_fx = None
    for d in days:
        if (start is not None and d.date <= start) or d.date > end:
            prev_fx = d.fx
            continue
        if d.prev_value > 0:
            base, r = d.prev_value, d.pre_flow / d.prev_value - 1
            r_usd = (d.pre_flow / d.fx) / (d.prev_value / prev_fx) - 1
        elif d.flow > 0:
            # 첫 불입일. 불입액을 기초로 두어 그날 매수 비용이 수익률에 들어가게 한다. 같은 날이라 환율 효과는 없다.
            base = d.flow
            r = r_usd = (d.flow + d.pre_flow) / d.flow - 1
        else:
            prev_fx = d.fx
            continue
        for k, v in d.contrib.items():
            contrib[k] = contrib.get(k, 0.0) + g * v / base
            won[k] = won.get(k, 0.0) + v
        fx += g * d.fx_part / base
        cross += g * d.cross_part / base
        g *= 1 + r
        g_usd *= 1 + r_usd
        prev_fx = d.fx
    return Period(g - 1, g_usd - 1, contrib, fx, cross, won)


def xirr(flows: list[tuple[dt.date, float]]) -> float | None:
    """flows: 투자자 기준(넣은 돈 음수, 마지막 평가액 양수). 연율. 해가 없으면 None."""
    if not flows or all(f >= 0 for _, f in flows) or all(f <= 0 for _, f in flows):
        return None
    t0 = flows[0][0]

    def npv(rate):
        return sum(f / (1 + rate) ** ((d - t0).days / 365) for d, f in flows)

    lo, hi = -0.99, 10.0
    if npv(lo) * npv(hi) > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        if npv(lo) * npv(mid) <= 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def daily_returns(days: list[Day], end: dt.date) -> list[tuple[dt.date, float]]:
    """시작부터 end까지 하루 TWR 수익률. 첫 불입일은 불입액을 기초로 둔다(period와 같은 정의)."""
    out = []
    for d in days:
        if d.date > end:
            break
        if d.prev_value > 0:
            out.append((d.date, d.pre_flow / d.prev_value - 1))
        elif d.flow > 0:
            out.append((d.date, (d.flow + d.pre_flow) / d.flow - 1))
    return out


def _weekly(rets: list[tuple[dt.date, float]]) -> dict[tuple[int, int], float]:
    """ISO 주 단위로 묶은 수익률. 한국·미국 장 시간 차이로 생기는 일별 비동기를 줄인다."""
    out: dict[tuple[int, int], float] = {}
    for day, r in rets:
        key = tuple(day.isocalendar())[:2]
        out[key] = (1 + out.get(key, 0.0)) * (1 + r) - 1
    return out


def _std(xs: list[float]) -> float:
    m = sum(xs) / len(xs)
    return (sum((x - m) ** 2 for x in xs) / (len(xs) - 1)) ** 0.5


@dataclass(frozen=True)
class Risk:
    sample_days: int
    sample_weeks: int
    volatility: float | None        # 일별 수익률 표준편차 × √252
    max_drawdown: float | None      # TWR 지수의 고점 대비 최대 하락률(불입이 낙폭을 가리지 않게 평가액이 아니라 지수로)
    sharpe: float | None            # (일별 초과수익률 평균 × 252) / 변동성. 무위험은 원화 기준선
    beta: float | None              # 주간 수익률 기준, 벤치마크 대비
    tracking_error: float | None    # 주간 초과수익률 표준편차 × √52


def risk(rets, rf_rets, bench_rets, min_weeks: int = 12) -> Risk:
    """샤프·베타·추적오차는 주간 표본이 min_weeks보다 적으면 None이다(약 3개월)."""
    n = len(rets)
    vol = _std([r for _, r in rets]) * 252 ** 0.5 if n >= 2 else None
    g = peak = 1.0
    mdd = 0.0
    for _, r in rets:
        g *= 1 + r
        peak = max(peak, g)
        mdd = min(mdd, g / peak - 1)
    wp, wb = _weekly(rets), _weekly(bench_rets)
    weeks = sorted(set(wp) & set(wb))
    sharpe = beta = te = None
    if len(weeks) >= min_weeks and vol:
        rf = dict(rf_rets)
        excess = [r - rf.get(d, 0.0) for d, r in rets]
        sharpe = sum(excess) / n * 252 / vol
    if len(weeks) >= max(min_weeks, 2):
        p, b = [wp[w] for w in weeks], [wb[w] for w in weeks]
        mp, mb = sum(p) / len(p), sum(b) / len(b)
        var_b = sum((x - mb) ** 2 for x in b) / (len(b) - 1)
        beta = sum((x - mp) * (y - mb) for x, y in zip(p, b)) / (len(b) - 1) / var_b if var_b else None
        te = _std([x - y for x, y in zip(p, b)]) * 52 ** 0.5
    return Risk(n, len(set(wp)), vol, mdd if n else None, sharpe, beta, te)
