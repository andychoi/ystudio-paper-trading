"""생성된 리포트가 지켜야 할 것. 어기면 ReportError로 생성을 멈춘다.

비공개 용어 목록은 ystudio `draft.py check`의 것을 그대로 쓴다. 리포트가 /draft에 들어가 같은 검사를 받기 때문이다.
"""
from __future__ import annotations

import re

from paper import market  # noqa: F401  ystudio engine 경로를 sys.path에 넣는다
from draft.draft import ACCOUNT_TERMS, PRIVATE_TERMS  # noqa: E402

from paper.model import AGES

LEFTOVER = re.compile(r"\{\{[^}]*\}\}")
# 권유·확정 전망 표현. 고정 라벨의 "투자 조언이 아닙니다"는 해당하지 않는다.
ADVICE = re.compile(r"(?:매수|매도|투자)\s?하세요|사세요|파세요|추천(?:합니다|한다|종목)|권유합니다|목표가|"
                    r"확률(?:은|이)?\s?\d|반드시 오른|오를 것이다|내릴 것이다|확실히")
AGE_WORDS = {"20s": "20대", "30s": "30대", "40s": "40대", "50s": "50대", "60s": "60대"}


class GuardError(ValueError):
    pass


def problems(text: str, age: str | None) -> list[str]:
    """age가 None이면 15개 계좌 통합 리포트라 다른 연령 검사를 하지 않는다."""
    out = [f"placeholder: {m}" for m in LEFTOVER.findall(text)]
    out += [f"private: {m.group(0)}" for m in PRIVATE_TERMS.finditer(text)]
    out += [f"account: {m.group(0)}" for m in ACCOUNT_TERMS.finditer(text)]
    out += [f"advice: {m.group(0)}" for m in ADVICE.finditer(text)]
    for other in AGES if age else ():
        if other == age:
            continue
        if re.search(rf"\b{other}-(?:conservative|moderate|aggressive)\b", text) or AGE_WORDS[other] in text \
                or f"art.age{other[:2]}." in text:
            out.append(f"other age: {other}")
    return out


def check(text: str, age: str | None) -> None:
    found = problems(text, age)
    if found:
        raise GuardError("; ".join(found))
