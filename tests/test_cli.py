import datetime as dt
import subprocess

import pytest

from paper import batch, publish


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def briefing(tmp_path):
    repo = tmp_path / "briefing"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "test")
    (repo / "README.md").write_text("x\n")
    git(repo, "add", "README.md")
    git(repo, "commit", "-qm", "init")
    return repo


def go(tmp_path, briefing, now):
    return batch.run(now=now, fetch=lambda now: {}, out_dir=tmp_path / "live", reports_dir=tmp_path / "reports",
                     briefing_dir=briefing / "research" / "monthly", push=False,
                     log=batch.Log(tmp_path / "logs" / "run.log"))


def test_second_run_changes_nothing(tmp_path, briefing):
    now = dt.datetime(2026, 12, 2, 22, 30, tzinfo=dt.timezone.utc)
    first = go(tmp_path, briefing, now)
    assert first["status"] == "ok" and first["month"] == "2026-11"
    assert len(first["publish"]["changed"]) == 10  # 리포트 5개 + facts.json 5개
    head = git(briefing, "rev-parse", "HEAD")
    second = go(tmp_path, briefing, now)
    assert second["publish"]["changed"] == [] and second["publish"]["commit"] is None
    assert git(briefing, "rev-parse", "HEAD") == head
    assert git(briefing, "rev-list", "--count", "HEAD") == "2"
    log = (tmp_path / "logs" / "run.log").read_text()
    assert "replay ok" in log and "publish no change" in log


def test_publish_commits_only_its_own_files(tmp_path, briefing):
    (briefing / "draft.md").write_text("사용자 작업 중\n")
    git(briefing, "add", "draft.md")
    src = tmp_path / "a.md"
    src.write_text("리포트\n")
    out = publish.publish([src], briefing / "monthly", "m")
    assert out["changed"] == ["monthly/a.md"]
    assert git(briefing, "show", "--name-only", "--format=", "HEAD") == "monthly/a.md"
    assert "A  draft.md" in git(briefing, "status", "--short")


def test_month_not_final_yet_skips_the_report(tmp_path, briefing):
    now = dt.datetime(2027, 1, 2, 22, 30, tzinfo=dt.timezone.utc)  # 12월 종가는 캐시에 없다
    r = go(tmp_path, briefing, now)
    assert r["status"] == "not_ready" and r["publish"] is None
    assert git(briefing, "rev-list", "--count", "HEAD") == "1"


def test_previous_month():
    assert batch.previous_month(dt.date(2027, 1, 2)) == "2026-12"
    assert batch.previous_month(dt.date(2026, 12, 2)) == "2026-11"
