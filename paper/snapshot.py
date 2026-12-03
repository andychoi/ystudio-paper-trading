"""15개 포트폴리오와 벤치마크 2개를 재생하고 월말 스냅샷을 만든다. 리포트는 스냅샷만 읽는다."""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
from pathlib import Path

import yaml

from paper import market
from paper.engine import (CASH_KRW, CASH_USD, BandBreach, Buy, Contribution, Dividend, MarketData, Rebalance, Run,
                          Sell, Tax, month_end, priced_symbols, replay)
from paper.rebalance import Bands, Policy
from paper.model import CONFIG, AssetClass, Market, load_allocations, load_holdings
from paper.returns import daily_returns, period, risk, xirr

ROOT = Path(__file__).resolve().parents[1]
BENCHMARKS = {"bench-sp500-krw": {"us_large": 100.0}, "bench-kr-baseline": {"kr_retail_bond": 100.0}}
BENCH_START_KRW = 100_000_000


def load_assumptions(path: Path = CONFIG / "assumptions.yaml") -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def simulate(start: dt.date, through: dt.date | None = None, cache: market.Cache | None = None,
             live: bool = False) -> dict:
    holdings = load_holdings()
    assumptions = load_assumptions()
    data_prices, data_dividends = market.load_prices(cache), market.load_dividends(cache)
    data = MarketData.build(data_prices, data_dividends, assumptions)
    cutoff = data.cutoff(priced_symbols(holdings))
    end = min(cutoff, through) if through else cutoff
    scenario = assumptions["contribution_scenario"]
    policy = Policy(assumptions["rebalance"]["policy"])
    bands = Bands.from_config(assumptions["rebalance"])

    runs = {}
    for a in load_allocations(holdings=holdings):
        age = assumptions["ages"][a.age]
        runs[a.id] = replay(a.id, a.weights(), holdings, data, start=start, start_krw=age["start_krw"],
                            monthly_krw=age["contribution_krw"][scenario], end=end, policy=policy, bands=bands)
    sensitivity = {}
    alt_costs = {k: MarketData.build(data_prices, data_dividends, assumptions, k)
                 for k in assumptions["costs"]["scenarios"] if k != assumptions["costs"]["scenario"]}
    for a in load_allocations(holdings=holdings):
        age = assumptions["ages"][a.age]
        cases = {f"contribution_{k}": (data, age["contribution_krw"][k])
                 for k in age["contribution_krw"] if k != scenario}
        cases.update({f"costs_{k}": (md, age["contribution_krw"][scenario]) for k, md in alt_costs.items()})
        sensitivity[a.id] = {label: replay(a.id, a.weights(), holdings, md, start=start, start_krw=age["start_krw"],
                                           monthly_krw=monthly, end=end, policy=policy, bands=bands)
                             for label, (md, monthly) in cases.items()}
    benches = {bid: replay(bid, t, holdings, data, start=start, start_krw=BENCH_START_KRW, monthly_krw=0, end=end)
               for bid, t in BENCHMARKS.items()}
    allocations = {a.id: a for a in load_allocations(holdings=holdings)}
    return {"start": start, "end": end, "cutoff": cutoff, "scenario": scenario, "policy": policy.value,
            "cost_scenario": assumptions["costs"]["scenario"], "assumptions": assumptions,
            "runs": runs, "benches": benches, "sensitivity": sensitivity,
            "allocations": allocations, "holdings": holdings, "data": data, "bands": bands,
            "live_from": assumptions["live_from"] if live else None}


def months(start: dt.date, end: dt.date) -> list[tuple[int, int]]:
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _prev_month_end(y: int, m: int) -> dt.date:
    return dt.date(y, m, 1) - dt.timedelta(days=1)


def _last_day(run: Run, until: dt.date):
    days = [d for d in run.days if d.date <= until]
    return days[-1] if days else None


def next_paired_session(after: dt.date) -> dt.date:
    """after 다음의 미국·한국 공통 거래일(캘린더 기준). 리밸런싱 실행 예정일이다."""
    horizon = after + dt.timedelta(days=30)
    us = set(market.sessions_between(after + dt.timedelta(days=1), horizon, Market.XNYS.value))
    return min(d for d in market.sessions_between(after + dt.timedelta(days=1), horizon, Market.XKRX.value) if d in us)


