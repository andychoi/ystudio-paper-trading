"""리포트를 briefing 저장소에 복사하고 그 파일만 커밋한다. 내용이 같으면 아무것도 하지 않는다."""
from __future__ import annotations

import subprocess
from pathlib import Path


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


class PublishError(RuntimeError):
    pass


def _sync(repo: Path) -> None:
    """푸시 전에 원격을 따라잡는다. 작업 중인 변경이 있으면 건드리지 않고 멈춘다."""
    _git(repo, "fetch", "-q")
    behind = int(_git(repo, "rev-list", "--count", "HEAD..@{u}"))
    if not behind:
        return
    if _git(repo, "status", "--porcelain", "--untracked-files=no"):
        raise PublishError("briefing에 커밋하지 않은 변경이 있어 원격을 따라잡을 수 없다. 푸시하지 않았다")
    _git(repo, "pull", "-q", "--rebase")


def publish(files: list[Path], dest: Path, message: str, push: bool = False) -> dict:
    """files를 dest에 복사한다. 바뀐 파일이 있으면 그 경로만 커밋하고, push가 true일 때만 푸시한다.

    저장소의 다른 변경(작업 중인 파일, 스테이징된 것)은 건드리지 않는다.
    """
    dest.mkdir(parents=True, exist_ok=True)
    repo = Path(_git(dest, "rev-parse", "--show-toplevel"))
    changed = []
    for src in files:
        target = dest / src.name
        data = src.read_bytes()
        if target.exists() and target.read_bytes() == data:
            continue
        target.write_bytes(data)
        changed.append(target)
    if not changed:
        return {"changed": [], "commit": None, "pushed": False}
    rel = [str(p.resolve().relative_to(repo.resolve())) for p in changed]
    _git(repo, "add", "--", *rel)
    _git(repo, "commit", "-q", "-m", message, "--only", "--", *rel)
    commit = _git(repo, "rev-parse", "--short", "HEAD")
    if push:
        _sync(repo)
        _git(repo, "push", "-q")
    return {"changed": rel, "commit": commit, "pushed": push}
