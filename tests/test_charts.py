import copy
import datetime as dt
import json

import pytest

from paper import charts, snapshot
from paper.model import AGES, Profile

MONTHS = ("2026-08", "2026-09", "2026-10", "2026-11")


@pytest.fixture(scope="module")
def snaps():
    sim = snapshot.simulate(dt.date(2026, 8, 1), dt.date(2026, 11, 30))
    return [json.loads(json.dumps(s, default=snapshot._json)) for s in snapshot.snapshots(sim).values()]


@pytest.fixture
def snap_dir(tmp_path, snaps):
    d = tmp_path / "snapshots"
    d.mkdir()
    for s in snaps:
        (d / f"{s['month']}.json").write_text(json.dumps(s), encoding="utf-8")
    return d


def test_series_carries_the_snapshot_numbers_month_by_month(snaps):
    ages = charts.series(snaps)
    for age in AGES:
        s = ages[age]
        assert s.months == MONTHS
        for p in charts.PROFILES:
            for i, snap in enumerate(snaps):
                row = snap["portfolios"][f"{age}-{p.value}"]
                assert s.profiles[p].value[i] == row["value_krw"]
                assert s.profiles[p].contributed[i] == row["contributed_krw"]
                assert s.profiles[p].classes["equity"][i] == pytest.approx(
                    row["value_krw"] * row["classes"]["equity"]["actual_pct"] / 100)
                stack = sum(s.profiles[p].classes[c][i] for c in charts.CLASSES)
                assert stack == pytest.approx(row["value_krw"], abs=0.01)


def test_load_spans_start_month_through_report_month_and_needs_every_month(snap_dir):
    assert [s["month"] for s in charts.load(snap_dir, "2026-09", "2026-10")] == ["2026-09", "2026-10"]
    assert [s["month"] for s in charts.load(snap_dir, "2026-08", "2026-11")] == list(MONTHS)
    (snap_dir / "2026-09.json").unlink()
    with pytest.raises(charts.ChartError, match="2026-09"):
        charts.load(snap_dir, "2026-08", "2026-11")




def test_live_marker_only_when_the_switch_is_inside_the_range(snaps):
    assert not any(s["live"] for s in snaps)
    backtest = charts.render(charts.series(snaps)["40s"], "40대")
    assert all(">라이브<" not in svg for svg in backtest.values())
    assert all("전 구간이 배분안을 과거에 적용한 백테스트" in svg for svg in backtest.values())

    mixed = copy.deepcopy(snaps)
    for s in mixed[2:]:
        s["live"] = True
    s = charts.series(mixed)["40s"]
    assert s.switch == 2
    for svg in charts.render(s, "40대").values():
        assert svg.count(">라이브<") == svg.count(">백테스트<") >= 1
        assert "점선 왼쪽은" in svg

    live = copy.deepcopy(snaps)
    for s in live:
        s["live"] = True
    assert charts.series(live)["40s"].switch is None
    assert all(">라이브<" not in svg for svg in charts.render(charts.series(live)["40s"], "40대").values())


def test_one_contribution_line_when_the_three_plans_paid_in_the_same(snaps):
    same = charts.value_svg(charts.series(snaps)["40s"], "40대")
    assert same.count("stroke-dasharray=\"6 4\"") == 1 and "보수안 누적 불입" not in same

    apart = copy.deepcopy(snaps)
    apart[-1]["portfolios"]["40s-aggressive"]["contributed_krw"] += 1_000_000
    s = charts.series(apart)["40s"]
    assert s.shared_contribution is None
    svg = charts.value_svg(s, "40대")
    assert svg.count("stroke-dasharray=\"6 4\"") == 3
    assert all(f"{charts.PROFILE_LABEL[p]} 누적 불입" in svg for p in Profile)

