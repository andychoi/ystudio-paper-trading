import datetime as dt
import json

import pytest

from paper import engine
from paper.engine import MarketData, replay, water_fill
from paper.model import load_holdings
from paper.returns import period, xirr
from paper.snapshot import load_assumptions

HOLDINGS = load_holdings()
D = dt.date
TAX = load_assumptions()["tax"]
RATES = {"kr_retail_bond_rate": [(D(2020, 1, 1), 4.785)], "kr_cash_rate": [(D(2020, 1, 1), 3.0)]}
DAYS = [D(2027, 3, 2), D(2027, 3, 3), D(2027, 3, 4), D(2027, 4, 1), D(2027, 4, 2)]


def flat(v, days=DAYS):
    return {d: v for d in days}


def data(prices=None, dividends=None, fx=None):
    base = {t: flat(100.0) for t in ("VOO", "QQQM", "SCHD", "QQQI", "VXUS", "VGIT")}
    base.update({"069500.KS": flat(80000.0), "114820.KS": flat(100000.0), engine.FX: fx or flat(1300.0)})
    base.update(prices or {})
    rates = {k: sorted(v) for k, v in RATES.items()}
    return MarketData({s: engine.Series(c) for s, c in base.items()}, dividends or {}, rates, TAX)


def run(targets, md, start_krw=1_000_000, monthly=0, start=DAYS[0], end=DAYS[-1], **kw):
    return replay("t", targets, HOLDINGS, md, start=start, start_krw=start_krw, monthly_krw=monthly, end=end, **kw)


def test_hand_calculation_usd_holding_and_accrual():
    md = data(prices={"VOO": {DAYS[0]: 100.0, DAYS[1]: 110.0, DAYS[2]: 110.0, DAYS[3]: 110.0, DAYS[4]: 110.0}},
              fx={DAYS[0]: 1300.0, DAYS[1]: 1300.0, DAYS[2]: 1350.0, DAYS[3]: 1350.0, DAYS[4]: 1350.0})
    r = run({"us_large": 50.0, "kr_retail_bond": 50.0}, md, end=DAYS[2])
    units = 500_000 / (100 * 1300)
    bond = 500_000 * 1.04785 ** (2 / 365)
    assert r.days[-1].value == pytest.approx(units * 110 * 1350 + bond, abs=1e-6)


def test_zero_flow_zero_dividend_twr_is_the_price_change():
    md = data(prices={"069500.KS": {DAYS[0]: 80000.0, DAYS[1]: 84000.0, DAYS[2]: 88000.0}})
    r = run({"kr_equity": 100.0}, md, end=DAYS[2])
    assert period(r.days, None, DAYS[2]).twr == pytest.approx(0.1)


def test_contributions_do_not_move_twr_and_follow_the_first_paired_session():
    md = data(prices={"069500.KS": flat(80000.0)})
    r = run({"kr_equity": 100.0}, md, monthly=500_000)
    contributions = [(e.date, e.krw) for e in r.events if isinstance(e, engine.Contribution)]
    assert contributions == [(DAYS[0], 1_500_000), (DAYS[3], 500_000)]
    assert period(r.days, None, DAYS[-1]).twr == pytest.approx(0.0)


def test_contribution_waits_for_a_day_with_both_markets_open():
    us_only = D(2027, 7, 1)
    days = [D(2027, 6, 30), us_only, D(2027, 7, 2)]
    md = data(prices={"VOO": flat(100.0, days), "069500.KS": flat(80000.0, [days[0], days[2]])},
              fx=flat(1300.0, days))
    pay = engine.contribution_days(engine.trading_days(md, ["VOO", "069500.KS", engine.FX], days[0], days[-1]),
                                   md.prices["VOO"], md.prices["069500.KS"])
    assert pay == {days[0], days[2]}


@pytest.mark.parametrize("p1,f1", [(110.0, 1350.0), (90.0, 1250.0), (100.0, 1300.0)])
def test_attribution_parts_sum_exactly_to_the_period_twr(p1, f1):
    md = data(prices={"VOO": {DAYS[0]: 100.0, DAYS[1]: p1, DAYS[2]: p1 * 1.01}},
              fx={DAYS[0]: 1300.0, DAYS[1]: f1, DAYS[2]: f1 + 7})
    r = run({"us_large": 60.0, "kr_equity": 20.0, "kr_cash": 20.0}, md, end=DAYS[2])
    p = period(r.days, None, DAYS[2])
    assert sum(p.contrib.values()) == pytest.approx(p.twr, abs=1e-12)
    units, p2, f0 = 600_000 / (100 * 1300), p1 * 1.01, 1300.0
    expected_local = units * ((p1 - 100) * f0 + (p2 - p1) * f1) / 1_000_000  # 일별 연결: 각 날의 가격 변화를 전날 환율로
    assert p.contrib["us_large"] - p.fx - p.cross == pytest.approx(expected_local, rel=1e-9)
    one_day = period(r.days, None, DAYS[1])
    assert one_day.fx == pytest.approx(0.6 * (f1 / f0 - 1))
    assert one_day.cross == pytest.approx(0.6 * (p1 / 100 - 1) * (f1 / f0 - 1))
    assert (1 + p.twr_usd) * (md.prices[engine.FX].at(DAYS[2]) / 1300.0) == pytest.approx(1 + p.twr, rel=1e-12)


