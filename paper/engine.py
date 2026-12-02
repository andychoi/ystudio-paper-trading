"""원장 재생. 설정과 가격 캐시만으로 시작일부터 다시 계산하는 순수 함수다(docs/design.md).

하루 순서: 평가(발생 이자, 종가, 분배금) → 일별 수익률 기록 → 불입·매수(종가 체결).
이 순서라서 하루 수익률이 행별 기여도의 합과 정확히 같다.
"""
from __future__ import annotations

import bisect
import calendar
import datetime as dt
from dataclasses import dataclass, field
from typing import Literal, Union

from paper import market
from paper.model import Currency, Holding, Market
from paper.rebalance import Bands, Policy, decide, rebalance_targets

FX = market.FX
FEES_TAXES = "fees_taxes"
NO_COSTS = {"kr_commission_rate": 0.0, "us_commission_rate": 0.0, "fx_spread_rate": 0.0,
            "kr_etf_transaction_tax_rate": 0.0}
CASH_KRW, CASH_USD = "cash_krw", "cash_usd"  # 분배금이 다음 불입일까지 머무는 자리


@dataclass(frozen=True)
class Contribution:
    date: dt.date
    krw: float
    kind: Literal["contribution"] = "contribution"


@dataclass(frozen=True)
class Buy:
    """krw는 쓴 돈 전체, fee_krw는 그중 수수료·환전 비용이다."""
    date: dt.date
    holding: str
    units: float
    price_local: float
    fx: float
    krw: float
    fee_krw: float = 0.0
    reason: str = "contribution"
    kind: Literal["buy"] = "buy"


@dataclass(frozen=True)
class Sell:
    """krw는 비용 차감 전 매도 금액, fee_krw는 비용, gain_krw는 평균단가 기준 실현 손익이다."""
    date: dt.date
    holding: str
    units: float
    price_local: float
    fx: float
    krw: float
    fee_krw: float
    gain_krw: float
    reason: str
    kind: Literal["sell"] = "sell"


@dataclass(frozen=True)
class Tax:
    date: dt.date
    krw: float
    basis: str  # "foreign_etf_gain:<연도>" | "kr_bond_etf_gain:<holding>"
    kind: Literal["tax"] = "tax"


@dataclass(frozen=True)
class BandBreach:
    date: dt.date
    holding: str
    target_pct: float
    actual_pct: float
    rule: str
    kind: Literal["band_breach"] = "band_breach"


@dataclass(frozen=True)
class Rebalance:
    """판정일(decided)의 종가로 이탈을 확인하고 date의 종가로 실행했다."""
    date: dt.date
    decided: dt.date
    reason: str
    kind: Literal["rebalance"] = "rebalance"


@dataclass(frozen=True)
class Dividend:
    date: dt.date
    holding: str
    per_unit_local: float
    gross_local: float
    tax_local: float
    net_krw: float
    kind: Literal["dividend"] = "dividend"


@dataclass(frozen=True)
class Accrual:
    """한 달 동안 발생 처리 행에 붙은 이자. 일별 행을 다 남기지 않고 월말에 한 줄로 남긴다."""
    date: dt.date
    holding: str
    krw: float
    kind: Literal["accrual"] = "accrual"


Event = Union[Contribution, Buy, Sell, Dividend, Accrual, Tax, BandBreach, Rebalance]


class Series:
    """확정 종가. 휴장일은 직전 종가를 쓴다."""

    def __init__(self, closes: dict[dt.date, float]):
        self.days = sorted(closes)
        self.values = [closes[d] for d in self.days]
        self.on = set(self.days)

    def at(self, day: dt.date) -> float:
        i = bisect.bisect_right(self.days, day) - 1
        if i < 0:
            raise LookupError(f"no close on or before {day}")
        return self.values[i]

    @property
    def last(self) -> dt.date:
        return self.days[-1]


@dataclass(frozen=True)
class MarketData:
    prices: dict[str, Series]
    dividends: dict[str, dict[dt.date, float]]
    rates: dict[str, list[tuple[dt.date, float]]]  # key → [(effective_from, 연 %)]
    tax: dict
    costs: dict = field(default_factory=lambda: dict(NO_COSTS))

    @classmethod
    def build(cls, prices, dividends, assumptions, cost_scenario: str | None = None) -> "MarketData":
        rates = {k: sorted((r["effective_from"], float(r["annual_pct"])) for r in rows)
                 for k, rows in assumptions["rates"].items()}
        cfg = assumptions["costs"]
        costs = {**cfg["scenarios"][cost_scenario or cfg["scenario"]],
                 "kr_etf_transaction_tax_rate": cfg["kr_etf_transaction_tax_rate"]}
        return cls({s: Series(c) for s, c in prices.items() if c}, dividends, rates, assumptions["tax"], costs)

    def cutoff(self, symbols) -> dt.date:
        """모든 시리즈가 확정된 마지막 날. 이 날 이후는 계산하지 않는다."""
        return min(self.prices[s].last for s in symbols)

    def rate(self, key: str, day: dt.date) -> float:
        rows = self.rates[key]
        i = bisect.bisect_right([d for d, _ in rows], day) - 1
        if i < 0:
            raise LookupError(f"no {key} rate effective on {day}")
        return rows[i][1] / 100


