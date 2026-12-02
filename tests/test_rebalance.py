import datetime as dt

import pytest

from paper import engine
from paper.rebalance import Bands, Policy, band_breaches, decide, flat_breaches, rebalance_targets
from paper.returns import period
from tests.test_engine import DAYS, data, run

B = Bands()


def vals(**pct):
    return {k: v * 1000 for k, v in pct.items()}


@pytest.mark.parametrize("actual,hit", [(59.9, False), (60.0, True), (60.1, True), (50.1, False), (50.0, True)])
def test_core_sleeve_absolute_band(actual, hit):
    got = band_breaches(vals(a=actual, b=100 - actual), {"a": 55.0, "b": 45.0}, B)
    assert any(x.holding == "a" for x in got) is hit


@pytest.mark.parametrize("actual,hit", [(3.7, False), (3.75, True), (3.8, True), (2.3, False), (2.25, True)])
def test_satellite_sleeve_relative_band(actual, hit):
    got = band_breaches(vals(q=actual, rest=100 - actual), {"q": 3.0, "rest": 97.0}, B)
    assert any(x.holding == "q" for x in got) is hit
    if hit:
        assert [x.rule for x in got if x.holding == "q"] == ["satellite"]


def test_exactly_twenty_percent_is_a_core_sleeve():
    targets = {"a": 20.0, "b": 80.0}
    assert band_breaches(vals(a=24.9, b=75.1), targets, B) == []
    assert [x.rule for x in band_breaches(vals(a=25.0, b=75.0), targets, B) if x.holding == "a"] == ["core"]


def test_old_flat_rule_never_fires_for_a_small_sleeve_on_the_downside():
    assert flat_breaches(vals(q=0.0, rest=100.0), {"q": 3.0, "rest": 97.0}, 5.0) == []


def test_review_month_end_triggers_a_quarterly_review_without_any_breach():
    targets = {"a": 50.0, "b": 50.0}
    inside = vals(a=50.0, b=50.0)
    nov_end = dt.date(2027, 11, 30)
    assert decide(Policy.DAILY_5_25, inside, targets, B, nov_end, True) == ("quarterly", [])
    assert decide(Policy.DAILY_5_25, inside, targets, B, dt.date(2027, 10, 29), True) == (None, [])
    assert decide(Policy.QUARTERLY_FIXED, inside, targets, B, nov_end, True) == ("quarterly", [])
    assert decide(Policy.MONTHLY_FLAT_5, inside, targets, B, nov_end, True) == (None, [])


def test_unsellable_overweight_row_is_left_alone():
    goal = rebalance_targets({"bond": 30.0, "a": 30.0, "b": 40.0}, {"bond": 20.0, "a": 40.0, "b": 40.0}, {"bond"})
    assert goal["bond"] == 30.0
    assert goal["a"] == pytest.approx(35.0) and goal["b"] == pytest.approx(35.0)


def series(values):
    return dict(zip(DAYS, values))


def test_band_breach_executes_on_the_next_paired_day_at_target_weights():
    md = data(prices={"069500.KS": series([80000.0, 160000.0, 160000.0, 160000.0, 160000.0])})
    r = run({"us_large": 50.0, "kr_equity": 50.0}, md, policy=engine.Policy.DAILY_5_25)
    breaches = [e for e in r.events if isinstance(e, engine.BandBreach)]
    rebal = [e for e in r.events if isinstance(e, engine.Rebalance)]
    assert breaches[0].date == DAYS[1] and rebal[0].date == DAYS[2] and rebal[0].decided == DAYS[1]
    after = [d for d in r.days if d.date == DAYS[2]][0]
    assert after.values["kr_equity"] == pytest.approx(after.values["us_large"], rel=1e-9)
    assert [e for e in r.events if isinstance(e, engine.Sell)][0].holding == "kr_equity"


def test_rebalance_costs_reduce_return_and_keep_attribution_exact():
    md = data(prices={"069500.KS": series([80000.0, 160000.0, 160000.0, 160000.0, 160000.0])})
    md = engine.MarketData(md.prices, md.dividends, md.rates, md.tax, {"commission_rate": 0.001, "fx_spread_rate": 0.002})
    r = run({"us_large": 50.0, "kr_equity": 50.0}, md, policy=engine.Policy.DAILY_5_25)
    p = period(r.days, None, DAYS[-1])
    assert sum(p.contrib.values()) == pytest.approx(p.twr, abs=1e-12)
    assert p.contrib[engine.FEES_TAXES] < 0
    sell = [e for e in r.events if isinstance(e, engine.Sell)][0]
    buy = [e for e in r.events if isinstance(e, engine.Buy) and e.reason == "band"][0]
    assert sell.fee_krw == pytest.approx(sell.krw * 0.001)
    assert buy.fee_krw == pytest.approx(buy.krw * 0.003)


def test_foreign_gains_are_taxed_once_a_year_after_the_deduction():
    days = [dt.date(2027, 12, 1), dt.date(2027, 12, 2), dt.date(2027, 12, 3), dt.date(2028, 1, 3)]
    voo = dict(zip(days, [100.0, 300.0, 300.0, 300.0]))
    md = data(prices={"VOO": voo, "069500.KS": dict.fromkeys(days, 80000.0), "VXUS": dict.fromkeys(days, 100.0),
                      "QQQM": dict.fromkeys(days, 100.0), "SCHD": dict.fromkeys(days, 100.0),
                      "QQQI": dict.fromkeys(days, 100.0), "VGIT": dict.fromkeys(days, 100.0),
                      "114820.KS": dict.fromkeys(days, 100000.0)},
              fx=dict.fromkeys(days, 1300.0))
    r = run({"us_large": 50.0, "kr_equity": 50.0}, md, start_krw=20_000_000, start=days[0], end=days[-1],
            policy=engine.Policy.DAILY_5_25)
    gain = sum(e.gain_krw for e in r.events if isinstance(e, engine.Sell) and e.holding == "us_large")
    taxes = [e for e in r.events if isinstance(e, engine.Tax)]
    assert gain == pytest.approx(10_000_000 * 2 / 3)  # 3,000만원어치 중 1,000만원어치를 팔고 원가는 1/3인 333만원
    assert [(t.date, t.basis) for t in taxes] == [(days[3], "foreign_etf_gain:2027")]
    assert taxes[0].krw == pytest.approx((gain - 2_500_000) * 0.22)


def test_cash_flow_only_never_sells():
    md = data(prices={"069500.KS": series([80000.0, 160000.0, 160000.0, 160000.0, 160000.0])})
    r = run({"us_large": 50.0, "kr_equity": 50.0}, md, monthly=100_000)
    assert not [e for e in r.events if isinstance(e, (engine.Sell, engine.Rebalance))]
