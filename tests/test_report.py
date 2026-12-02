import datetime as dt
import json
import re

import pytest

from paper import guards, report, snapshot
from paper.model import AGES

AGE_WORD = {"20s": "20대", "30s": "30대", "40s": "40대", "50s": "50대", "60s": "60대"}


def _snap(start, through, live):
    sim = snapshot.simulate(start, through, live=live)
    snaps = snapshot.snapshots(sim)
    key = f"{through.year:04d}-{through.month:02d}"
    return json.loads(json.dumps(snaps[key], default=snapshot._json))


@pytest.fixture(scope="module")
def nov():
    return _snap(dt.date(2026, 11, 1), dt.date(2026, 11, 30), live=True)


@pytest.fixture(scope="module")
def built(nov):
    return {age: report.build(nov, age, checks=[]) for age in AGES}


def body(text):
    return text.split("## 부록 C")[0]


def test_every_age_renders_with_no_placeholder_private_term_advice_or_other_age(built):
    for age, (text, facts) in built.items():
        assert guards.problems(text, age) == []
        assert "{{" not in text
        others = [a for a in AGES if a != age]
        assert not any(f"{o}-moderate" in text or AGE_WORD[o] in text for o in others)
        assert len({f.id for f in facts}) == len(facts)
        assert all(f.id.startswith(f"art.age{age[:2]}.") for f in facts)


def test_numbers_match_the_snapshot(nov, built):
    for age, (text, facts) in built.items():
        by_id = {f.id: f for f in facts}
        p = nov["portfolios"][f"{age}-moderate"]
        pre = f"art.age{age[:2]}"
        assert by_id[f"{pre}.moderate.value"].value == round(p["value_krw"])
        assert f"{round(p['value_krw'] / 10_000):,}만원" in body(text)
        assert by_id[f"{pre}.moderate.return_month_krw"].value == round(p["returns"]["month"]["krw"] * 100, 2)
        assert f"{p['returns']['month']['krw'] * 100:+.2f}%" in body(text)
        assert by_id[f"{pre}.fx_close"].value == round(nov["markets"]["fx"]["close"], 2)
        a = p["attribution_month"]
        assert a["local"] + a["fx"] + a["cross"] == pytest.approx(p["returns"]["month"]["krw"], abs=1e-12)
        assert sum(a["by_holding"].values()) == pytest.approx(p["returns"]["month"]["krw"], abs=1e-12)


def test_every_number_in_the_facts_table_is_in_the_json_twin(tmp_path, nov, monkeypatch, chromium):
    monkeypatch.setattr(report, "snapshot_path", lambda month, source="live": tmp_path / "2026-11.json")
    (tmp_path / "2026-11.json").write_text(json.dumps(nov), encoding="utf-8")
    paths = report.write("2026-11", out_dir=tmp_path / "reports")
    assert [p.name for p in paths] == [f"age-portfolio-monthly-{a}-2026-11.md" for a in AGES]
    text = paths[2].read_text(encoding="utf-8")
    twin = json.loads(paths[2].with_suffix(".facts.json").read_text(encoding="utf-8"))
    table_ids = re.findall(r"^\| `(art\.[^`]+)`", text, re.M)
    assert table_ids == [f["id"] for f in twin]


def test_format_lives_only_in_the_template(nov, monkeypatch, tmp_path):
    tpl = (report.TEMPLATES / "age-monthly-report-template.md").read_text(encoding="utf-8")
    (tmp_path / "age-monthly-report-template.md").write_text(tpl.replace("## 슬라이드 2 — 3개 성향 성적표", "## 슬라이드 2 — 이번 달 성적"),
                                                            encoding="utf-8")
    monkeypatch.setattr(report, "TEMPLATES", tmp_path)
    text, _ = report.build(nov, "40s", checks=[])
    assert "## 슬라이드 2 — 이번 달 성적: " in text and "3개 성향 성적표:" not in text


def test_first_month_says_when_money_went_in_and_that_the_series_came_later(built):
    text = built["40s"][0]
    assert "11월 2일에 시작금액과 첫 월 불입" in text
    assert "114260" in text and "114820" in text
    assert "백테스트다." in text and "<!--" not in text
    assert "다음 분기 점검은 2027년 2월 26일 평가" in text


def test_quarterly_month_needs_its_inputs(monkeypatch, tmp_path):
    snap = _snap(dt.date(2026, 8, 1), dt.date(2026, 11, 30), live=False)
    assert snap["policy_comparison"]
    monkeypatch.setattr(report, "INPUTS", tmp_path)
    with pytest.raises(report.ReportError, match="inputs|quarterly"):
        report.build({**snap, "live": True}, "40s", checks=[])
    backtest, _ = report.build(snap, "40s", checks=[])  # 백테스트는 당시 전망 입력 없이 규칙 비교만 싣는다
    assert "백테스트 구간이라" in backtest
    q = {"as_of": "2026-11-30", "fx_outlook_range": "1,300~1,400원", "bok_rate": "2.50%", "fed_rate": "3.75~4.00%",
         "kr_treasury_3y_yield": "2.9%", "outlook_changed": False, "sources": ["예시 출처"],
         "views": [{"side": "A", "summary": "a", "source": "x"}, {"side": "B", "summary": "b", "source": "y"}]}
    text, _ = report.build(snap, "40s", checks=[], quarterly=q)
    assert "### 분기 점검" in text and "분기 고정" in text


