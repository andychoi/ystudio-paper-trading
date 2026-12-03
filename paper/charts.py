"""리포트 차트. 연령별 분기 리포트의 평가액·구성 차트와 통합 월간 리포트의 히트맵·경로 차트를 만든다.

연령별 차트는 두 종류를 기간마다 그린다(periods). 전체 기간은 시작 월부터, 최근 1년은 1년 전 같은 달부터 리포트 월까지다.
- value: 3안 평가액 선과 누적 불입 점선. 불입이 수익으로 읽히지 않게 같이 그린다.
- composition: 3안을 나란히 둔 자산군별 평가액 누적 영역(같은 y축). 맨 위가 평가액이다.

SVG는 손으로 쓴다. 같은 스냅샷이면 바이트까지 같은 파일이 나온다.
PNG는 ystudio의 render_png(Chromium + Pretendard)로 SVG의 두 배 크기(1920×1080)로 굽는다. /draft의 연구 이미지는 PNG·JPEG만 받기 때문이다.
"""
from __future__ import annotations

import json
import math
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from paper import market  # noqa: F401  ystudio engine 경로를 sys.path에 넣는다
from assets.illustrate import render_png  # noqa: E402

from paper.model import AGES, Profile

PROFILES = (Profile.CONSERVATIVE, Profile.MODERATE, Profile.AGGRESSIVE)
PROFILE_LABEL = {p: p.label + "안" for p in PROFILES}
# 색은 docs/design.md "차트 색"에 근거가 있다. 차트는 ystudio 슬라이드의 흰 바탕(figure 장면)에 놓인다.
# 3안은 서로 다른 색(보수는 차분한 청록, 공격은 브랜드 주황 쪽), 자산군은 위험 순서를 읽히는 파랑 한 계열이다.
# 초록·빨강은 덱의 상승·하락 색이라 계열 색으로 쓰지 않는다.
PROFILE_COLOR = {Profile.CONSERVATIVE: "#00b894", Profile.MODERATE: "#6a4ce2", Profile.AGGRESSIVE: "#f47230"}
CLASSES = ("equity", "bond", "cash")
CLASS_LABEL = {"equity": "주식", "bond": "채권", "cash": "현금(대기 분배금 포함)"}
CLASS_COLOR = {"equity": "#0f4a96", "bond": "#257de0", "cash": "#84b9f3"}
KINDS = ("value", "composition")


@dataclass(frozen=True)
class Period:
    """차트 하나가 덮는 기간. suffix는 종류 뒤에 붙는 파일 이름 꼬리다(value, value-1y)."""
    suffix: str
    label: str
    first: str
    last: str


def periods(first: str, last: str) -> list[Period]:
    """그릴 기간. 최근 1년 창(1년 전 같은 달 ~ last, 13개 월말)이 시작 월에 닿으면 전체 기간과 같은 그림이라 뺀다."""
    y, m = (int(x) for x in last.split("-"))
    year_ago = f"{y - 1:04d}-{m:02d}"
    full = Period("", "전체 기간", first, last)
    return [full] if year_ago <= first else [full, Period("-1y", "최근 1년", year_ago, last)]

W, H = 960, 540
PNG_SCALE = 2
INK, INK2, GRID, AXIS, SURFACE = "#231f20", "#6b7076", "#e7e7e7", "#c2c2c2", "#ffffff"
# render_png는 Pretendard 600~900만 싣는다. 기본 굵기를 600으로 두어 PNG와 SVG가 같은 굵기로 보이게 한다.
FONT = "Pretendard, 'Apple SD Gothic Neo', 'Noto Sans KR', 'Noto Sans CJK KR', 'Malgun Gothic', 'Nanum Gothic', system-ui, sans-serif"
SOURCE = "자료: Yahoo 확정 종가와 네이버 원/달러 종가로 계산한 월말 평가액"


class ChartError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProfileSeries:
    value: tuple[float, ...]
    contributed: tuple[float, ...]
    classes: dict[str, tuple[float, ...]]  # CLASSES 순서, 합이 value. 대기 분배금은 cash에 들어간다


