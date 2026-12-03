import datetime as dt
import json
import re

import pytest

from paper import guards, quarterly, report, snapshot
from paper.model import AGES

AGE_WORD = {"20s": "20대", "30s": "30대", "40s": "40대", "50s": "50대", "60s": "60대"}


@pytest.fixture(scope="module")
def snaps():
    sim = snapshot.simulate(dt.date(2026, 7, 1), dt.date(2026, 11, 30))
    return [json.loads(json.dumps(s, default=snapshot._json)) for s in snapshot.snapshots(sim).values()]


@pytest.fixture(scope="module")
def built(snaps):
    return {age: quarterly.build(snaps, age, checks=[]) for age in AGES}


def story_part(text):
    return text.split("## 부록 A")[0]


def test_every_age_renders_ten_scenes_with_only_its_own_numbers(built):
    for age, (text, facts) in built.items():
        assert guards.problems(text, age) == []
        assert all(f"## 장면 {i} —" in text for i in range(1, 11))
        others = [a for a in AGES if a != age]
        assert not any(f"{o}-moderate" in text or AGE_WORD[o] in text for o in others)
        assert len({f.id for f in facts}) == len(facts)
        assert all(f.id.startswith(f"art.age{age[:2]}.") for f in facts)


def test_quarter_is_the_three_months_ending_at_the_review(snaps, built):
    text, facts = built["40s"]
    assert "2026년 9월 ~ 11월" in text
    months = [s for s in snaps if s["month"] in ("2026-09", "2026-10", "2026-11")]
    want = 1.0
    for s in months:
        want *= 1 + s["portfolios"]["40s-moderate"]["returns"]["month"]["krw"]
    assert {f.id: f.value for f in facts}["art.age40.moderate.q_krw"] == round(100 * (want - 1), 2)
    assert "| 2026-08 |" not in text and "| 2026-09 |" in text


def test_scene_tables_fit_a_mobile_slide_and_pictures_do_not_repeat(built):
    for text, _ in built.values():
        part = story_part(text)
        for scene in re.split(r"\n## 장면 \d+ — ", part)[1:]:
            rows = 0
            for line in scene.splitlines() + [""]:
                if line.startswith("|") and not line.startswith("|---"):
                    rows += 1
                else:
                    assert rows <= 8, scene[:60]
                    rows = 0
        pictures = re.findall(r"\*\*그림\.\*\* `([^`]+)`", part)
        assert len(pictures) == len(set(pictures))


def test_quarterly_pnl_rows_add_up_to_the_quarter_money(snaps, built):
    q = quarterly.Quarter(snaps, "40s")
    by_id = {f.id: f.value for f in built["40s"][1]}
    pnl = q.pnl(quarterly.Profile.MODERATE)
    top = max((h for h in pnl if f"art.age40.moderate.q_pnl.{h}" in by_id), key=lambda h: abs(pnl[h]))
    assert by_id[f"art.age40.moderate.q_pnl.{top}"] == round(pnl[top])


def test_rebalance_estimate_never_sells_a_row_the_engine_cannot_sell(built):
    holdings = quarterly.load_holdings()
    frozen = [h.name for h in holdings.values() if not h.sellable]
    for text, _ in built.values():
        scene8 = text.split("## 장면 8 —")[1].split("## 장면 9 —")[0]
        for name in frozen:
            assert f"파는 행은 {name}" not in scene8


def _rates():
    d = dt.date
    return {"KROCRT=ECIX": {d(2026, 8, 27): 2.5, d(2026, 11, 26): 2.75}, "USFOMC=ECIX": {d(2026, 7, 30): 4.0},
            "KR3YT=RR": {d(2026, 8, 29): 2.9, d(2026, 11, 30): 3.6, d(2026, 12, 15): 9.9},
            "fx": {d(2026, 9, 1): 1390.0, d(2026, 10, 15): 1450.0, d(2026, 11, 30): 1400.0, d(2026, 12, 15): 2000.0}}


_SRC = {"publisher": "CNBC", "title": "Outlook", "url": "https://www.cnbc.com/a", "published": "2026-10-01",
        "excerpt": "Strategists see room for stocks to run."}