def pending_rebalances(run: Run, end: dt.date) -> list[dict]:
    """월말까지 판정됐지만 월말까지 실행되지 않은 리밸런싱. 월말에 알 수 있는 것만 싣는다:
    실행 여부와 실제 실행일은 월말 이후의 일이라 넣지 않고, 실행 예정일은 거래소 캘린더로 정한다."""
    decided = [(e.reason, e.decided) for e in run.events if isinstance(e, Rebalance) and e.decided <= end < e.date]
    if run.pending and run.pending[1] <= end:
        decided.append(run.pending)
    return [{"decided": d.isoformat(), "reason": reason, "executes_on": next_paired_session(d).isoformat()}
            for reason, d in decided]


def market_moves(data: MarketData, holdings, y: int, m: int) -> dict:
    """그달 종목별 현지 종가 변화와 환율 변화. 리포트의 원인 서술 근거다."""
    end, prev = month_end(y, m), _prev_month_end(y, m)
    out = {}
    for h in holdings.values():
        if h.market is Market.ACCRUAL:
            continue
        series = data.prices[h.ticker]
        out[h.id] = {"ticker": h.ticker, "close": series.at(end), "prev_close": series.at(prev),
                     "change": series.at(end) / series.at(prev) - 1}
    fx = data.prices[market.FX]
    out["fx"] = {"ticker": market.FX, "close": fx.at(end), "prev_close": fx.at(prev), "change": fx.at(end) / fx.at(prev) - 1}
    out["indices"] = {}
    for sym in market.INDICES:
        s = data.prices.get(sym)
        if s is None or s.days[0] > prev:
            continue
        close, before = s.at(end), s.at(prev)
        out["indices"][sym] = {"close": close, "prev_close": before, "change": close / before - 1,
                               "change_pp": close - before, "as_of": max(d for d in s.days if d <= end).isoformat()}
    return out


def risk_snapshot(run: Run, benches: dict[str, Run], end: dt.date) -> dict:
    """시작일부터 end까지. 무위험은 원화 기준선, 베타·추적오차는 S&P 500 원화 환산 대비."""
    return dataclasses.asdict(risk(daily_returns(run.days, end),
                                   daily_returns(benches["bench-kr-baseline"].days, end),
                                   daily_returns(benches["bench-sp500-krw"].days, end)))


def drawdown_snapshot(run: Run, end: dt.date, value_krw: float) -> dict:
    """월말 현재 수익률 지수가 고점에서 얼마나 내려와 있나. 원화 금액은 지금 평가액을 고점 지수로 되돌린 차이다."""
    rets = daily_returns(run.days, end)
    g = peak = 1.0
    peak_date = rets[0][0] if rets else None  # 시작일 수준(1.0)이 첫 고점이다
    for day, r in rets:
        g *= 1 + r
        if g >= peak:
            peak, peak_date = g, day
    dd = g / peak - 1
    return {"current": dd, "peak_date": peak_date.isoformat() if peak_date else None,
            "won": value_krw - value_krw / (1 + dd)}


def financial_income_ytd(run: Run, holdings, y: int, end: dt.date, tax: dict) -> float:
    """올해 종합과세 판정 대상 이자·배당(세전, 원). 개인투자용 국채는 분리과세라 뺀다."""
    total = 0.0
    for e in run.events:
        if e.date.year != y or e.date > end:
            continue
        if isinstance(e, Dividend) and e.gross_local > e.tax_local:
            total += e.net_krw * e.gross_local / (e.gross_local - e.tax_local)
        elif e.kind == "accrual" and holdings[e.holding].tax_class == "kr_interest":
            total += e.krw / (1 - tax["kr_interest_rate"])
    return total


