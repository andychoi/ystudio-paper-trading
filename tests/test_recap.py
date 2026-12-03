import datetime as dt
import json
import re

import pytest

from paper import guards, recap, snapshot
from paper.model import AGES


@pytest.fixture(scope="module")
def snaps():
    sim = snapshot.simulate(dt.date(2026, 5, 1), dt.date(2026, 11, 30))
    out = snapshot.snapshots(sim)
    return [json.loads(json.dumps(out[k], default=snapshot._json)) for k in sorted(out)]


@pytest.fixture(scope="module")
def built(snaps):
    return recap.build(snaps)


def test_renders_eleven_scenes_that_fit_a_slide_with_no_repeated_picture(built):
    text, facts = built
    assert guards.problems(text, None) == []
    assert all(f"## 장면 {i} —" in text for i in range(1, 12))
    story = text.split("## 부록 A")[0]
    for scene in re.split(r"\n## 장면 \d+ — ", story)[1:]:
        rows = 0
        for line in scene.splitlines() + [""]:
            if line.startswith("|") and not line.startswith("|---"):
                rows += 1
            else:
                assert rows <= 8, scene[:60]
                rows = 0
    pictures = re.findall(r"\*\*그림\.\*\* `([^`]+)`", story)
    assert len(pictures) == len(set(pictures))
    assert len({f.id for f in facts}) == len(facts)


def test_numbers_come_from_the_last_month(snaps, built):
    by_id = {f.id: f.value for f in built[1]}
    last = snaps[-1]
    cum = [p["returns"]["cumulative"]["krw"] for p in last["portfolios"].values()]
    assert by_id["art.recap.cum_krw.max"] == round(100 * max(cum), 2)
    assert by_id["art.recap.bench.sp500_krw.cum"] == round(100 * last["benchmarks"]["bench-sp500-krw"]["cumulative"], 2)
    for a in AGES:
        assert f"art.recap.age{a[:2]}.moderate.cum_krw" in by_id
    assert "| 2026-05 |" in built[0] and "| 2026-11 |" in built[0]


def test_extreme_months_cite_only_verified_events(snaps, monkeypatch):
    def research(month, root=None):
        return {"events": [{"id": "s1", "summary": "사건 요약이다.", "publisher": "CNBC", "title": "t", "url": "https://www.cnbc.com/x",
                            "published": f"{month}-10", "excerpt": "An excerpt that is long enough."}], "calendar": [], "views": []}
    monkeypatch.setattr(recap, "load_research", research)
    text, _ = recap.build(snaps)
    scene = text.split("## 장면 4 —")[1].split("## 장면 5 —")[0]
    assert "사건 요약이다. ⚠️ 보도 (출처: " in scene
    assert re.search(r"\| 2026-\d\d\.s1 \| CNBC \|", text)


def test_the_recap_reads_nothing_after_its_base_date(snaps):
    """8월 말에서 끊은 재생으로 만든 총정리와, 전체 재생의 8월까지로 만든 총정리가 같다."""
    sim = snapshot.simulate(dt.date(2026, 5, 1), dt.date(2026, 8, 31))
    out = snapshot.snapshots(sim)
    cut = [json.loads(json.dumps(out[k], default=snapshot._json)) for k in sorted(out)]
    assert recap.build(cut) == recap.build([s for s in snaps if s["month"] <= "2026-08"])