@dataclass(frozen=True)
class AgeSeries:
    age: str
    months: tuple[str, ...]
    live: tuple[bool, ...]
    profiles: dict[Profile, ProfileSeries]

    @property
    def shared_contribution(self) -> tuple[float, ...] | None:
        """3안의 누적 불입이 매달 같으면 그 값. 다르면 None(안마다 선을 따로 그린다)."""
        first = self.profiles[PROFILES[0]].contributed
        return first if all(self.profiles[p].contributed == first for p in PROFILES) else None

    @property
    def switch(self) -> int | None:
        """백테스트에서 라이브로 넘어가는 첫 라이브 월의 위치. 구간 안에 전환이 없으면 None."""
        return next((i for i in range(1, len(self.live)) if self.live[i] and not self.live[i - 1]), None)

    def since(self, first: str) -> AgeSeries:
        """first 월부터의 구간. first가 시작 월보다 앞이면 시작 월에서 자른다."""
        i = next(i for i, mo in enumerate(self.months) if mo >= first)
        return AgeSeries(self.age, self.months[i:], self.live[i:],
                         {p: ProfileSeries(ps.value[i:], ps.contributed[i:], {c: v[i:] for c, v in ps.classes.items()})
                          for p, ps in self.profiles.items()})


def months_between(start: str, end: str) -> list[str]:
    y, m = (int(x) for x in start.split("-"))
    out = []
    while f"{y:04d}-{m:02d}" <= end:
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def load(snap_dir: Path, start: str, month: str) -> list[dict]:
    """start 월부터 month 월까지의 스냅샷. 한 달이라도 없으면 실패한다."""
    snaps = []
    for mo in months_between(start, month):
        path = snap_dir / f"{mo}.json"
        if not path.exists():
            raise ChartError(f"차트에 필요한 스냅샷 {path.name}이 {snap_dir}에 없다")
        snaps.append(json.loads(path.read_text(encoding="utf-8")))
    return snaps


def series(snaps: list[dict]) -> dict[str, AgeSeries]:
    """월말 스냅샷 목록(월 순서)을 연령별 시계열로 바꾼다."""
    out = {}
    for age in AGES:
        profiles = {}
        for p in PROFILES:
            rows = [s["portfolios"][f"{age}-{p.value}"] for s in snaps]
            classes = {c: tuple(r["value_krw"] * r["classes"][c]["actual_pct"] / 100
                                + (sum(r["cash_krw"].values()) if c == "cash" else 0.0) for r in rows)
                       for c in CLASSES}
            profiles[p] = ProfileSeries(tuple(r["value_krw"] for r in rows), tuple(r["contributed_krw"] for r in rows),
                                        classes)
        out[age] = AgeSeries(age, tuple(s["month"] for s in snaps), tuple(bool(s.get("live", True)) for s in snaps),
                             profiles)
    return out


def _f(x: float) -> str:
    return f"{x:.1f}"


FONT_SCALE = 1.0  # 큰 글씨 모드(fxchart --large): _text가 모든 글자 크기에 곱한다


def _tw(s: str, size: float) -> float:
    """글자 폭 추정. 한글은 글자 크기, 나머지는 0.6배."""
    return sum(size if ord(c) > 0x2E80 else size * 0.6 for c in s)


def _text(x, y, s, size=12, fill=INK2, anchor="start", weight=None) -> str:
    w = f' font-weight="{weight}"' if weight else ""
    size = _f(size * FONT_SCALE) if FONT_SCALE != 1.0 else size
    return f'<text x="{_f(x)}" y="{_f(y)}" font-size="{size}" fill="{fill}" text-anchor="{anchor}"{w}>{escape(s)}</text>'


def _man(krw: float) -> str:
    return f"{krw / 10_000:,.0f}만원"


def _nice(lo: float, hi: float, count: int = 5) -> tuple[float, float, float]:
    """눈금 간격이 1·2·5 × 10^k인 [lo, hi] 범위와 간격."""
    raw = (hi - lo) / count if hi > lo else max(abs(hi), 1.0) / count
    k = 10 ** math.floor(math.log10(raw))
    step = next(m * k for m in (1, 2, 5, 10) if m * k >= raw)
    return math.floor(lo / step) * step, math.ceil(hi / step) * step, step