def sensitivity_snapshot(runs: dict[str, Run], end: dt.date) -> dict:
    out = {}
    for label, run in runs.items():
        last = _last_day(run, end)
        if last is None:
            continue
        contributed = sum(e.krw for e in run.events if isinstance(e, Contribution) and e.date <= end)
        out[label] = {"value_krw": last.value, "gain_krw": last.value - contributed, "contributed_krw": contributed,
                      "twr_cumulative": period(run.days, None, end).twr,
                      "fees_krw": sum(getattr(e, "fee_krw", 0.0) for e in run.events if e.date <= end)}
    return out


def portfolio_snapshot(run: Run, allocation, holdings, y: int, m: int, cutoff: dt.date,
                       sensitivity: dict[str, Run] | None = None, assumptions: dict | None = None,
                       benches: dict[str, Run] | None = None) -> dict | None:
    end = month_end(y, m)
    last = _last_day(run, end)
    if last is None:
        return None
    mstart = _prev_month_end(y, m)
    month = period(run.days, mstart, end)
    ytd = period(run.days, dt.date(y - 1, 12, 31), end)
    cum = period(run.days, None, end)
    contributed = sum(e.krw for e in run.events if isinstance(e, Contribution) and e.date <= end)
    in_month = [e for e in run.events if mstart < e.date <= end]
    total = last.value
    weights = {}
    for hid, target in run.targets.items():
        actual = 100 * last.values.get(hid, 0.0) / total
        weights[hid] = {"target_pct": target, "actual_pct": actual, "drift_pp": actual - target,
                        "value_krw": last.values.get(hid, 0.0)}
    cash = {k: last.values.get(k, 0.0) for k in (CASH_KRW, CASH_USD) if last.values.get(k)}

    def rollup(pred):
        held = sum(last.values.get(hid, 0.0) for hid in run.targets if pred(holdings[hid]))
        return {"target_pct": sum(t for hid, t in run.targets.items() if pred(holdings[hid])),
                "actual_pct": 100 * held / total}

    flows = [(e.date, -e.krw) for e in run.events if isinstance(e, Contribution) and e.date <= end]
    return {
        "id": run.id,
        "age": allocation.age,
        "profile": allocation.profile.value,
        "month": f"{y:04d}-{m:02d}",
        "complete": cutoff >= end,
        "as_of": last.date.isoformat(),
        "fx_krw_per_usd": last.fx,
        "value_krw": total,
        "value_usd": total / last.fx,
        "contributed_krw": contributed,
        "gain_krw": total - contributed,
        "returns": {
            "month": {"krw": month.twr, "usd": month.twr_usd},
            "ytd": {"krw": ytd.twr, "usd": ytd.twr_usd},
            "cumulative": {"krw": cum.twr, "usd": cum.twr_usd},
            "xirr_cumulative": xirr(flows + [(last.date, total)]),
        },
        "attribution_month": {
            "by_holding": month.contrib,
            "by_holding_krw": month.won,
            "fx": month.fx,
            "cross": month.cross,
            "local": month.twr - month.fx - month.cross,
        },
        "weights": weights,
        "cash_krw": cash,
        "classes": {
            "equity": rollup(lambda h: h.asset_class is AssetClass.EQUITY),
            "bond": rollup(lambda h: h.asset_class is AssetClass.BOND),
            "cash": rollup(lambda h: h.asset_class is AssetClass.CASH),
            "usd_exposure": rollup(lambda h: h.usd_exposure),
        },
        "month_events": {
            "contributions_krw": sum(e.krw for e in in_month if isinstance(e, Contribution)),
            "dividends_net_krw": sum(e.net_krw for e in in_month if isinstance(e, Dividend)),
            "accrual_krw": sum(e.krw for e in in_month if e.kind == "accrual"),
            "buys": [{"date": e.date.isoformat(), "holding": e.holding, "krw": e.krw, "reason": e.reason}
                     for e in in_month if isinstance(e, Buy)],
            "sells": [{"date": e.date.isoformat(), "holding": e.holding, "krw": e.krw, "fee_krw": e.fee_krw,
                       "gain_krw": e.gain_krw, "reason": e.reason} for e in in_month if isinstance(e, Sell)],
            "band_breaches": [{"date": e.date.isoformat(), "holding": e.holding, "target_pct": e.target_pct,
                               "actual_pct": e.actual_pct, "rule": e.rule}
                              for e in in_month if isinstance(e, BandBreach)],
            "rebalances": [{"date": e.date.isoformat(), "decided": e.decided.isoformat(), "reason": e.reason}
                           for e in in_month if isinstance(e, Rebalance)],
            "fees_krw": sum(getattr(e, "fee_krw", 0.0) for e in in_month),
            "taxes_krw": sum(e.krw for e in in_month if isinstance(e, Tax)),
        },
        "pending_rebalances": pending_rebalances(run, end),
        "risk": risk_snapshot(run, benches, end) if benches else None,
        "drawdown": drawdown_snapshot(run, end, total),
        "fees_cumulative_krw": sum(getattr(e, "fee_krw", 0.0) for e in run.events if e.date <= end),
        "sensitivity": sensitivity_snapshot(sensitivity or {}, end),
        "financial_income_ytd_krw": financial_income_ytd(run, holdings, y, end, assumptions["tax"]) if assumptions else None,
        "foreign_gain_ytd_krw": sum(e.gain_krw for e in run.events if isinstance(e, Sell) and e.date.year == y
                                    and e.date <= end and holdings[e.holding].tax_class == "foreign_etf"),
    }


