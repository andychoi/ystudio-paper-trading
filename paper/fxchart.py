"""미국 상장 종목 하나의 누적 총수익률을 달러와 원화로 나란히 그리고, 아래 칸에 원/달러를 그린다.

두 선의 간격이 환율이 한 일이다. (1 + 원화 수익률) = (1 + 달러 수익률) × (끝 환율 / 시작 환율).

- 가격은 Yahoo 원시 종가, 분배금은 Yahoo 분배 기준일 값이다. 분배금은 그날 종가로 세전 재투자한다.
  수정종가를 쓰지 않는 것은 엔진과 같은 규칙이다(docs/design.md 기각한 대안).
- 환율은 네이버 원/달러 종가다. 한국 휴일의 미국 거래일은 연휴 뒤 첫 영업일 값이다(market.settlement_fx).
- 확정된 바만 쓴다. 미국 종가는 XNYS 마감 + 30분, 네이버 D일 값은 서울 D+1일 09시 뒤다.
"""
from __future__ import annotations

import datetime as dt
import math
from decimal import ROUND_HALF_UP, Decimal
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from paper import charts, market
from paper.charts import AXIS, GRID, W, _doc, _f, _Frame, _legend, _nice, _text

OUT = market.ROOT / "out" / "fxcharts"
# 3안(청록·보라·주황)과 자산군(파랑 계열) 색을 피한다. 이 차트의 주인공인 환율만 강조색이다.
USD_COLOR, KRW_COLOR, FX_COLOR = "#8c8c91", "#231f20", "#d6409f"
SOURCE = "자료: Yahoo 원시 종가와 분배금, 네이버 원/달러 종가"


class FxChartError(RuntimeError):
    pass


@dataclass(frozen=True)
class Series:
    symbol: str
    dates: tuple[dt.date, ...]
    usd: tuple[float, ...]  # 누적 총수익률(비율), 달러
    krw: tuple[float, ...]  # 누적 총수익률(비율), 원화 환산
    fx: tuple[float, ...]   # 그날 평가 환율(원/달러)
    price: tuple[float, ...] = ()  # 분배 없는 시장가격 수익률(비율), 달러
    withholding: float = 0.0       # 분배금에서 뺀 원천징수율. 0이면 세전

    @property
    def basis(self) -> str:
        return f"미국 원천징수 {half_up(100 * self.withholding)}%를 뗀 뒤" if self.withholding else "세전"

    @property
    def fx_effect_pp(self) -> float:
        return 100 * (self.krw[-1] - self.usd[-1])


def series(symbol: str, closes: dict[dt.date, float], dividends: dict[dt.date, float],
           fx: dict[dt.date, float], start: dt.date, end: dt.date, withholding: float = 0.0) -> Series:
    """start 이후 첫 공통일을 0으로 두는 누적 총수익률. 환율이 없는 날은 건너뛴다.
    withholding이 있으면 분배금에서 그만큼 떼고 재투자한다(엔진과 같은 규칙)."""
    days = [d for d in sorted(closes) if start <= d <= end and d in fx]
    if len(days) < 2:
        raise FxChartError(f"{symbol}: {start} ~ {end}에 종가와 환율이 함께 있는 날이 2일 미만이다")
    growth, usd, krw, price = 1.0, [0.0], [0.0], [0.0]
    for prev, day in zip(days, days[1:]):
        # 분배 기준일 사이의 분배금은 모두 그 다음 공통일에 넣는다. 환율이 빠진 날에 분배가 있어도 잃지 않는다.
        div = (1 - withholding) * sum(v for d, v in dividends.items() if prev < d <= day)
        growth *= (closes[day] + div) / closes[prev]
        usd.append(growth - 1)
        krw.append(growth * fx[day] / fx[days[0]] - 1)
        price.append(closes[day] / closes[days[0]] - 1)
    return Series(symbol, tuple(days), tuple(usd), tuple(krw), tuple(fx[d] for d in days), tuple(price), withholding)