def trading_days(data: MarketData, symbols, start: dt.date, end: dt.date) -> list[dt.date]:
    days = set()
    for s in symbols:
        days |= {d for d in data.prices[s].days if start <= d <= end}
    return sorted(days)


def contribution_days(days: list[dt.date], us_ref: Series, kr_ref: Series) -> set[dt.date]:
    """매월 1일 이후 미국·한국 시장에 모두 실제 바가 있는 첫 날."""
    out, seen = set(), set()
    for d in days:
        month = (d.year, d.month)
        if month not in seen and d in us_ref.on and d in kr_ref.on:
            seen.add(month)
            out.add(d)
    return out


@dataclass
class Book:
    units: dict[str, float] = field(default_factory=dict)
    balances: dict[str, float] = field(default_factory=dict)  # 발생 처리 행(원)
    cash_krw: float = 0.0
    cash_usd: float = 0.0
    cost_krw: dict[str, float] = field(default_factory=dict)  # 평균단가 계산용 취득원가(원)
    foreign_gains: dict[int, float] = field(default_factory=dict)  # 연도별 해외 ETF 실현 손익(원)


@dataclass(frozen=True)
class Day:
    """하루 기록. 금액은 모두 원화다.

    contrib는 행별 그날 수익(분배금 포함)이고 합이 pre_flow − 전날 value와 같다.
    contrib 중 달러 행의 환율 몫은 fx(전날 가격 × 환율 변화)와 cross(가격 변화 × 환율 변화)로 따로 둔다.
    """
    date: dt.date
    fx: float
    prev_value: float
    pre_flow: float
    flow: float
    value: float
    values: dict[str, float]
    contrib: dict[str, float]
    fx_part: float
    cross_part: float


@dataclass
class Run:
    id: str
    targets: dict[str, float]
    events: list[Event]
    days: list[Day]
    pending: tuple[str, dt.date] | None = None  # 마지막 날까지 판정만 되고 실행되지 않은 리밸런싱 (사유, 판정일)


def _price_krw(h: Holding, data: MarketData, day: dt.date, fx: float) -> float:
    p = data.prices[h.ticker].at(day)
    return p * fx if h.currency is Currency.USD else p


def _dividend_tax(h: Holding, tax: dict) -> float:
    return tax["us_dividend_withholding_rate"] if h.currency is Currency.USD else tax["kr_dividend_rate"]


def water_fill(values: dict[str, float], targets: dict[str, float], cash: float) -> dict[str, float]:
    """불입금을 목표 대비 부족분에 비례해 나눈다. 부족분을 다 채우고 남으면 목표 비중대로 나눈다. 매도는 없다."""
    total = sum(values.values()) + cash
    deficit = {h: max(0.0, targets[h] / 100 * total - values.get(h, 0.0)) for h in targets}
    need = sum(deficit.values())
    if need <= 0:
        return {h: cash * targets[h] / 100 for h in targets}
    if need >= cash:
        return {h: cash * deficit[h] / need for h in targets}
    rest = cash - need
    return {h: deficit[h] + rest * targets[h] / 100 for h in targets}


def priced_symbols(holdings: dict[str, Holding]) -> list[str]:
    return sorted({h.ticker for h in holdings.values() if h.ticker}) + [FX]


