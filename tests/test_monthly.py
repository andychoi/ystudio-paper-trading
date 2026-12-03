import datetime as dt
import json
import re

import pytest

from paper import guards, monthly, snapshot, story
from paper.model import AGES


@pytest.fixture(scope="module")
def snaps():
    sim = snapshot.simulate(dt.date(2026, 7, 1), dt.date(2026, 11, 30), live=True)
    out = snapshot.snapshots(sim)
    return [json.loads(json.dumps(out[k], default=snapshot._json)) for k in sorted(out)]


@pytest.fixture(scope="module")
def built(snaps):
    return monthly.build(snaps, checks=[])


def story_part(text):
    return text.split("## 부록 A")[0]


def test_renders_eleven_scenes_with_no_placeholder_private_term_or_advice(built):
    text, facts = built
    assert guards.problems(text, None) == []
    assert all(f"## 장면 {i} —" in text for i in range(1, 12))
    assert len({f.id for f in facts}) == len(facts)
    assert all(f.id.startswith("art.pm.") for f in facts)


def test_scene_tables_fit_a_mobile_slide(built):
    """ystudio mobile 프리셋은 표 7행까지다. 부록은 장면이 아니라 제외한다."""
    for scene in re.split(r"\n## 장면 \d+ — ", story_part(built[0]))[1:]:
        rows = 0
        for line in scene.splitlines() + [""]:
            if line.startswith("|") and not line.startswith("|---"):
                rows += 1
            else:
                assert rows <= 8, scene[:60]  # 머리글 1행 + 데이터 7행
                rows = 0


def test_heatmap_numbers_come_from_the_snapshot(snaps, built):
    by_id = {f.id: f for f in built[1]}
    last = snaps[-1]
    for age in AGES:
        p = last["portfolios"][f"{age}-moderate"]
        assert by_id[f"art.pm.age{age[:2]}.moderate.return_month_krw"].value == round(100 * p["returns"]["month"]["krw"], 2)


def test_message_is_the_lead_story_claim(snaps, built):
    lead = story.rank(snaps)[0]
    text = built[0]
    message = text.split("## 이번 달의 주장\n\n")[1].split("\n")[0]
    assert lead.kind in story.KINDS
    assert message and message in text.split("## 장면 1 —")[1].split("## 장면 2 —")[0]


def _fake(fx_pp):
    """환율 몫만 다른 15개 계좌 스냅샷."""
    ports = {f"{a}-{p.value}": {"attribution_month": {"fx": fx_pp / 100, "cross": 0.0}} for a in AGES for p in story.PROFILES}
    return {"portfolios": ports}


def test_salience_divides_by_the_typical_size_with_a_floor():
    quiet = [_fake(0.2)] * 3
    assert story.salience("fx_drag", quiet + [_fake(1.0)]) == pytest.approx((1.0, 1.0 / 0.5))
    loud = [_fake(2.0)] * 4
    assert story.salience("fx_drag", loud + [_fake(1.0)]) == pytest.approx((1.0, 1.0 / 2.0))


def test_a_story_that_led_last_month_is_discounted():
    snaps = [_fake(0.2)] * 3 + [_fake(-1.0), _fake(1.0)]  # 환율 몫 방향이 바뀌었다
    size, sal = story.salience("fx_drag", snaps)
    assert sal == pytest.approx(1.0 / 0.5 * story.REPEAT_DISCOUNT)


def test_an_fx_trend_in_the_same_direction_is_not_discounted():
    snaps = [_fake(0.2)] * 3 + [_fake(-1.0), _fake(-1.0)]
    size, sal = story.salience("fx_drag", snaps)
    assert sal == pytest.approx(1.0 / 0.5)


def _month(fx_change, fx_pp, ret_pct, kr_weight=10.0, kospi=0.0):
    ports = {f"{a}-{p.value}": {"attribution_month": {"fx": fx_pp / 100, "cross": 0.0},
                                "returns": {"month": {"krw": ret_pct / 100}},
                                "weights": {"kr_equity": {"actual_pct": kr_weight}}} for a in AGES for p in story.PROFILES}
    return {"portfolios": ports, "markets": {"fx": {"change": fx_change}, "indices": {"^KS11": {"change": kospi}}}}


def test_fx_streak_counts_months_in_the_same_direction():
    snaps = [_month(0.01, 0, 0), _month(-0.07, 0, 0), _month(-0.05, 0, 0)]
    n, cum = story.fx_streak(snaps)
    assert n == 2 and cum == pytest.approx(0.93 * 0.95 - 1)
    assert story.fx_streak(snaps[:2])[0] == 1


def test_index_shock_is_sized_by_what_the_accounts_hold():
    snap = _month(0.0, 0.0, 0.0, kr_weight=4.0, kospi=-0.22)
    assert story.m_index_shock(snap) == pytest.approx(22 * 0.04)  # KOSPI -22%라도 4%만 담았으면 0.88%p