def half_up(x: float, places: int = 0) -> Decimal:
    """사사오입(0.5는 올림). 내장 round와 format은 0.5를 짝수 쪽으로 보낸다. repr로 바꿔 이진 오차를 피한다."""
    return Decimal(repr(x)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def won(x: float) -> str:
    """원/달러는 원 단위 정수로 쓴다."""
    return f"{half_up(x):,}"


def signed(x: float, places: int = 1) -> str:
    v = half_up(x, places)
    return f"{'+' if v > 0 else ''}{v:,}" if v != 0 else f"{abs(v):,}"


def _quarter_ticks(days: tuple[dt.date, ...]) -> list[int]:
    """1·4·7·10월 첫 거래일. 너무 많으면 1월만."""
    firsts = [i for i, d in enumerate(days) if i == 0 or d.month != days[i - 1].month]
    ticks = [i for i in firsts if days[i].month in (1, 4, 7, 10) and i > 0]
    return ticks if len(ticks) <= 10 else [i for i in ticks if days[i].month == 1]


def _path(fr: _Frame, vals) -> str:
    return " ".join(f"{'M' if i == 0 else 'L'}{_f(fr.x(i))},{_f(fr.y(v))}" for i, v in enumerate(vals))


def _box(fr: _Frame) -> str:
    return (f'<rect x="{_f(fr.left)}" y="{_f(fr.top)}" width="{_f(fr.right - fr.left)}" '
            f'height="{_f(fr.bottom - fr.top)}" fill="none" stroke="{AXIS}" stroke-width="1"/>')


def svg(s: Series, name: str | None = None, large: bool = False) -> str:
    """위 칸(3) 누적 총수익률 달러·원화, 아래 칸(1) 원/달러. 두 칸이 x축을 함께 쓴다."""
    label = name or s.symbol
    usd = [100 * v for v in s.usd]
    krw = [100 * v for v in s.krw]
    n = len(s.dates)
    left, right = 84, W - 72
    y_lo, y_hi, step = _nice(min(usd + krw + [0.0]), max(usd + krw + [0.0]), 5)
    top = _Frame(left, 112 if large else 84, right, 350, n, y_lo, y_hi)
    f_lo, f_hi, f_step = _nice(min(s.fx), max(s.fx), 3)
    bottom = _Frame(left, 376, right, 472, n, f_lo, f_hi)

    pct = lambda v: "0%" if v == 0 else f"{v:+.{0 if step >= 1 else 1}f}%"  # noqa: E731
    body = top.grid(step, fmt=pct) + bottom.grid(f_step, fmt=won)
    for i in _quarter_ticks(s.dates):
        xx = top.x(i)
        for fr in (top, bottom):
            body.append(f'<line x1="{_f(xx)}" y1="{_f(fr.top)}" x2="{_f(xx)}" y2="{_f(fr.bottom)}" '
                        f'stroke="{GRID}" stroke-width="1"/>')
        body.append(_text(xx, bottom.bottom + 20, f"{s.dates[i].year}.{s.dates[i].month}", 12, anchor="middle"))
    body.append(f'<line x1="{_f(top.left)}" y1="{_f(top.y(0))}" x2="{_f(top.right)}" y2="{_f(top.y(0))}" '
                f'stroke="{AXIS}" stroke-width="1"/>')

    for vals, color in ((usd, USD_COLOR), (krw, KRW_COLOR)):
        body.append(f'<path d="{_path(top, vals)}" fill="none" stroke="{color}" stroke-width="1.8" '
                    f'stroke-linejoin="round" stroke-linecap="round"/>')

    area = _path(bottom, s.fx) + f" L{_f(bottom.x(n - 1))},{_f(bottom.bottom)} L{_f(bottom.x(0))},{_f(bottom.bottom)} Z"
    body.append(f'<path d="{area}" fill="{FX_COLOR}" fill-opacity="0.10" stroke="none"/>')
    body.append(f'<path d="{_path(bottom, s.fx)}" fill="none" stroke="{FX_COLOR}" stroke-width="1.4" stroke-linejoin="round"/>')
    body.append(_text(bottom.x(n - 1) + 8, bottom.y(s.fx[-1]) + 4, won(s.fx[-1]), 12, FX_COLOR, weight="800"))
    body.append(_text(bottom.left + 10, bottom.top + 16, "원/달러(원)", 12, FX_COLOR, weight="800"))
    body += [_box(top), _box(bottom)]

    body += _legend([(f"line:{USD_COLOR}", f"달러 기준 ({signed(usd[-1])}%)"),
                     (f"line:{KRW_COLOR}", f"원화 환산 ({signed(krw[-1])}%)")], left + 14, top.top + 24)

    a, b = s.dates[0], s.dates[-1]
    fx_chg = s.fx[-1] / s.fx[0] - 1
    subtitle = (f"{a:%Y.%m.%d} ~ {b:%Y.%m.%d}, 거래일 {n}일. 원/달러 {won(s.fx[0])} → {won(s.fx[-1])}원"
                f"({signed(100 * fx_chg)}%), 환율 몫 {signed(s.fx_effect_pp)}%p")
    desc = (f"{label} 누적 총수익률. 달러 기준 {signed(usd[-1])}%, 원화 환산 {signed(krw[-1])}%. "
            f"원/달러가 {won(s.fx[0])}원에서 {won(s.fx[-1])}원으로 {signed(100 * fx_chg)}% 움직여 "
            f"원화 수익률이 달러 수익률보다 {signed(s.fx_effect_pp)}%p 달라졌다.")
    caption = f"{SOURCE}. 분배금은 {s.basis} 재투자했다. 투자 권유가 아니다."
    if large:
        subtitle = f"{a:%Y.%m.%d} ~ {b:%Y.%m.%d} · 원/달러 {won(s.fx[0])} → {won(s.fx[-1])}원"
        caption = f"자료: Yahoo, 네이버 · 분배금 {s.basis} 재투자"
    return _doc(f"{label} 누적 총수익률, 달러와 원화", subtitle, desc, caption, body)


def _stack(parts: list[list[float]]) -> list[tuple[list[float], list[float]]]:
    """양수는 0 위로, 음수는 0 아래로 쌓는다. 부분마다 (아래 경계, 위 경계)."""
    n = len(parts[0])
    pos, neg = [0.0] * n, [0.0] * n
    out = []
    for vals in parts:
        lo, hi = [], []
        for i, v in enumerate(vals):
            if v >= 0:
                lo.append(pos[i]); hi.append(pos[i] + v); pos[i] += v  # noqa: E702
            else:
                hi.append(neg[i]); lo.append(neg[i] + v); neg[i] += v  # noqa: E702
        out.append((lo, hi))
    return out


INCOME_COLOR, PRICE_COLOR = "#a3a8ae", "#4a4f55"


def parts(s: Series) -> dict[str, list[float]]:
    """원화 누적 수익률(%)을 세 몫으로 나눈다. 합이 원화 수익률과 같고 잔차가 없다.
    분배 몫은 총수익률 − 가격 수익률이라 재투자 복리가 들어 있다. 환율 몫은 원화 − 달러라 환율 × 달러 수익률 교차항이 들어 있다."""
    return {"income": [100 * (u - p) for u, p in zip(s.usd, s.price)],
            "price": [100 * p for p in s.price],
            "fx": [100 * (k - u) for k, u in zip(s.krw, s.usd)]}


def decomp_svg(s: Series, name: str | None = None, large: bool = False) -> str:
    """원화 누적 수익률 = 분배 몫 + 가격 몫 + 환율 몫. 0에 가까운 쪽부터 분배, 가격, 환율 순으로 쌓는다."""
    label = name or s.symbol
    pt = parts(s)
    krw = [100 * v for v in s.krw]
    n = len(s.dates)
    order = (("income", INCOME_COLOR, "분배금 재투자 몫" + ("(세후)" if s.withholding else "")), ("price", PRICE_COLOR, "가격 몫"), ("fx", FX_COLOR, "환율 몫"))
    bands = _stack([pt[k] for k, _, _ in order])
    every = [v for lo, hi in bands for v in lo + hi] + krw + [0.0]
    y_lo, y_hi, step = _nice(min(every), max(every), 6)
    fr = _Frame(84, 142 if large else 104, W - 72, 472, n, y_lo, y_hi)
    pct = lambda v: "0%" if v == 0 else f"{v:+.{0 if step >= 1 else 1}f}%"  # noqa: E731
    body = fr.grid(step, fmt=pct)
    for i in _quarter_ticks(s.dates):
        xx = fr.x(i)
        body.append(f'<line x1="{_f(xx)}" y1="{_f(fr.top)}" x2="{_f(xx)}" y2="{_f(fr.bottom)}" stroke="{GRID}" stroke-width="1"/>')
        body.append(_text(xx, fr.bottom + 20, f"{s.dates[i].year}.{s.dates[i].month}", 12, anchor="middle"))
    for (lo, hi), (_, color, _) in zip(bands, order):
        d = (" ".join(f"{'M' if i == 0 else 'L'}{_f(fr.x(i))},{_f(fr.y(v))}" for i, v in enumerate(hi))
             + " " + " ".join(f"L{_f(fr.x(i))},{_f(fr.y(lo[i]))}" for i in reversed(range(n))) + " Z")
        body.append(f'<path d="{d}" fill="{color}" fill-opacity="0.85" stroke="none"/>')
    body.append(f'<line x1="{_f(fr.left)}" y1="{_f(fr.y(0))}" x2="{_f(fr.right)}" y2="{_f(fr.y(0))}" stroke="{AXIS}" stroke-width="1"/>')
    # 원화 선이 짙은 가격 몫 띠 위를 지날 때 묻히지 않게 흰 테두리를 먼저 깐다
    body.append(f'<path d="{_path(fr, krw)}" fill="none" stroke="#ffffff" stroke-width="4.5" stroke-linejoin="round"/>')
    body.append(f'<path d="{_path(fr, krw)}" fill="none" stroke="{KRW_COLOR}" stroke-width="2" stroke-linejoin="round"/>')
    body.append(_box(fr))
    legend = ([(f"box:{color}", f"{word} ({signed(pt[k][-1])}%p)") for k, color, word in order]
              + [(f"line:{KRW_COLOR}", f"원화 수익률 ({signed(krw[-1])}%)")])
    if large:  # 큰 글씨는 한 줄에 다 안 들어간다: 두 몫씩 두 줄
        body += _legend(legend[:2], 32, 84) + _legend(legend[2:], 32, 112)
    else:
        body += _legend(legend, 32, 90)
    a, b = s.dates[0], s.dates[-1]
    subtitle = (f"{a:%Y.%m.%d} ~ {b:%Y.%m.%d}, 거래일 {n}일. 원/달러 {won(s.fx[0])} → {won(s.fx[-1])}원. "
                f"세 몫의 합이 원화 수익률이다")
    desc = (f"{label} 원화 누적 총수익률 {signed(krw[-1])}%를 분배금 재투자 몫 {signed(pt['income'][-1])}%p, "
            f"가격 몫 {signed(pt['price'][-1])}%p, 환율 몫 {signed(pt['fx'][-1])}%p로 나눴다.")
    caption = f"{SOURCE}. 가격은 NAV가 아니라 시장 종가다. 분배금은 {s.basis} 재투자했다. 투자 권유가 아니다."
    if large:
        subtitle = f"{a:%Y.%m.%d} ~ {b:%Y.%m.%d} · 원/달러 {won(s.fx[0])} → {won(s.fx[-1])}원"
        caption = f"자료: Yahoo, 네이버 · 분배금 {s.basis} 재투자"
    return _doc(f"{label} 원화 수익률, 분배·가격·환율 몫", subtitle, desc, caption, body)


def fetch(symbol: str, start: dt.date, end: dt.date, now: dt.datetime | None = None,
          yahoo=market.download_yahoo, naver_fx=market.download_naver_fx):
    """확정된 종가·분배금·환율만 돌려준다."""
    now = now or dt.datetime.now(dt.timezone.utc)
    frame = yahoo([symbol], start, end)
    try:
        closes = market._column(frame, "Close", symbol)
    except KeyError as e:
        raise FxChartError(f"{symbol}: Yahoo 종가가 없다") from e
    closes = {d: v for d, v in closes.items() if market.is_final(d, "XNYS", now)}
    dividends = {d: v for d, v in market._column(frame, "Dividends", symbol).items() if v}
    raw_fx = {d: v for d, v in naver_fx(start).items() if market.is_final(d, "NAVER_FX", now)}
    return closes, dividends, market.settlement_fx(raw_fx)


def write(symbol: str, start: dt.date, end: dt.date, out_dir: Path = OUT, name: str | None = None,
          now: dt.datetime | None = None, fetch_fn=fetch, png: bool = True,
          withholding: float = 0.0, large: bool = False) -> tuple[Series, list[Path]]:
    closes, dividends, fx = fetch_fn(symbol, start, end, now)
    s = series(symbol, closes, dividends, fx, start, end, withholding)
    if not all(math.isfinite(v) for v in s.usd + s.krw + s.fx):
        raise FxChartError(f"{symbol}: 계산 결과에 유한하지 않은 값이 있다")
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = (f"{symbol.lower().replace('^', '')}-fx-{s.dates[0]:%Y%m%d}-{s.dates[-1]:%Y%m%d}"
            + ("-aftertax" if withholding else "") + ("-large" if large else ""))
    svg_path = out_dir / f"{stem}.svg"
    charts.FONT_SCALE = 1.5 if large else 1.0
    try:
        text = svg(s, name, large)
        decomp_text = decomp_svg(s, name, large)
    finally:
        charts.FONT_SCALE = 1.0
    ET.fromstring(text)
    svg_path.write_text(text, encoding="utf-8")
    decomp_path = out_dir / f"{stem}-decomp.svg"
    decomp_path.write_text(decomp_text, encoding="utf-8")
    paths = [svg_path, decomp_path]
    if png:
        for path in list(paths):
            charts.png(path, path.with_suffix(".png"))
            paths.append(path.with_suffix(".png"))
    return s, paths
