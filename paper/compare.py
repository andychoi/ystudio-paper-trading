"""세 리밸런싱 정책을 같은 구간·같은 엔진으로 돌려 비교한다(원 스펙 프롬프트 4)."""
from __future__ import annotations

import datetime as dt

from paper import market
from paper.engine import CASH_KRW, CASH_USD, BandBreach, MarketData, Rebalance, Sell, Tax, priced_symbols, replay
from paper.model import load_allocations, load_holdings
from paper.rebalance import Bands, Policy
from paper.returns import period
from paper.snapshot import load_assumptions


def metrics(run, bands: Bands) -> dict:
    days = run.days
    avg_value = sum(d.value for d in days) / len(days)
    years = max((days[-1].date - days[0].date).days / 365, 1 / 365)
    max_abs = max_rel = 0.0
    for d in days:
        total = d.value
        for hid, target in run.targets.items():
            actual = 100 * d.values.get(hid, 0.0) / total
            max_abs = max(max_abs, abs(actual - target))
            if target < bands.core_threshold_pct:
                max_rel = max(max_rel, abs(actual / target - 1))
    sells = [e for e in run.events if isinstance(e, Sell)]
    rebalances = [e for e in run.events if isinstance(e, Rebalance)]
    return {
        "net_twr": period(days, None, days[-1].date).twr,
        "turnover": sum(e.krw for e in sells) / avg_value,
        "max_abs_drift_pp": max_abs,
        "max_satellite_rel_drift": max_rel,
        "rebalances": len(rebalances),
        "rebalances_per_year": len(rebalances) / years,
        "rebalance_reasons": sorted({e.reason for e in rebalances}),
        "breach_days": len({e.date for e in run.events if isinstance(e, BandBreach)}),
        "fees_krw": sum(e.fee_krw for e in run.events if hasattr(e, "fee_krw")),
        "taxes_krw": sum(e.krw for e in run.events if isinstance(e, Tax)),
        "cash_left_krw": days[-1].values.get(CASH_KRW, 0.0) + days[-1].values.get(CASH_USD, 0.0),
    }


def compare(start: dt.date, through: dt.date | None = None, cache=None, data: MarketData | None = None,
            bands: Bands | None = None) -> dict:
    holdings = load_holdings()
    assumptions = load_assumptions()
    bands = bands or Bands.from_config(assumptions["rebalance"])
    data = data or MarketData.build(market.load_prices(cache), market.load_dividends(cache), assumptions)
    cutoff = data.cutoff(priced_symbols(holdings))
    end = min(cutoff, through) if through else cutoff
    scenario = assumptions["contribution_scenario"]
    out = {"start": start.isoformat(), "end": end.isoformat(), "scenario": scenario, "portfolios": {}}
    for a in load_allocations(holdings=holdings):
        age = assumptions["ages"][a.age]
        row = {}
        for policy in Policy:
            run = replay(a.id, a.weights(), holdings, data, start=start, start_krw=age["start_krw"],
                         monthly_krw=age["contribution_krw"][scenario], end=end, policy=policy, bands=bands)
            row[policy.value] = metrics(run, bands) if run.days else None
        out["portfolios"][a.id] = row
    return out
