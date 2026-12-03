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
                     log=batch.Log(tmp_path / "logs" / "run.log"), research_fn=lambda *a, **k: None)


def test_second_run_changes_nothing(tmp_path, briefing, chromium):
    now = dt.datetime(2026, 12, 2, 22, 30, tzinfo=dt.timezone.utc)
    first = go(tmp_path, briefing, now)
    assert first["status"] == "ok" and first["month"] == "2026-11"
    changed = [p.rsplit("/", 1)[1] for p in first["publish"]["changed"]]
    # 11월은 분기 점검월이라 통합 월간 1개(리포트, facts.json, 차트 2장 SVG·PNG)와
    # 연령별 분기 5개(리포트, facts.json, 전체 기간·최근 1년 차트 4장 SVG·PNG)
    assert len(changed) == 6 + 5 * 10
    assert {f"age-portfolio-quarterly-40s-2026-11-{k}.{ext}" for k in ("value", "value-1y", "composition", "composition-1y")
            for ext in ("svg", "png")} <= set(changed)
    assert not [n for n in changed if n.endswith(".html")]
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


def test_push_rebases_onto_a_remote_that_moved(tmp_path, briefing):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(briefing), str(remote)], check=True)
    git(briefing, "remote", "add", "origin", str(remote))
    git(briefing, "fetch", "-q", "origin")
    git(briefing, "branch", "-q", "--set-upstream-to", f"origin/{git(briefing, 'branch', '--show-current')}")
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(remote), str(other)], check=True)
    git(other, "config", "user.email", "o@example.com")
    git(other, "config", "user.name", "o")
    (other / "sample.md").write_text("원격에서 추가\n")
    git(other, "add", "sample.md")
    git(other, "commit", "-qm", "remote change")
    git(other, "push", "-q")

    src = tmp_path / "r.md"
    src.write_text("리포트\n")
    out = publish.publish([src], briefing / "monthly", "m", push=True)
    assert out["pushed"]
    log = git(remote, "log", "--format=%s")
    assert log.splitlines()[:2] == ["m", "remote change"]

    (briefing / "README.md").write_text("작업 중\n")
    git(other, "pull", "-q")
    (other / "sample.md").write_text("또 바뀜\n")
    git(other, "commit", "-qam", "again")
    git(other, "push", "-q")
    src.write_text("리포트 2\n")
    with pytest.raises(publish.PublishError):
        publish.publish([src], briefing / "monthly", "m2", push=True)
