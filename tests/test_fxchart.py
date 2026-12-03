import datetime as dt
import re
import xml.etree.ElementTree as ET

import pytest

from paper import fxchart

d = dt.date


def test_dividend_is_reinvested_and_fx_effect_is_the_gap():
    closes = {d(2026, 1, 2): 100.0, d(2026, 1, 5): 99.0, d(2026, 1, 6): 110.0}
    fx = {d(2026, 1, 2): 1400.0, d(2026, 1, 5): 1400.0, d(2026, 1, 6): 1260.0}
    s = fxchart.series("X", closes, {d(2026, 1, 5): 1.0}, fx, d(2026, 1, 1), d(2026, 1, 31))
    assert s.usd[1] == pytest.approx(0.0)  # 1달러 분배가 1달러 하락을 메운다
    assert s.usd[-1] == pytest.approx(110 / 99 - 1)
    assert 1 + s.krw[-1] == pytest.approx((1 + s.usd[-1]) * 1260 / 1400)
    assert s.fx_effect_pp == pytest.approx(100 * (s.krw[-1] - s.usd[-1]))


def test_days_without_fx_are_skipped_but_their_dividend_is_kept():
    closes = {d(2026, 1, 2): 100.0, d(2026, 1, 5): 100.0, d(2026, 1, 6): 100.0}
    fx = {d(2026, 1, 2): 1400.0, d(2026, 1, 6): 1400.0}
    s = fxchart.series("X", closes, {d(2026, 1, 5): 2.0}, fx, d(2026, 1, 1), d(2026, 1, 31))
    assert s.dates == (d(2026, 1, 2), d(2026, 1, 6))
    assert s.usd[-1] == pytest.approx(0.02)


def test_too_few_days_is_an_error():
    with pytest.raises(fxchart.FxChartError):
        fxchart.series("X", {d(2026, 1, 2): 1.0}, {}, {d(2026, 1, 2): 1.0}, d(2026, 1, 1), d(2026, 1, 31))


def test_won_and_percent_use_half_up_rounding():
    assert fxchart.won(1327.5) == "1,328" and fxchart.won(1326.5) == "1,327" and fxchart.won(1417.49) == "1,417"
    assert fxchart.signed(2.25) == "+2.3" and fxchart.signed(-6.25) == "-6.3" and fxchart.signed(0.04) == "0.0"


def test_fetch_keeps_only_final_bars():
    import pandas as pd

    idx = pd.to_datetime(["2026-11-30", "2026-12-01", "2026-12-02"])
    cols = pd.MultiIndex.from_product([["Close", "Dividends"], ["X"]])
    frame = pd.DataFrame([[10.0, 0.0], [11.0, 0.5], [12.0, 0.0]], index=idx, columns=cols)
    fx = {d(2026, 11, 30): 1400.0, d(2026, 12, 1): 1410.0, d(2026, 12, 2): 1420.0}
    now = dt.datetime(2026, 12, 2, 23, 0, tzinfo=dt.timezone.utc)  # 미국 12-02 확정, 서울 12-03 08시라 네이버 12-02 미확정
    closes, divs, rate = fxchart.fetch("X", d(2026, 11, 30), d(2026, 12, 2), now,
                                       yahoo=lambda syms, a, b: frame, naver_fx=lambda since: fx)
    assert max(closes) == d(2026, 12, 2) and divs == {d(2026, 12, 1): 0.5}
    assert max(rate) == d(2026, 12, 1)


def test_svg_is_valid_and_shows_whole_won():
    days = [d(2025, 1, 2) + dt.timedelta(days=i) for i in range(200)]
    closes = {x: 100 + i * 0.1 for i, x in enumerate(days)}
    fx = {x: 1400.5 - i * 0.37 for i, x in enumerate(days)}
    s = fxchart.series("X", closes, {}, fx, days[0], days[-1])
    text = fxchart.svg(s, "테스트 ETF")
    shown = [t.text for t in ET.fromstring(text).iter("{http://www.w3.org/2000/svg}text")]
    assert "테스트 ETF 누적 총수익률, 달러와 원화" in text and "환율 몫" in text
    assert "1,401 →" in text  # 1,400.5는 1,401로 올린다
    assert not any(re.search(r"\d,\d{3}\.\d", t) for t in shown)


def test_three_parts_add_up_to_the_krw_return_with_no_residual():
    closes = {d(2026, 1, 2): 100.0, d(2026, 1, 5): 104.0, d(2026, 1, 6): 97.0}
    fx = {d(2026, 1, 2): 1400.0, d(2026, 1, 5): 1330.0, d(2026, 1, 6): 1450.0}
    s = fxchart.series("X", closes, {d(2026, 1, 5): 2.0}, fx, d(2026, 1, 1), d(2026, 1, 31))
    pt = fxchart.parts(s)
    assert pt["price"][-1] == pytest.approx(-3.0) and pt["income"][-1] > 0
    for (lo, hi), vals in zip(fxchart._stack(list(pt.values())), pt.values()):
        assert all(h - lo_ == pytest.approx(abs(v)) for lo_, h, v in zip(lo, hi, vals))
    total = [a + b + c for a, b, c in zip(*pt.values())]
    assert total == pytest.approx([100 * k for k in s.krw])
    ET.fromstring(fxchart.decomp_svg(s))


def test_after_tax_withholds_dividends_before_reinvesting():
    closes = {d(2026, 1, 2): 100.0, d(2026, 1, 5): 100.0}
    fx = {d(2026, 1, 2): 1400.0, d(2026, 1, 5): 1400.0}
    pre = fxchart.series("X", closes, {d(2026, 1, 5): 2.0}, fx, d(2026, 1, 1), d(2026, 1, 31))
    post = fxchart.series("X", closes, {d(2026, 1, 5): 2.0}, fx, d(2026, 1, 1), d(2026, 1, 31), withholding=0.15)
    assert pre.usd[-1] == pytest.approx(0.02) and post.usd[-1] == pytest.approx(0.017)
    assert "원천징수 15%를 뗀 뒤 재투자했다" in fxchart.decomp_svg(post) and "세전 재투자했다" in fxchart.svg(pre)
    assert "분배금 재투자 몫(세후)" in fxchart.decomp_svg(post)


def test_large_mode_scales_fonts_and_restores_them(tmp_path):
    from paper import charts

    days = [d(2025, 1, 2) + dt.timedelta(days=i) for i in range(200)]
    closes = {x: 100 + i * 0.1 for i, x in enumerate(days)}
    fx = {x: 1400.5 - i * 0.37 for i, x in enumerate(days)}
    fetch = lambda symbol, a, b, now=None: (closes, {}, fx)  # noqa: E731
    s, paths = fxchart.write("X", days[0], days[-1], tmp_path, fetch_fn=fetch, png=False, large=True)
    assert all("-large" in p.name for p in paths)
    big = paths[1].read_text(encoding="utf-8")  # 분해 차트
    ET.fromstring(big)
    assert 'font-size="18.0"' in big and "원화 수익률" in big and "자료: Yahoo, 네이버" in big
    assert charts.FONT_SCALE == 1.0  # 다음 차트가 커지지 않는다
    _, small = fxchart.write("X", days[0], days[-1], tmp_path, fetch_fn=fetch, png=False)
    assert "-large" not in small[0].name and 'font-size="18.0"' not in small[1].read_text(encoding="utf-8")