def _tick_label(v: float, top: float, step: float) -> str:
    """한 축에 한 단위. 축 위끝이 1억 이상이면 억, 아니면 만."""
    if v == 0:
        return "0"
    if top >= 1e8:
        digits = max(0, -math.floor(math.log10(step / 1e8) + 1e-9))
        return f"{v / 1e8:,.{digits}f}억"
    return f"{v / 1e4:,.0f}만"


def _month_label(mo: str) -> str:
    y, m = mo.split("-")
    return f"{y}.{int(m)}"


def _x_ticks(months: tuple[str, ...], xs: list[float], min_gap: float) -> list[int]:
    """첫 달, 매년 1월과 7월, 마지막 달. 붙으면 마지막 달과 첫 달을 남긴다."""
    cand = sorted({0, len(months) - 1, *(i for i, mo in enumerate(months) if mo.endswith(("-01", "-07")))})
    kept: list[int] = []
    for i in cand:
        if kept and xs[i] - xs[kept[-1]] < min_gap:
            if i == len(months) - 1 and kept[-1] != 0:
                kept[-1] = i
            continue
        kept.append(i)
    return kept


def _range_label(months: tuple[str, ...]) -> str:
    a, b = (f"{y}년 {int(m)}월" for y, m in (mo.split("-") for mo in (months[0], months[-1])))
    return a if a == b else f"{a} ~ {b}"


def _status(s: AgeSeries) -> str:
    if all(s.live):
        return "가상투자(실제 매매 아님)"
    if not any(s.live):
        return "가상투자(실제 매매 아님), 전 구간이 배분안을 과거에 적용한 백테스트"
    return "가상투자(실제 매매 아님), 점선 왼쪽은 배분안을 과거에 적용한 백테스트"


class _Frame:
    """한 플롯 영역의 좌표 변환."""

    def __init__(self, left, top, right, bottom, n, y_lo, y_hi):
        self.left, self.top, self.right, self.bottom = left, top, right, bottom
        self.n, self.y_lo, self.y_hi = n, y_lo, y_hi
        pad = 12 if n > 1 else 0
        self.x0, self.x1 = left + pad, right - pad

    def x(self, i: int) -> float:
        return (self.x0 + self.x1) / 2 if self.n == 1 else self.x0 + (self.x1 - self.x0) * i / (self.n - 1)

    def y(self, v: float) -> float:
        return self.bottom - (self.bottom - self.top) * (v - self.y_lo) / (self.y_hi - self.y_lo)

    def grid(self, step: float, labels: bool = True, fmt=None) -> list[str]:
        out = []
        k = 0
        while (v := self.y_lo + k * step) <= self.y_hi + step * 1e-6:
            yy = self.y(v)
            color = AXIS if k == 0 else GRID
            out.append(f'<line x1="{_f(self.left)}" y1="{_f(yy)}" x2="{_f(self.right)}" y2="{_f(yy)}" '
                       f'stroke="{color}" stroke-width="1"/>')
            if labels:
                out.append(_text(self.left - 8, yy + 4, fmt(v) if fmt else _tick_label(v, self.y_hi, step), 12, anchor="end"))
            k += 1
        return out

    def x_axis(self, months: tuple[str, ...]) -> list[str]:
        xs = [self.x(i) for i in range(self.n)]
        return [_text(xs[i], self.bottom + 20, _month_label(months[i]), 12, anchor="middle")
                for i in _x_ticks(months, xs, 56)]

    def switch(self, s: AgeSeries) -> list[str]:
        if s.switch is None:
            return []
        # 전환 직전 월말 점이 라이브 첫날의 출발점이다
        xx = self.x(s.switch - 1)
        return [f'<line x1="{_f(xx)}" y1="{_f(self.top - 6)}" x2="{_f(xx)}" y2="{_f(self.bottom)}" stroke="{INK2}" '
                f'stroke-width="1" stroke-dasharray="4 3"/>',
                _text(xx - 6, self.top + 6, "백테스트", 11, anchor="end"),
                _text(xx + 6, self.top + 6, "라이브", 11)]


