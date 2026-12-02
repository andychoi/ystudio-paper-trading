import datetime as dt

import pytest

from paper.model import AssetClass, Profile, load_allocations, load_holdings
from tools import extract_allocations

HOLDINGS = load_holdings()
ALLOCS = {a.id: a for a in load_allocations(holdings=HOLDINGS)}


def by_class(a, key):
    return sum(w for hid, w in a.weights().items() if key(HOLDINGS[hid]))


def test_fifteen_allocations_each_sum_to_100():
    assert len(ALLOCS) == 15
    for a in ALLOCS.values():
        assert sum(a.weights().values()) == pytest.approx(100)
        assert a.effective_from == dt.date(2026, 11, 1)


def test_40s_conservative_matches_the_series_example():
    w = ALLOCS["40s-conservative"].weights()
    assert w["us_income"] == 3
    assert w["kr_retail_bond"] + w["kr_treasury_3y"] == 25
    assert w["us_large"] + w["us_dividend"] + w["us_income"] == 35
    assert w["intl_equity"] + w["kr_equity"] == 20


@pytest.mark.parametrize("age,expected", [
    ("20s", {}), ("30s", {}), ("40s", {"conservative": 3}),
    ("50s", {"conservative": 5, "moderate": 3, "aggressive": 2}),
    ("60s", {"conservative": 8, "moderate": 5, "aggressive": 3}),
])
def test_qqqi_tilt_per_age(age, expected):
    for p in Profile:
        assert ALLOCS[f"{age}-{p.value}"].weights().get("us_income", 0) == expected.get(p.value, 0)


@pytest.mark.parametrize("aid", sorted(ALLOCS))
def test_holdings_classes_reproduce_each_heading(aid):
    a = ALLOCS[aid]
    assert by_class(a, lambda h: h.asset_class is AssetClass.EQUITY) == a.heading["equity_pct"]
    assert by_class(a, lambda h: h.asset_class is AssetClass.BOND) == a.heading["bond_pct"]
    assert by_class(a, lambda h: h.asset_class is AssetClass.CASH) == a.heading["cash_pct"]
    assert by_class(a, lambda h: h.usd_exposure) == a.heading["usd_exposure_pct"]


@pytest.mark.parametrize("aid", sorted(ALLOCS))
def test_row_fees_and_yields_reproduce_the_documents_weighted_totals(aid):
    a = ALLOCS[aid]
    fee = sum(r.weight_pct * (r.fee_pct or 0) for r in a.rows) / 100
    yld = sum(r.weight_pct * (r.yield_pct or 0) for r in a.rows) / 100
    assert fee == pytest.approx(a.doc_totals["fee_pct"], abs=0.005 + 1e-9)
    assert yld == pytest.approx(a.doc_totals["yield_pct"], abs=0.05 + 1e-9)


def test_40s_conservative_distribution_and_fee_in_won():
    a = ALLOCS["40s-conservative"]
    principal = 100_000_000
    yld = sum(r.weight_pct * (r.yield_pct or 0) for r in a.rows) / 100
    fee = sum(r.weight_pct * (r.fee_pct or 0) for r in a.rows) / 100
    assert round(yld, 1) == 2.9
    assert round(principal * yld / 100, -4) == 2_880_000
    assert round(principal * fee / 100, -2) == 64_200


def test_treasury_row_is_substituted_but_keeps_the_series_ticker():
    h = HOLDINGS["kr_treasury_3y"]
    assert h.ticker == "114820.KS" and h.series_ticker == "114260.KS"
    assert "114260" in h.match


def test_committed_yaml_matches_a_fresh_extraction():
    if not extract_allocations.DOCS.exists():
        pytest.skip("briefing clone not present")
    assert extract_allocations.main(["--check"]) == 0