VIEWS = {"views": [{"id": "v1", "side": "risk_on", "summary": "한 운용사는 실적 개선을 근거로 주식 비중 유지를 권했다.", **_SRC},
                   {"id": "v2", "side": "risk_off", "summary": "한 증권사는 금리 상승을 근거로 방어를 권했다.", **_SRC}]}


def test_outlook_needs_no_hand_input_and_reads_nothing_after_the_base_date(snaps):
    text, facts = quarterly.build(snaps, "40s", checks=[], research=VIEWS, rates=_rates())
    scene = text.split("## 장면 7 —")[1].split("## 장면 8 —")[0]
    by_id = {f.id: f.value for f in facts}
    assert by_id["art.age40.premise.kr3y.now"] == 3.6 and by_id["art.age40.premise.kr3y.change"] == 0.7
    assert by_id["art.age40.premise.fx.high"] == 1450.0  # 12월 값(기준일 뒤)은 범위에 들어가지 않는다
    assert "한국은행 기준금리 인상" in scene and "한국 국채 3년 금리 상승" in scene
    assert "| 미국 연준 정책금리 | 4.00% | 4.00% (2026년 7월 30일 결정) | 결정 없음 |" in scene
    assert "주식에 우호적인 견해.** 한 운용사는" in scene and "(출처: v2)" in scene
    assert "트리거는 2026년 11월 기준이라 백테스트 구간에는 적용하지 않는다" in scene


def test_a_decision_inside_the_quarter_counts_even_when_the_start_is_unknown(snaps):
    rates = {"KROCRT=ECIX": {dt.date(2026, 11, 25): 3.0, dt.date(2026, 11, 26): 3.25}}
    text, _ = quarterly.build(snaps, "40s", checks=[], rates=rates)
    scene = text.split("## 장면 7 —")[1].split("## 장면 8 —")[0]
    assert "| 한국은행 기준금리 | 기록 없음 | 3.25% (2026년 11월 26일 결정) | +0.25%p |" in scene
    assert "전제 변화 있음, 한국은행 기준금리 인상" in text


def test_outlook_says_what_it_does_not_know(snaps):
    text, _ = quarterly.build(snaps, "40s", checks=[])
    scene = text.split("## 장면 7 —")[1].split("## 장면 8 —")[0]
    assert "| 한국은행 기준금리 | 기록 없음 | 기록 없음 | - |" in scene
    assert "검증을 통과한 기사가 없어 싣지 않는다" in scene


def test_only_review_months_get_quarterly_reports(snaps, tmp_path):
    d = tmp_path / "snapshots"
    d.mkdir()
    for s in snaps:
        (d / f"{s['month']}.json").write_text(json.dumps(s), encoding="utf-8")
    assert quarterly.write("2026-10", out_dir=tmp_path / "r", snap_dir=d) == []
    with pytest.raises(report.ReportError, match="분기 점검월"):
        quarterly.build(snaps[:-1], "40s", checks=[])


def test_incomplete_month_is_refused(snaps):
    with pytest.raises(report.ReportError):
        quarterly.build([*snaps[:-1], {**snaps[-1], "complete": False}], "40s", checks=[])


def test_data_warnings_show_in_the_check_table(snaps):
    text, _ = quarterly.build(snaps, "40s", checks=[{"date": "2026-11-20", "symbol": "114820.KS",
                                                     "kind": "dividend_unconfirmed", "detail": "no source"}])
    assert "국내 분배금 미확인" in text


def test_every_number_in_the_facts_table_is_in_the_json_twin(snaps, tmp_path, chromium):
    d = tmp_path / "snapshots"
    d.mkdir()
    for s in snaps:
        (d / f"{s['month']}.json").write_text(json.dumps(s), encoding="utf-8")
    paths = quarterly.write("2026-11", out_dir=tmp_path / "reports", snap_dir=d)
    assert [p.name for p in paths] == [f"age-portfolio-quarterly-{a}-2026-11.md" for a in AGES]
    text = paths[2].read_text(encoding="utf-8")
    twin = json.loads(paths[2].with_suffix(".facts.json").read_text(encoding="utf-8"))
    assert re.findall(r"^\| `(art\.[^`]+)`", text, re.M) == [f["id"] for f in twin]