def test_incomplete_month_is_refused(nov):
    with pytest.raises(report.ReportError):
        report.build({**nov, "complete": False}, "40s", checks=[])


def test_data_warnings_show_in_the_check_table(nov):
    text, _ = report.build(nov, "40s", checks=[{"date": "2026-11-20", "symbol": "114820.KS",
                                               "kind": "dividend_unconfirmed", "detail": "no source"}])
    assert "국내 분배금 미확인" in text


@pytest.mark.parametrize("word,pair,out", [("1,331.5원", "으로/로", "1,331.5원으로"), ("-0.86%", "이다/다", "-0.86%다"),
                                           ("KODEX 200 (069500)", "이/가", "KODEX 200 (069500)이"),
                                           ("SCHD", "이/가", "SCHD가"), ("서울", "으로/로", "서울로")])
def test_particles_follow_the_last_sound(word, pair, out):
    assert report._j(word, pair) == out


def test_guard_catches_advice_and_private_terms():
    assert guards.problems("지금 매수하세요", "40s")
    assert guards.problems("GitHub에 올렸다", "40s")
    assert guards.problems("30대편 참조", "40s")
    assert not guards.problems("본 자료는 투자 조언이 아닙니다.", "40s")


def test_backtest_report_lists_every_month_and_rebalance():
    sim = snapshot.simulate(dt.date(2026, 8, 1), dt.date(2026, 11, 30))
    snaps = [json.loads(json.dumps(s, default=snapshot._json)) for s in snapshot.snapshots(sim).values()]
    text, facts = report.build_backtest(snaps, "40s")
    assert guards.problems(text, "40s") == []
    for mo in ("2026-08", "2026-09", "2026-10", "2026-11"):
        assert f"| {mo} |" in text
    n = sum(len(s["portfolios"]["40s-moderate"]["month_events"]["rebalances"]) for s in snaps)
    assert {f.id: f.value for f in facts}["art.age40.bt.moderate.rebalances"] == n
    assert "세 가지 한계" in text


def test_ytd_is_merged_with_cumulative_only_in_the_start_year(nov):
    first, _ = report.build(nov, "40s", checks=[])
    assert "누적=연초 대비(원화)" in first and "| 연초 대비(원화) |" not in first
    jan = _snap(dt.date(2025, 12, 1), dt.date(2026, 1, 31), live=False)
    text, facts = report.build(jan, "40s", checks=[])
    by_id = {f.id: f.value for f in facts}
    p = jan["portfolios"]["40s-moderate"]["returns"]
    assert by_id["art.age40.moderate.return_ytd_krw"] == round(p["ytd"]["krw"] * 100, 2)
    assert by_id["art.age40.bench.sp500_krw.ytd"] == round(jan["benchmarks"]["bench-sp500-krw"]["ytd"] * 100, 2)
    assert "연초 대비(원화)" in text and "누적=연초 대비" not in text


def test_attribution_rows_add_up_to_the_month_return(nov):
    p = nov["portfolios"]["40s-aggressive"]
    assert sum(p["attribution_month"]["by_holding"].values()) == pytest.approx(p["returns"]["month"]["krw"], abs=1e-12)
    text, _ = report.build(nov, "40s", checks=[])
    assert "**합계 = 이번 달 수익률**" in text


def test_backtest_months_do_not_fire_the_2026_fx_trigger_and_short_samples_hide_ratios(nov):
    assert nov["live"] is False
    text, _ = report.build(nov, "40s", checks=[])
    assert "트리거 발동" not in text and "발동했다" not in text
    assert "표본 부족" in text  # 한 달 표본에는 샤프·베타·추적오차를 싣지 않는다
    assert "XIRR)은 시작 후 1년이 지나야" in text


def test_monthly_notes_need_a_source(nov, monkeypatch, tmp_path):
    monkeypatch.setattr(report, "MONTHLY_INPUTS", tmp_path)
    (tmp_path / "2026-11.yaml").write_text("notes:\n  - {text: 'FOMC 동결'}\n", encoding="utf-8")
    with pytest.raises(report.ReportError, match="source"):
        report.build(nov, "40s", checks=[])
    (tmp_path / "2026-11.yaml").write_text("notes:\n  - {text: 'FOMC 동결', source: '연준 보도자료 11-18'}\n",
                                           encoding="utf-8")
    text, _ = report.build(nov, "40s", checks=[])
    assert "FOMC 동결 (출처: 연준 보도자료 11-18)" in text
