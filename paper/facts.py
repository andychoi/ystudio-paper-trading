"""리포트 본문의 숫자와 문장 조각. 숫자는 모두 Facts를 거쳐 검증 대조표와 .facts.json에 한 행씩 남는다."""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

AGE_LABEL = {"20s": "20대", "30s": "30대", "40s": "40대", "50s": "50대", "60s": "60대 이상"}


class ReportError(RuntimeError):
    pass


@dataclass(frozen=True)
class Fact:
    id: str
    label: str
    value: float | str
    unit: str
    display: str
    as_of: str
    basis: str
    verdict: str = "✅"


def _won(x: float) -> str:
    if abs(x) >= 1_000_000:
        return f"{x / 10_000:,.0f}만원"
    return f"{x:,.0f}원"


class Facts:
    """본문 숫자의 유일한 출처. 같은 id를 다른 값으로 두 번 넣으면 실패한다."""

    def __init__(self, prefix: str, as_of: str):
        self.prefix, self.as_of, self.rows = prefix, as_of, {}

    def get(self, name: str) -> str:
        return self.rows[f"{self.prefix}.{name}"].display

    def _add(self, name, label, value, unit, display, basis, verdict="✅", as_of=None) -> str:
        fid = f"{self.prefix}.{name}"
        fact = Fact(fid, label, value, unit, display, as_of or self.as_of, basis, verdict)
        if fid in self.rows and self.rows[fid] != fact:
            raise ReportError(f"fact {fid} redefined")
        self.rows[fid] = fact
        return display

    def pct(self, name, label, ratio, basis, signed=True, digits=2) -> str:
        v = round(ratio * 100, digits) + 0.0  # -0.0 방지
        return self._add(name, label, v, "%", f"{v:+.{digits}f}%" if signed and v else f"{v:.{digits}f}%", basis)

    def pp(self, name, label, value, basis, signed=True) -> str:
        digits = 3 if 0 < abs(value) < 0.005 else 2  # 0.00%p로 보이는 작은 값도 부호와 크기가 보이게
        v = round(value, digits)
        return self._add(name, label, v, "%p", f"{v:+.{digits}f}%p" if signed and v else f"{abs(v) if not v else v:.{digits}f}%p", basis)

    def won(self, name, label, krw, basis, signed=False, verdict="✅") -> str:
        v = round(krw)
        d = _won(v)
        if signed and v > 0:
            d = "+" + d
        return self._add(name, label, v, "원", d, basis, verdict)

    def rate(self, name, label, krw_per_usd, basis, as_of=None) -> str:
        v = round(krw_per_usd, 2)
        return self._add(name, label, v, "원", f"{v:,.1f}원", basis, as_of=as_of)

    def count(self, name, label, n, basis, word="건") -> str:
        return self._add(name, label, n, "count", f"{n}{word}", basis)

    def date(self, name, label, d: str, basis) -> str:
        y, m, dd = (int(x) for x in d.split("-"))
        return self._add(name, label, d, "date", f"{y}년 {m}월 {dd}일", basis)

    def table(self) -> str:
        lines = ["| id | 항목 | 값 | 단위 | 표시 | 기준일 | 산출 근거 | 판정 |", "|---|---|---|---|---|---|---|---|"]
        for f in self.rows.values():
            lines.append(f"| `{f.id}` | {f.label} | {f.value} | {f.unit} | {f.display} | {f.as_of} | {f.basis} | {f.verdict} |")
        return "\n".join(lines)


_DIGIT_BATCHIM = {"0": "ㅇ", "1": "ㄹ", "3": "ㅁ", "6": "ㄱ", "7": "ㄹ", "8": "ㄹ"}
_LETTER_BATCHIM = {"L": "ㄹ", "M": "ㅁ", "N": "ㄴ", "R": "ㄹ"}


def _final(word: str) -> str | None:
    """읽었을 때 마지막 음절의 받침. 없으면 None."""
    w = word.rstrip(") ")
    c = w[-1]
    if "가" <= c <= "힣":
        jong = (ord(c) - 0xAC00) % 28
        return None if jong == 0 else ("ㄹ" if jong == 8 else "x")
    if c.isdigit():
        return _DIGIT_BATCHIM.get(c)
    return _LETTER_BATCHIM.get(c.upper())  # %(퍼센트), %p(포인트)는 받침 없음


def _j(word: str, pair: str) -> str:
    """조사를 붙인다. pair는 '받침 있음/없음' 꼴(은/는, 이/가, 을/를, 이다/다, 으로/로)."""
    with_, without = pair.split("/")
    fin = _final(word)
    if pair == "으로/로" and fin == "ㄹ":
        return word + without
    return word + (with_ if fin else without)


def _table(header: list[str], rows: list[list[str]]) -> str:
    return "\n".join(["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
                     + ["| " + " | ".join(r) + " |" for r in rows])


def _md(d: dt.date) -> str:
    return f"{d.month}월 {d.day}일"


def _iso(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def render(template: str, values: dict[str, str]) -> str:
    template = re.sub(r"<!--.*?-->\n?", "", template, flags=re.S)
    out = re.sub(r"\{\{([A-Z0-9_]+)\}\}", lambda m: values.get(m.group(1), m.group(0)), template)
    return re.sub(r"\n{3,}", "\n\n", out)
