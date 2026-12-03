import copy
import datetime as dt
import json
import re
import struct
import xml.etree.ElementTree as ET

import pytest

from paper import charts, guards, quarterly, report, snapshot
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


def _write_snaps(d, snaps):
    d.mkdir(parents=True)
    for s in snaps:
        (d / f"{s['month']}.json").write_text(json.dumps(s), encoding="utf-8")
    return d


@pytest.fixture(scope="module")
def long_snaps():
    sim = snapshot.simulate(dt.date(2025, 1, 1), dt.date(2026, 11, 30))
    return [json.loads(json.dumps(s, default=snapshot._json)) for s in snapshot.snapshots(sim).values()]


@pytest.fixture(scope="module")
def written(tmp_path_factory, long_snaps, chromium):
    root = tmp_path_factory.mktemp("long")
    return root, quarterly.write("2026-11", out_dir=root / "reports", snap_dir=_write_snaps(root / "snapshots", long_snaps))


def _links(path):
    return re.findall(r"!\[([^\]]+)\]\(([^)]+)\)", path.read_text(encoding="utf-8"))


def test_one_year_series_is_the_13_month_ends_through_the_report_month(long_snaps):
    assert [p.suffix for p in charts.periods("2025-01", "2026-11")] == ["", "-1y"]
    year = charts.periods("2025-01", "2026-11")[1]
    assert (year.first, year.last) == ("2025-11", "2026-11")
    s = charts.series(long_snaps)["40s"].since(year.first)
    by_month = {snap["month"]: snap for snap in long_snaps}
    assert s.months == ("2025-11", "2025-12", *(f"2026-{m:02d}" for m in range(1, 12)))
    for p in charts.PROFILES:
        for i, mo in enumerate(s.months):
            row = by_month[mo]["portfolios"][f"40s-{p.value}"]
            assert s.profiles[p].value[i] == row["value_krw"]
            assert s.profiles[p].contributed[i] == row["contributed_krw"]
            assert sum(s.profiles[p].classes[c][i] for c in charts.CLASSES) == pytest.approx(row["value_krw"], abs=0.01)


def _y_ticks(svg):
    """세로축 눈금 라벨(왼쪽 끝 정렬 x=68)을 원 단위 숫자로."""
    labels = re.findall(r'<text x="68.0" y="[\d.]+" font-size="12" fill="[^"]+" text-anchor="end">([^<]+)</text>', svg)
    unit = {"억": 1e8, "만": 1e4}
    return [0.0 if t == "0" else float(t[:-1].replace(",", "")) * unit[t[-1]] for t in labels]


def test_one_year_value_chart_scales_its_axis_to_its_own_range(long_snaps):
    s = charts.series(long_snaps)["40s"]
    svgs = charts.render(s, "40대")
    year = s.since("2025-11")
    data = [v for p in charts.PROFILES for v in (*year.profiles[p].value, *year.profiles[p].contributed)]
    full_ticks, year_ticks = _y_ticks(svgs["value"]), _y_ticks(svgs["value-1y"])
    assert min(year_ticks) <= min(data) and max(year_ticks) >= max(data)
    assert min(year_ticks) > min(full_ticks), "최근 1년 축은 전체 기간의 바닥에서 시작하지 않는다"
    assert "최근 1년" in svgs["value-1y"] and "2025년 11월 ~ 2026년 11월" in svgs["value-1y"]
    assert "전체 기간" in svgs["value"] and "2025년 1월 ~ 2026년 11월" in svgs["value"]


def test_quarterly_report_links_full_then_one_year_charts_and_publishes_exactly_those(written):
    _, paths = written
    for age, path in zip(AGES, paths):
        text = path.read_text(encoding="utf-8")
        links = _links(path)
        assert [target for _, target in links] == [f"age-portfolio-quarterly-{age}-2026-11-{k}.svg"
                                                   for k in ("value", "value-1y", "composition", "composition-1y")]
        scene2 = text[text.index("## 장면 2"):text.index("## 장면 3")]
        scene5 = text[text.index("## 장면 5"):text.index("## 장면 6")]
        assert [t for _, t in links[:2]] == re.findall(r"\]\(([^)]+\.svg)\)", scene2)
        assert [t for _, t in links[2:]] == re.findall(r"\]\(([^)]+\.svg)\)", scene5)
        for (alt_text, target), span in zip(links, ["전체 기간, 2025년 1월 ~ 2026년 11월", "최근 1년, 2025년 11월 ~ 2026년 11월"] * 2):
            assert report.AGE_LABEL[age] in alt_text and span in alt_text
            svg = (path.parent / target).read_text(encoding="utf-8")
            root = ET.fromstring(svg)
            assert root.get("role") == "img"
            assert span.split(",")[0] in root.find("{http://www.w3.org/2000/svg}title").text
            assert root.find("{http://www.w3.org/2000/svg}desc").text
            assert "가상투자" in svg and "자료:" in svg
            assert guards.problems(svg, age) == []
        assert {p.name for p in quarterly.outputs(path)} == {
            path.name, path.with_suffix(".facts.json").name,
            *(n for _, t in links for n in (t, t.removesuffix(".svg") + ".png"))}
    published = {f for p in paths for f in quarterly.outputs(p)}
    assert set(paths[0].parent.iterdir()) == published, "임시 .render.html이나 다른 파일이 남지 않는다"


