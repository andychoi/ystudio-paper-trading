"""월 1회 배치. fetch → 재생 → 전월 리포트 → 게시. 몇 번을 돌려도 같은 결과로 수렴한다.

매일 돌릴 필요가 없다. 엔진은 매번 시작일부터 일별 종가로 다시 계산하고, 그날 판정은 그날까지의 종가만 쓴다.
launchd는 매월 2일과 3일 14:30(로컬)에 부른다. 3일은 2일에 종가가 덜 확정됐거나 실패했을 때를 위한 재시도다.
"""
from __future__ import annotations

import datetime as dt
import json
import traceback
from pathlib import Path

from paper import market, monthly, publish, report, research, snapshot

LOGS = snapshot.ROOT / "out" / "logs"


class Log:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path

    def __call__(self, msg: str) -> None:
        line = f"{dt.datetime.now().isoformat(timespec='seconds')} {msg}"
        print(line)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")


def previous_month(today: dt.date) -> str:
    first = today.replace(day=1) - dt.timedelta(days=1)
    return f"{first.year:04d}-{first.month:02d}"


def run(now: dt.datetime | None = None, fetch=market.fetch, out_dir: Path = snapshot.ROOT / "out" / "live",
        reports_dir: Path = report.REPORTS, briefing_dir: Path | None = None, push: bool | None = None,
        log: Log | None = None, research_fn=research.run_month) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc)
    log = log or Log(LOGS / f"{now.astimezone().date().isoformat()}.log")
    assumptions = snapshot.load_assumptions()
    cfg = assumptions["publish"]
    briefing_dir = briefing_dir or Path(cfg["briefing_dir"]).expanduser()
    push = cfg["push"] if push is None else push
    month = previous_month(now.astimezone().date())
    result = {"month": month, "reports": [], "publish": None, "status": "ok"}

    try:
        summary = fetch(now)
        log("fetch ok " + " ".join(f"{s}={v['last']}" for s, v in summary.items()))
    except Exception as e:  # Yahoo가 막혀도 캐시로 재생은 한다. 월말이 미확정이면 아래에서 멈춘다
        log(f"fetch failed {type(e).__name__}: {e}")

    sim = snapshot.simulate(assumptions["start_date"], live=True)
    snapshot.write(sim, out_dir)
    log(f"replay ok start={sim['start']} end={sim['end']} cutoff={sim['cutoff']}")

    path = out_dir / "snapshots" / f"{month}.json"
    if not path.exists() or not json.loads(path.read_text(encoding="utf-8"))["complete"]:
        log(f"report skipped: {month} 월말 종가가 아직 확정되지 않았다 (cutoff {sim['cutoff']})")
        result["status"] = "not_ready"
        return result
    result["research"] = research_fn(month, json.loads(path.read_text(encoding="utf-8")), log=log)
    try:
        paths = monthly.write_all(month, out_dir=reports_dir, snap_path=path)
    except report.ReportError as e:
        log(f"report failed: {e}")
        result["status"] = "report_failed"
        return result
    result["reports"] = [str(p) for p in paths]
    log(f"report ok {month} " + " ".join(p.name for p in paths))

    files = [f for p in paths for f in monthly.files_of(p)]
    try:
        result["publish"] = publish.publish(files, briefing_dir / month[:4], f"age-planning monthly {month}", push=push)
    except publish.PublishError as e:
        log(f"publish failed: {e}")
        result["status"] = "publish_failed"
        return result
    pub = result["publish"]
    log(f"publish {'commit ' + pub['commit'] if pub['commit'] else 'no change'} "
        f"files={len(pub['changed'])} pushed={pub['pushed']}")
    return result


def main() -> int:
    try:
        r = run()
    except Exception:
        Log(LOGS / f"{dt.date.today().isoformat()}.log")("run crashed\n" + traceback.format_exc())
        return 1
    return 0 if r["status"] in ("ok", "not_ready") else 1