def bench_snapshot(run: Run, y: int, m: int, benches: dict[str, Run] | None = None) -> dict:
    end = month_end(y, m)
    return {"month": period(run.days, _prev_month_end(y, m), end).twr,
            "ytd": period(run.days, dt.date(y - 1, 12, 31), end).twr,
            "cumulative": period(run.days, None, end).twr,
            "risk": risk_snapshot(run, benches, end) if benches else None}


def snapshots(sim: dict) -> dict[str, dict]:
    from paper.compare import compare

    out = {}
    for y, m in months(sim["start"], sim["end"]):
        review = sim["bands"].is_review(month_end(y, m)) and sim["end"] >= month_end(y, m)
        key = f"{y:04d}-{m:02d}"
        portfolios = {rid: portfolio_snapshot(run, sim["allocations"][rid], sim["holdings"], y, m, sim["cutoff"],
                                              sim["sensitivity"].get(rid), sim["assumptions"], sim["benches"])
                      for rid, run in sim["runs"].items()}
        out[key] = {"month": key, "start": sim["start"].isoformat(), "scenario": sim["scenario"], "policy": sim["policy"],
                    "cost_scenario": sim["cost_scenario"],
                    "live": sim["live_from"] is not None and dt.date(y, m, 1) >= sim["live_from"],
                    "complete": sim["cutoff"] >= month_end(y, m),
                    "portfolios": {k: v for k, v in portfolios.items() if v},
                    "benchmarks": {bid: bench_snapshot(run, y, m, sim["benches"]) for bid, run in sim["benches"].items()},
                    "markets": market_moves(sim["data"], sim["holdings"], y, m),
                    "policy_comparison": compare(sim["start"], month_end(y, m), data=sim["data"], bands=sim["bands"])["portfolios"] if review else None}
    return out


def _json(o):
    if isinstance(o, (dt.date, dt.datetime)):
        return o.isoformat()
    if dataclasses.is_dataclass(o):
        return dataclasses.asdict(o)
    raise TypeError(type(o))


def write(sim: dict, out_dir: Path) -> list[Path]:
    """같은 입력이면 같은 바이트를 쓴다. 이전 실행의 파일은 모두 지우고 새로 쓴다."""
    snap_dir = out_dir / "snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)
    for old in snap_dir.glob("*.json"):
        old.unlink()
    paths = []
    for key, snap in snapshots(sim).items():
        path = snap_dir / f"{key}.json"
        path.write_text(json.dumps(snap, ensure_ascii=False, indent=1, sort_keys=True, default=_json), encoding="utf-8")
        paths.append(path)
    with (out_dir / "ledger.jsonl").open("w", encoding="utf-8") as f:
        for rid, run in sim["runs"].items():
            for e in run.events:
                f.write(json.dumps({"portfolio": rid, **dataclasses.asdict(e)}, ensure_ascii=False, default=_json) + "\n")
    return paths