def test_each_chart_also_comes_as_a_1920x1080_png_drawn_from_its_960x540_svg(written):
    _, paths = written
    for path in paths:
        for f in quarterly.outputs(path):
            if f.suffix != ".svg":
                continue
            svg = ET.parse(f).getroot()
            assert (svg.get("width"), svg.get("height"), svg.get("viewBox")) == ("960", "540", "0 0 960 540")
            data = f.with_suffix(".png").read_bytes()
            assert data.startswith(b"\x89PNG\r\n\x1a\n")
            width, height = struct.unpack(">II", data[16:24])  # IHDR
            assert (width, height) == (1920, 1080)


def test_regenerating_gives_identical_bytes(written, long_snaps):
    root, a = written
    b = quarterly.write("2026-11", out_dir=root / "again", snap_dir=root / "snapshots")
    for pa, pb in zip(a, b):
        fa, fb = quarterly.outputs(pa), quarterly.outputs(pb)
        assert [f.name for f in fa] == [f.name for f in fb] and len(fa) == 10
        for x, y in zip(fa, fb):
            assert x.read_bytes() == y.read_bytes(), x.name


def test_short_history_gets_no_separate_one_year_chart(tmp_path, snaps, snap_dir, chromium):
    assert charts.periods("2026-08", "2026-11") == [charts.Period("", "전체 기간", "2026-08", "2026-11")]
    assert charts.periods("2025-11", "2026-11")[1:] == [], "13개 월말이면 최근 1년 창이 전체 기간과 같다"
    assert charts.series(snaps)["40s"].since("2025-11").months == MONTHS, "창이 시작 월보다 앞이면 시작 월에서 자른다"
    paths = quarterly.write("2026-11", out_dir=tmp_path / "reports", snap_dir=snap_dir)
    for age, path in zip(AGES, paths):
        links = _links(path)
        assert [t for _, t in links] == [f"age-portfolio-quarterly-{age}-2026-11-{k}.svg" for k in ("value", "composition")]
        assert all("전체 기간, 2026년 8월 ~ 2026년 11월" in a for a, _ in links)
    assert not any("-1y" in f.name for f in (tmp_path / "reports" / "2026").iterdir())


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
    same = charts.value_svg(charts.series(snaps)["40s"], "40대", "전체 기간")
    assert same.count("stroke-dasharray=\"6 4\"") == 1 and "보수안 누적 불입" not in same

    apart = copy.deepcopy(snaps)
    apart[-1]["portfolios"]["40s-aggressive"]["contributed_krw"] += 1_000_000
    s = charts.series(apart)["40s"]
    assert s.shared_contribution is None
    svg = charts.value_svg(s, "40대", "전체 기간")
    assert svg.count("stroke-dasharray=\"6 4\"") == 3
    assert all(f"{charts.PROFILE_LABEL[p]} 누적 불입" in svg for p in Profile)



def test_one_year_chart_marks_the_live_switch_only_when_it_falls_inside_the_year(long_snaps):
    def render_live_from(month):
        snaps = copy.deepcopy(long_snaps)
        for snap in snaps:
            snap["live"] = snap["month"] >= month
        return charts.render(charts.series(snaps)["40s"], "40대")

    inside = render_live_from("2026-03")
    assert all(svg.count(">라이브<") == svg.count(">백테스트<") >= 1 for svg in inside.values())
    before = render_live_from("2025-06")
    assert before["value"].count(">라이브<") >= 1 and before["composition"].count(">라이브<") >= 1
    for k in ("value-1y", "composition-1y"):
        assert ">라이브<" not in before[k] and "백테스트" not in before[k]
