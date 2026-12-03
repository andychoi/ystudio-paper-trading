"""백테스트는 기준일(월말) 뒤의 데이터를 보지 않는다. 그달 말에서 끊은 재생과 전체 재생이 같은 스냅샷·같은 리포트를 내야 한다."""
import datetime as dt
import json

from paper import monthly, quarterly, snapshot


def _snaps(through):
    sim = snapshot.simulate(dt.date(2026, 5, 1), through)
    out = snapshot.snapshots(sim)
    return [json.loads(json.dumps(out[k], default=snapshot._json)) for k in sorted(out)]


def test_a_month_reads_the_same_whether_or_not_later_days_exist():
    full = _snaps(dt.date(2026, 11, 30))
    cut = _snaps(dt.date(2026, 8, 31))
    assert [s["month"] for s in cut] == ["2026-05", "2026-06", "2026-07", "2026-08"]
    assert full[3] == cut[3]  # 8월은 분기 점검월이라 다음 달 실행 예정 리밸런싱이 걸려 있다
    assert full[3]["portfolios"]["40s-moderate"]["pending_rebalances"]
    assert monthly.build(full[:4], checks=[]) == monthly.build(cut, checks=[])
    assert quarterly.build(full[:4], "40s", checks=[]) == quarterly.build(cut, "40s", checks=[])