def _legend(items: list[tuple[str, str]], x: float, y: float) -> list[str]:
    """items: (표식 svg 조각을 만드는 종류, 라벨). 종류는 'line:<color>', 'dash:<color>', 'box:<color>'."""
    out = []
    for kind, label in items:
        mark, color = kind.split(":")
        if mark == "box":
            out.append(f'<rect x="{_f(x)}" y="{_f(y - 10)}" width="12" height="12" rx="2" fill="{color}"/>')
            x += 18
        else:
            dash = ' stroke-dasharray="5 4"' if mark == "dash" else ""
            out.append(f'<line x1="{_f(x)}" y1="{_f(y - 4)}" x2="{_f(x + 22)}" y2="{_f(y - 4)}" stroke="{color}" '
                       f'stroke-width="2" stroke-linecap="round"{dash}/>')
            x += 28
        out.append(_text(x, y, label, 13, INK))
        x += _tw(label, 13 * FONT_SCALE) + 22
    return out


def _doc(title: str, subtitle: str, desc: str, caption: str, body: list[str]) -> str:
    head = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" '
            f'aria-labelledby="t d" font-family="{FONT}" font-weight="600">',
            f'<title id="t">{escape(title)}</title>',
            f'<desc id="d">{escape(desc)}</desc>',
            f'<rect width="{W}" height="{H}" fill="{SURFACE}"/>',
            _text(32, 38, title, 22, INK, weight="800"),
            _text(32, 62, subtitle, 14)]
    return "\n".join(head + body + [_text(32, H - 16, caption, 12), "</svg>"]) + "\n"


def _dodge(ys: list[float], gap: float, lo: float, hi: float) -> list[float]:
    """끝 라벨이 겹치지 않게 세로 위치를 벌린다. 순서는 유지한다."""
    order = sorted(range(len(ys)), key=ys.__getitem__)
    out = list(ys)
    for a, b in zip(order, order[1:]):
        out[b] = max(out[b], out[a] + gap)
    over = out[order[-1]] - hi
    if over > 0:
        for i in order:
            out[i] -= over
        for a, b in zip(reversed(order), list(reversed(order))[1:]):
            out[b] = min(out[b], out[a] - gap)
    return [max(lo, v) for v in out]