def replay(run_id: str, targets: dict[str, float], holdings: dict[str, Holding], data: MarketData, *,
           start: dt.date, start_krw: float, monthly_krw: float, end: dt.date,
           policy: Policy | None = None, bands: Bands = Bands()) -> Run:
    """policy가 None이면 매도 없이 현금흐름 리밸런싱만 한다."""
    rows = {hid: holdings[hid] for hid in targets}
    frozen = {hid for hid, h in rows.items() if not h.sellable}
    days = trading_days(data, priced_symbols(holdings), start, end)
    us_ref, kr_ref = data.prices["VOO"], data.prices["069500.KS"]
    pay_days = contribution_days(days, us_ref, kr_ref)

    book, events, out = Book(), [], []
    prev_day, prev_fx, prev_values = None, None, {}
    month_accrual: dict[str, float] = {}
    pending: tuple[str, dt.date] | None = None

    for i, day in enumerate(days):
        if prev_day is not None and day.month != prev_day.month:
            _close_month(events, month_accrual, prev_day)
        fx = data.prices[FX].at(day)
        contrib, fx_part, cross_part = {}, 0.0, 0.0
        costs = 0.0

        if prev_day is not None:
            if day.year != prev_day.year:
                costs += _settle_foreign_tax(book, events, day, prev_day.year, data.tax)
            for hid, h in rows.items():
                if h.market is Market.ACCRUAL:
                    if book.balances.get(hid):
                        before = book.balances[hid]
                        rate = data.rate(h.accrual_rate_key, day)
                        if h.tax_class == "kr_interest":
                            rate *= 1 - data.tax["kr_interest_rate"]
                        book.balances[hid] = before * (1 + rate) ** ((day - prev_day).days / 365)
                        contrib[hid] = book.balances[hid] - before
                        month_accrual[hid] = month_accrual.get(hid, 0.0) + contrib[hid]
                    continue
                units = book.units.get(hid)
                if not units:
                    continue
                dividend_krw = 0.0
                if per_unit := data.dividends.get(h.ticker, {}).get(day):
                    gross = units * per_unit
                    tax = gross * _dividend_tax(h, data.tax)
                    if h.currency is Currency.USD:
                        book.cash_usd += gross - tax
                        dividend_krw = (gross - tax) * fx
                    else:
                        book.cash_krw += gross - tax
                        dividend_krw = gross - tax
                    events.append(Dividend(day, hid, per_unit, gross, tax, dividend_krw))
                contrib[hid] = units * _price_krw(h, data, day, fx) + dividend_krw - prev_values.get(hid, 0.0)
                if h.currency is Currency.USD:
                    p0, p1 = data.prices[h.ticker].at(prev_day), data.prices[h.ticker].at(day)
                    fx_part += units * p0 * (fx - prev_fx)
                    cross_part += units * (p1 - p0) * (fx - prev_fx)
            if prev_values.get(CASH_USD):
                contrib[CASH_USD] = prev_values[CASH_USD] * (fx / prev_fx - 1)
                fx_part += contrib[CASH_USD]

        values = _values(book, rows, data, day, fx)
        pre_flow = sum(values.values()) + costs  # 세금은 아래에서 가치에서 빠지므로 여기서 되돌려 둔다

        flow = 0.0
        if day in pay_days:
            flow = monthly_krw + (0.0 if any(isinstance(e, Contribution) for e in events) else start_krw)
            events.append(Contribution(day, flow))
            invest = flow + book.cash_krw + book.cash_usd * fx
            book.cash_krw = book.cash_usd = 0.0
            for hid, krw in water_fill({hid: values.get(hid, 0.0) for hid in rows}, targets, invest).items():
                if krw > 0:
                    buy = _buy(book, rows[hid], data, day, fx, krw, "contribution")
                    costs += buy.fee_krw
                    events.append(buy)
            values = _values(book, rows, data, day, fx)

        paired = day in us_ref.on and day in kr_ref.on
        if pending and paired:
            reason, decided = pending
            events.append(Rebalance(day, decided, reason))
            costs += _rebalance(book, rows, targets, frozen, data, day, fx, events, reason)
            values = _values(book, rows, data, day, fx)
            pending = None

        if policy is not None and pending is None:
            month_ends = _last_session_of_month(day, days[i + 1] if i + 1 < len(days) else None)
            reason, found = decide(policy, values, targets, bands, day, month_ends)
            events.extend(BandBreach(day, b.holding, b.target_pct, b.actual_pct, b.rule) for b in found)
            if reason:
                pending = (reason, day)

        if costs:
            contrib[FEES_TAXES] = -costs
        pre_flow -= costs
        if prev_day is not None or flow:
            out.append(Day(day, fx, sum(prev_values.values()), pre_flow, flow, sum(values.values()), values,
                           contrib, fx_part, cross_part))
        prev_day, prev_fx, prev_values = day, fx, values

    if prev_day is not None:
        _close_month(events, month_accrual, prev_day)
    return Run(run_id, dict(targets), events, out, pending)


def _last_session_of_month(day: dt.date, next_day: dt.date | None) -> bool:
    """다음 거래일이 다음 달이면 월말이다. 데이터가 그날에서 끝나면 미국·한국 캘린더에 그달 남은 세션이 없을 때 월말이다."""
    if next_day is not None:
        return next_day.month != day.month
    last = month_end(day.year, day.month)
    return day == last or not any(market.sessions_between(day + dt.timedelta(days=1), last, m.value)
                                  for m in (Market.XNYS, Market.XKRX))


def _fee_rate(h: Holding, costs: dict, selling: bool = False) -> float:
    if h.market is Market.ACCRUAL:
        return 0.0
    if h.currency is Currency.USD:
        return costs["us_commission_rate"] + costs["fx_spread_rate"]
    return costs["kr_commission_rate"] + (costs["kr_etf_transaction_tax_rate"] if selling else 0.0)


