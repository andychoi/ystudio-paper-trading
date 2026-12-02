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
            r = d.pre_flow / d.prev_value - 1
            for k, v in d.contrib.items():
                contrib[k] = contrib.get(k, 0.0) + g * v / d.prev_value
                won[k] = won.get(k, 0.0) + v
            fx += g * d.fx_part / d.prev_value
            cross += g * d.cross_part / d.prev_value
            g *= 1 + r
            g_usd *= (d.pre_flow / d.fx) / (d.prev_value / prev_fx)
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