def value_svg(s: AgeSeries, age_label: str, period: str) -> str:
    shared = s.shared_contribution
    contribs = ([("누적 불입", shared, INK2)] if shared else
                [(f"{PROFILE_LABEL[p]} 누적 불입", s.profiles[p].contributed, PROFILE_COLOR[p]) for p in PROFILES])
    every = [v for p in PROFILES for v in s.profiles[p].value] + [v for _, c, _ in contribs for v in c]
    y_lo, y_hi, step = _nice(min(every), max(every))
    fr = _Frame(76, 112, W - 168, H - 64, len(s.months), y_lo, y_hi)
    body = fr.grid(step) + fr.x_axis(s.months) + fr.switch(s)

    def path(vals):
        return " ".join(f"{'M' if i == 0 else 'L'}{_f(fr.x(i))},{_f(fr.y(v))}" for i, v in enumerate(vals))

    ends = []
    for label, vals, color in contribs:
        body.append(f'<path d="{path(vals)}" fill="none" stroke="{color}" stroke-width="2" stroke-dasharray="6 4" '
                    f'stroke-linejoin="round" stroke-linecap="round"/>')
        ends.append((f"{label} {_man(vals[-1])}", fr.y(vals[-1])))
    for p in PROFILES:
        vals, color = s.profiles[p].value, PROFILE_COLOR[p]
        body.append(f'<path d="{path(vals)}" fill="none" stroke="{color}" stroke-width="2" stroke-linejoin="round" '
                    f'stroke-linecap="round"/>')
        body += [f'<circle cx="{_f(fr.x(i))}" cy="{_f(fr.y(v))}" r="4" fill="{color}" stroke="{SURFACE}" '
                 f'stroke-width="2"/>' for i, v in enumerate(vals)]
        ends.append((f"{PROFILE_LABEL[p]} {_man(vals[-1])}", fr.y(vals[-1])))

    x_end = fr.x(len(s.months) - 1)
    placed = _dodge([y for _, y in ends], 16, fr.top, fr.bottom)
    for (label, y_true), y in zip(ends, placed):
        if abs(y - y_true) > 2:
            body.append(f'<line x1="{_f(x_end + 7)}" y1="{_f(y_true)}" x2="{_f(x_end + 14)}" y2="{_f(y)}" '
                        f'stroke="{AXIS}" stroke-width="1"/>')
        body.append(_text(x_end + 16, y + 4, label, 12, INK))

    legend = [(f"line:{PROFILE_COLOR[p]}", PROFILE_LABEL[p]) for p in PROFILES]
    legend += [("dash:" + color, label) for label, _, color in contribs]
    body += _legend(legend, 32, 92)
    last = s.months[-1]
    y, m = last.split("-")
    desc = (f"{age_label} 보수·중립·공격안의 월말 평가액과 누적 불입액, {period}({_range_label(s.months)}). "
            f"{y}년 {int(m)}월 말 평가액은 " + ", ".join(f"{PROFILE_LABEL[p]} {_man(s.profiles[p].value[-1])}" for p in PROFILES)
            + ". 누적 불입은 " + ", ".join(f"{lbl} {_man(c[-1])}" for lbl, c, _ in contribs) + ".")
    return _doc(f"{age_label} 가상투자 계좌 평가액, {period}", f"{_range_label(s.months)} 월말 평가액, 점선은 누적 불입액", desc,
                f"{_status(s)}. {SOURCE}.", body)


def composition_svg(s: AgeSeries, age_label: str, period: str) -> str:
    _, y_hi, step = _nice(0, max(v for p in PROFILES for v in s.profiles[p].value), count=6)
    left, right, gap = 76, W - 32, 36
    width = (right - left - 2 * gap) / 3
    body = []
    for k, p in enumerate(PROFILES):
        x0 = left + k * (width + gap)
        fr = _Frame(x0, 128, x0 + width, H - 64, len(s.months), 0, y_hi)
        body += fr.grid(step, labels=k == 0) + fr.x_axis(s.months) + fr.switch(s)
        body.append(_text(x0, 116, PROFILE_LABEL[p], 14, INK, weight="800"))
        xs = [fr.x(i) for i in range(len(s.months))]
        if len(xs) == 1:
            xs = [xs[0] - 12, xs[0] + 12]
        base = [0.0] * len(s.months)
        for c in CLASSES:
            vals = s.profiles[p].classes[c]
            top = [b + v for b, v in zip(base, vals)]
            lo_pts, hi_pts = (base, top) if len(xs) == len(base) else (base * 2, top * 2)
            pts = [f"{_f(x)},{_f(fr.y(v))}" for x, v in zip(xs, hi_pts)]
            pts += [f"{_f(x)},{_f(fr.y(v))}" for x, v in reversed(list(zip(xs, lo_pts)))]
            body.append(f'<polygon points="{" ".join(pts)}" fill="{CLASS_COLOR[c]}" '
                        f'stroke="{SURFACE}" stroke-width="2" stroke-linejoin="round"/>')
            base = top
    body += _legend([(f"box:{CLASS_COLOR[c]}", CLASS_LABEL[c]) for c in CLASSES], 32, 92)
    last = s.months[-1]
    y, m = last.split("-")
    desc = (f"{age_label} 보수·중립·공격안의 자산군별 월말 평가액을 주식, 채권, 현금 순으로 쌓은 그림, {period}({_range_label(s.months)}). "
            f"맨 위 경계가 계좌 평가액이다. {y}년 {int(m)}월 말 " + "; ".join(
                f"{PROFILE_LABEL[p]} " + ", ".join(f"{CLASS_LABEL[c]} {_man(s.profiles[p].classes[c][-1])}" for c in CLASSES)
                for p in PROFILES) + ".")
    return _doc(f"{age_label} 자산군별 평가액 구성, {period}", f"{_range_label(s.months)} 월말, 세 안 같은 세로축", desc,
                f"{_status(s)}. {SOURCE}.", body)