def _buy(book: Book, h: Holding, data: MarketData, day: dt.date, fx: float, krw: float, reason: str) -> Buy:
    fee = krw * _fee_rate(h, data.costs)
    net = krw - fee
    book.cost_krw[h.id] = book.cost_krw.get(h.id, 0.0) + net
    if h.market is Market.ACCRUAL:
        book.balances[h.id] = book.balances.get(h.id, 0.0) + net
        return Buy(day, h.id, net, 1.0, 1.0, krw, fee, reason)
    local = data.prices[h.ticker].at(day)
    rate = fx if h.currency is Currency.USD else 1.0
    units = net / (local * rate)
    book.units[h.id] = book.units.get(h.id, 0.0) + units
    return Buy(day, h.id, units, local, rate, krw, fee, reason)


def _sell(book: Book, h: Holding, data: MarketData, day: dt.date, fx: float, krw: float, reason: str,
          events: list) -> float:
    """krw어치를 판다. 비용·세금을 뺀 현금을 cash_krw에 넣고, 비용과 즉시 내는 세금의 합을 돌려준다."""
    fee = krw * _fee_rate(h, data.costs, selling=True)
    if h.market is Market.ACCRUAL:
        share = krw / book.balances[h.id]
        book.balances[h.id] -= krw
        units, local, rate = krw, 1.0, 1.0
    else:
        local = data.prices[h.ticker].at(day)
        rate = fx if h.currency is Currency.USD else 1.0
        units = krw / (local * rate)
        share = units / book.units[h.id]
        book.units[h.id] -= units
    basis = book.cost_krw.get(h.id, 0.0) * share
    book.cost_krw[h.id] = book.cost_krw.get(h.id, 0.0) - basis
    gain = krw - fee - basis
    book.cash_krw += krw - fee
    events.append(Sell(day, h.id, units, local, rate, krw, fee, gain, reason))
    tax = 0.0
    if h.tax_class == "foreign_etf":
        book.foreign_gains[day.year] = book.foreign_gains.get(day.year, 0.0) + gain
    elif h.tax_class == "kr_bond_etf" and gain > 0:
        tax = gain * data.tax["kr_bond_etf_gain_rate"]
        book.cash_krw -= tax
        events.append(Tax(day, tax, f"kr_bond_etf_gain:{h.id}"))
    return fee + tax


def _rebalance(book, rows, targets, frozen, data, day, fx, events, reason) -> float:
    """목표 금액으로 되돌린다. 매도를 먼저 하고, 매도 대금과 현금으로 부족한 행을 산다. 비용 합계를 돌려준다."""
    values = _values(book, rows, data, day, fx)
    goal = rebalance_targets(values, targets, frozen)
    costs = 0.0
    for hid, h in rows.items():
        excess = values.get(hid, 0.0) - goal[hid]
        if excess > 1e-6 and hid not in frozen:
            costs += _sell(book, h, data, day, fx, excess, reason, events)
    cash = book.cash_krw + book.cash_usd * fx
    book.cash_krw = book.cash_usd = 0.0
    need = {hid: goal[hid] - values.get(hid, 0.0) for hid in rows if goal[hid] - values.get(hid, 0.0) > 1e-6}
    scale = min(1.0, cash / sum(need.values())) if need else 0.0
    for hid, krw in need.items():
        buy = _buy(book, rows[hid], data, day, fx, krw * scale, reason)
        costs += buy.fee_krw
        events.append(buy)
    book.cash_krw += cash - sum(need.values()) * scale
    return costs


def _settle_foreign_tax(book: Book, events: list, day: dt.date, year: int, tax: dict) -> float:
    """지난해 해외 ETF 실현 손익을 합산해 공제 후 22%를 새해 첫 거래일에 낸다."""
    gains = book.foreign_gains.pop(year, 0.0)
    due = max(0.0, gains - tax["foreign_etf_gain_deduction_krw"]) * tax["foreign_etf_gain_rate"]
    if due:
        book.cash_krw -= due
        events.append(Tax(day, due, f"foreign_etf_gain:{year}"))
    return due


def _values(book: Book, rows, data, day, fx) -> dict[str, float]:
    v = {}
    for hid, h in rows.items():
        if h.market is Market.ACCRUAL:
            if book.balances.get(hid):
                v[hid] = book.balances[hid]
        elif book.units.get(hid):
            v[hid] = book.units[hid] * _price_krw(h, data, day, fx)
    if book.cash_krw:
        v[CASH_KRW] = book.cash_krw
    if book.cash_usd:
        v[CASH_USD] = book.cash_usd * fx
    return v


def _close_month(events, month_accrual, day):
    for hid, krw in sorted(month_accrual.items()):
        events.append(Accrual(day, hid, krw))
    month_accrual.clear()


def month_end(year: int, month: int) -> dt.date:
    return dt.date(year, month, calendar.monthrange(year, month)[1])