def test_dividend_is_withheld_held_as_cash_and_counted_in_return():
    md = data(dividends={"VOO": {DAYS[1]: 2.0}}, prices={"VOO": {DAYS[0]: 100.0, DAYS[1]: 98.0, DAYS[2]: 98.0}})
    r = run({"us_large": 100.0}, md, end=DAYS[2])
    div = [e for e in r.events if isinstance(e, engine.Dividend)][0]
    units = 1_000_000 / (100 * 1300)
    assert div.tax_local == pytest.approx(units * 2.0 * 0.15)
    assert r.days[-1].values[engine.CASH_USD] == pytest.approx(units * 1.7 * 1300)
    assert period(r.days, None, DAYS[2]).twr == pytest.approx(-0.02 + 0.017)


def test_dividend_cash_is_reinvested_at_the_next_contribution():
    md = data(dividends={"069500.KS": {DAYS[1]: 1000.0}})
    r = run({"kr_equity": 100.0}, md, monthly=100_000)
    april = [e for e in r.events if isinstance(e, engine.Buy) and e.date == DAYS[3]]
    units = 1_100_000 / 80000
    assert april[0].krw == pytest.approx(100_000 + units * 1000 * (1 - 0.154))
    assert engine.CASH_KRW not in r.days[-1].values


def test_water_fill():
    targets = {"a": 50.0, "b": 50.0}
    assert water_fill({}, targets, 100) == {"a": 50, "b": 50}
    assert water_fill({"a": 100, "b": 0}, targets, 50) == {"a": 0, "b": 50}
    got = water_fill({"a": 100, "b": 0}, targets, 300)
    assert got == {"a": 100, "b": 200}
    assert got["a"] + 100 == got["b"]


def test_replay_is_deterministic(tmp_path):
    md = data(dividends={"VOO": {DAYS[1]: 1.0}})
    targets = {"us_large": 40.0, "kr_equity": 30.0, "kr_retail_bond": 30.0}
    a, b = run(targets, md, monthly=300_000), run(targets, md, monthly=300_000)
    dump = lambda r: json.dumps([e.__dict__ for e in r.events] + [d.__dict__ for d in r.days], default=str)
    assert dump(a) == dump(b)


def test_xirr_of_ten_percent_a_year():
    assert xirr([(D(2025, 1, 1), -100.0), (D(2026, 1, 1), 110.0)]) == pytest.approx(0.10, abs=1e-6)
    assert xirr([(D(2025, 1, 1), -100.0)]) is None


def test_risk_metrics_by_hand():
    import math

    from paper.returns import risk

    days = [D(2027, 1, 4) + dt.timedelta(days=i) for i in range(5)]
    rets = list(zip(days, [0.01, -0.02, 0.03, -0.01, 0.0]))
    r = risk(rets, [], rets, min_weeks=1)
    xs = [0.01, -0.02, 0.03, -0.01, 0.0]
    m = sum(xs) / 5
    assert r.volatility == pytest.approx(math.sqrt(sum((x - m) ** 2 for x in xs) / 4) * math.sqrt(252))
    assert r.max_drawdown == pytest.approx(1.01 * 0.98 / 1.01 - 1)  # 두 번째 날 낙폭이 가장 크다
    assert r.sample_days == 5 and r.sample_weeks == 1
    assert r.sharpe == pytest.approx(m * 252 / r.volatility)


def test_risk_against_itself_has_beta_one_and_no_tracking_error():
    from paper.returns import risk

    days = [D(2027, 1, 4) + dt.timedelta(days=i) for i in range(0, 120, 1)]
    rets = [(d, 0.001 * ((i % 7) - 3)) for i, d in enumerate(days)]
    r = risk(rets, [], rets)
    assert r.beta == pytest.approx(1.0) and r.tracking_error == pytest.approx(0.0, abs=1e-12)
    short = risk(rets[:30], [], rets[:30])
    assert short.sharpe is None and short.beta is None and short.volatility is not None