DRAW = {"value": value_svg, "composition": composition_svg}


def render(s: AgeSeries, age_label: str) -> dict[str, str]:
    """파일 이름 꼬리(value, value-1y, composition, composition-1y) → SVG. 차례는 리포트가 링크하는 차례다."""
    spans = periods(s.months[0], s.months[-1])
    return {f"{k}{p.suffix}": DRAW[k](s.since(p.first), age_label, p.label) for k in KINDS for p in spans}


def png(svg_path: Path, png_path: Path) -> None:
    """SVG의 PNG_SCALE배 크기로 PNG를 굽는다(960×540 → 1920×1080, 영상 프레임 크기).

    SVG 파일은 그대로 두고, 루트의 width·height만 키운 사본을 굽는다. viewBox가 같으니 벡터가 그 크기로 다시 그려진다.
    render_png가 PNG 옆에 남기는 임시 HTML이 리포트 폴더에 생기지 않게 임시 폴더에서 굽는다.
    """
    svg = svg_path.read_text(encoding="utf-8")
    root = ET.fromstring(svg)
    size = (int(root.get("width")) * PNG_SCALE, int(root.get("height")) * PNG_SCALE)
    scaled = re.sub(r'(<svg\b[^>]*?) width="\d+" height="\d+"', rf'\1 width="{size[0]}" height="{size[1]}"', svg, count=1)
    with tempfile.TemporaryDirectory() as tmp:
        src, out = Path(tmp) / svg_path.name, Path(tmp) / png_path.name
        src.write_text(scaled, encoding="utf-8")
        render_png(src, out, size)
        shutil.move(out, png_path)


def alt(kind: str, age_label: str, period: Period) -> str:
    span = f"{period.label}, {_range_label((period.first, period.last))}"
    if kind == "value":
        return f"{age_label} 보수·중립·공격안 월말 평가액과 누적 불입액 추이({span})"
    return f"{age_label} 보수·중립·공격안 자산군별(주식·채권·현금) 평가액 구성 추이({span})"


# ---- 15개 계좌 통합 월간 리포트의 차트 ----

MONTHLY_KINDS = ("heatmap", "paths")
UP, DOWN = "#1b873f", "#d32f2f"  # slides-html의 updown: us 상승·하락 색
BENCH = "#8c8c91"
SOURCE_MONTHLY = "자료: Yahoo 확정 종가와 네이버 원/달러 종가로 계산한 시간가중수익률"


def _pct(v: float) -> str:
    return "0%" if abs(v) < 1e-9 else f"{v:+.0f}%"


def heatmap_svg(snap: dict, age_label: dict[str, str]) -> str:
    """5개 연령 × 3성향의 그달 원화 수익률. 색은 부호, 진하기는 크기."""
    vals = {(a, p): 100 * snap["portfolios"][f"{a}-{p.value}"]["returns"]["month"]["krw"] for a in AGES for p in PROFILES}
    top = max(abs(v) for v in vals.values()) or 1.0
    left, top_y, cw, ch = 220, 120, 220, 64
    body = []
    for j, p in enumerate(PROFILES):
        body.append(_text(left + j * cw + cw / 2, top_y - 14, PROFILE_LABEL[p], 15, INK, "middle", "800"))
    for i, a in enumerate(AGES):
        y = top_y + i * ch
        body.append(_text(left - 16, y + ch / 2 + 6, age_label[a], 15, INK, "end", "800"))
        for j, p in enumerate(PROFILES):
            v = vals[(a, p)]
            alpha = 0.12 + 0.48 * abs(v) / top
            body.append(f'<rect x="{_f(left + j * cw + 3)}" y="{_f(y + 3)}" width="{cw - 6}" height="{ch - 6}" rx="6" '
                        f'fill="{UP if v >= 0 else DOWN}" fill-opacity="{alpha:.2f}"/>')
            body.append(_text(left + j * cw + cw / 2, y + ch / 2 + 7, f"{v:+.2f}%", 18, INK, "middle", "800"))
    y, m = snap["month"].split("-")
    desc = (f"{y}년 {int(m)}월 15개 계좌의 원화 수익률. " + "; ".join(
        f"{age_label[a]} " + ", ".join(f"{PROFILE_LABEL[p]} {vals[(a, p)]:+.2f}%" for p in PROFILES) for a in AGES) + ".")
    status = "가상투자(실제 매매 아님)" + ("" if snap.get("live", True) else ", 배분안을 과거에 적용한 백테스트")
    return _doc(f"{y}년 {int(m)}월 15개 계좌 원화 수익률", "연령 × 성향, 비용·세금 차감 후 시간가중수익률", desc,
                f"{status}. {SOURCE_MONTHLY}.", body)