def test_the_factor_that_drove_most_of_the_month_leads():
    snap = _month(-0.07, -4.9, -6.0)
    C = story.Candidate
    assert story.dominant(C("fx_drag", 4.9, 2.0), snap)
    assert not story.dominant(C("age_contrast", 4.9, 2.0), snap)  # 계좌 간 차이는 그달 손익이 아니다
    assert not story.dominant(C("fx_drag", 1.5, 2.0), snap)  # 2%p 미만
    flip = _month(-0.05, -3.5, -1.6)  # 달러로는 올랐는데 원화로는 내린 달
    assert story.dominant(C("fx_drag", 3.5, 1.0), flip)


def test_pick_skips_fixed_scenes_and_repeated_pictures():
    C = story.Candidate
    ranked = [C("bench_gap", 1, 9), C("drawdown", 1, 8), C("profile_spread", 1, 7), C("fx_drag", 1, 6), C("age_contrast", 1, 5)]
    got = [c.kind for c in story.pick(ranked, 3, {"heatmap-wide"})]
    assert got == ["drawdown", "fx_drag", "age_contrast"]  # profile_spread는 drawdown과 같은 그림이다


def test_research_uses_only_verified_items(tmp_path):
    (tmp_path / "2026-11.yaml").write_text(
        "events:\n  - {id: s1, verified: true, summary: a}\n  - {id: s2, verified: false, summary: b}\ncalendar: []\n",
        encoding="utf-8")
    got = monthly.load_research("2026-11", tmp_path)
    assert [e["id"] for e in got["events"]] == ["s1"]
    assert monthly.load_research("2026-10", tmp_path) is None


def test_verified_events_render_with_source_ids_and_cache_moves(snaps):
    d = dt.date
    research = {"events": [{"id": "s1", "date": "2026-11-18", "market": "us", "summary": "미국 연준이 기준금리를 동결했다.",
                            "publisher": "CNBC", "title": "Fed holds", "url": "https://www.cnbc.com/a", "published": "2026-11-18",
                            "excerpt": "The Fed held rates steady."},
                           {"id": "s2", "date": "2026-11-30", "market": "kr", "summary": "코스피가 내렸다.",
                            "publisher": "CNBC", "title": "Kospi", "url": "https://www.cnbc.com/c", "published": "2026-11-30",
                            "excerpt": "The Kospi fell on Monday."}],
                "calendar": [{"id": "c1", "date": "2026-12-10", "what": "미국 연준 통화정책회의", "publisher": "CNBC",
                              "title": "Calendar", "url": "https://www.cnbc.com/b", "published": "2026-11-20",
                              "excerpt": "The next meeting is Dec. 10."}]}
    prices = {"^GSPC": {d(2026, 11, 17): 100.0, d(2026, 11, 18): 101.0, d(2026, 11, 19): 99.99},
              "^IXIC": {d(2026, 11, 17): 100.0, d(2026, 11, 18): 102.0},
              "^KS11": {d(2026, 11, 18): 100.0, d(2026, 11, 27): 100.0, d(2026, 11, 30): 97.0, d(2026, 12, 1): 90.0}}
    text, facts = monthly.build(snaps, research=research, checks=[], prices=prices)
    assert "미국 연준이 기준금리를 동결했다. ⚠️ 보도 (출처: s1) S&P 500 그날 +1.00%·다음 거래일 -1.00%, 나스닥 종합 그날 +2.00%." in text
    # 미국 사건에 KOSPI를 붙이지 않고, 기준일(11-30) 뒤인 12-01 KOSPI는 싣지 않는다
    assert "코스피가 내렸다. ⚠️ 보도 (출처: s2) KOSPI 그날 -3.00%." in text
    assert "미국 연준 통화정책회의 ⚠️ 일정 보도 (출처: c1)" in text
    assert {f.id: f.value for f in facts}["art.pm.event.s1.gspc.next"] == -1.0
    assert "https://www.cnbc.com/a" in text.split("### 출처")[1]


def test_an_fx_event_shows_the_won_move_from_the_raw_naver_series(snaps):
    d = dt.date
    research = {"events": [{"id": "s1", "date": "2026-11-18", "market": "fx", "summary": "원화가 달러 대비 크게 강세를 보였다.",
                            "publisher": "CNBC", "title": "Won", "url": "https://www.cnbc.com/w", "published": "2026-11-18",
                            "excerpt": "The won rallied."}]}
    prices = {"USDKRW": {d(2026, 11, 17): 1400.0, d(2026, 11, 18): 1372.0, d(2026, 11, 19): 1385.72}}
    text, facts = monthly.build(snaps, research=research, checks=[], prices=prices)
    assert "원화가 달러 대비 크게 강세를 보였다. ⚠️ 보도 (출처: s1) 원/달러 그날 -2.00%·다음 거래일 +1.00%." in text
    assert "KOSPI 그날" not in text.split("## 장면 3 —")[1].split("## 장면 4 —")[0]
    assert {f.id: f.basis for f in facts}["art.pm.event.s1.usdkrw.day"].startswith("네이버 원/달러")