def paths_svg(snaps: list[dict]) -> str:
    """15개 계좌 평균 누적 수익률(원화, 달러)과 S&P 500 원화 환산의 월말 경로. 두 선의 간격이 환율이 한 일이다."""
    months = tuple(s["month"] for s in snaps)

    def avg(s, cur):
        xs = [x["returns"]["cumulative"][cur] for x in s["portfolios"].values()]
        return 100 * sum(xs) / len(xs)

    lines = [("15개 계좌 평균(원화)", [avg(s, "krw") for s in snaps], "#257de0", ""),
             ("15개 계좌 평균(달러)", [avg(s, "usd") for s in snaps], "#257de0", ' stroke-dasharray="6 4"'),
             ("S&P 500 원화 환산", [100 * s["benchmarks"]["bench-sp500-krw"]["cumulative"] for s in snaps], BENCH, "")]
    every = [v for _, vals, _, _ in lines for v in vals] + [0.0]
    y_lo, y_hi, step = _nice(min(every), max(every))
    fr = _Frame(76, 112, W - 200, H - 64, len(months), y_lo, y_hi)
    series = AgeSeries("all", months, tuple(bool(s.get("live", True)) for s in snaps), {})
    body = fr.grid(step, fmt=_pct) + fr.x_axis(months) + fr.switch(series)
    ends = []
    for label, vals, color, dash in lines:
        d = " ".join(f"{'M' if i == 0 else 'L'}{_f(fr.x(i))},{_f(fr.y(v))}" for i, v in enumerate(vals))
        body.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="2.5"{dash} stroke-linejoin="round" stroke-linecap="round"/>')
        ends.append((f"{label} {vals[-1]:+.1f}%", fr.y(vals[-1])))
    x_end = fr.x(len(months) - 1)
    for (label, _), yy in zip(ends, _dodge([y for _, y in ends], 16, fr.top, fr.bottom)):
        body.append(_text(x_end + 12, yy + 4, label, 12, INK))
    body += _legend([("line:#257de0", "15개 계좌 평균(원화)"), ("dash:#257de0", "15개 계좌 평균(달러)"),
                     ("line:" + BENCH, "S&P 500 원화 환산")], 32, 92)
    desc = (f"{_range_label(months)} 월말 누적 수익률. " + ", ".join(lbl for lbl, _ in ends)
            + ". 원화 선과 달러 선의 간격이 시작일부터 환율이 한 일이다.")
    return _doc("누적 수익률, 원화와 달러", f"{_range_label(months)} 월말, 15개 계좌 단순 평균", desc,
                f"{_status(series)}. {SOURCE_MONTHLY}.", body)


def monthly_alt(kind: str, first: str, last: str) -> str:
    if kind == "heatmap":
        y, m = last.split("-")
        return f"{y}년 {int(m)}월 15개 계좌(5개 연령 × 3성향) 원화 수익률"
    return f"15개 계좌 평균 누적 수익률 원화·달러와 S&P 500 원화 환산 추이({_range_label((first, last))})"
