import datetime as dt
import inspect
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from paper import market

PT = ZoneInfo("America/Los_Angeles")
SYMS = list(market.symbols())

NO_RATES = lambda category, code, since: {}  # noqa: E731


def at(y, m, d, hh, mm=0, tz=PT):
    return dt.datetime(y, m, d, hh, mm, tzinfo=tz)


def test_us_bar_is_final_only_after_close_plus_grace():
    day = dt.date(2026, 12, 2)
    assert not market.is_final(day, "XNYS", at(2026, 12, 2, 12))
    assert not market.is_final(day, "XNYS", at(2026, 12, 2, 13, 20))
    assert market.is_final(day, "XNYS", at(2026, 12, 2, 14))


def test_early_close_day_after_thanksgiving():
    assert market.is_final(dt.date(2026, 11, 27), "XNYS", at(2026, 11, 27, 10, 31))


def test_calendars_disagree_on_thanksgiving_and_krx_year_end():
    assert market.close_of(dt.date(2026, 11, 26), "XNYS") is None
    assert market.close_of(dt.date(2026, 11, 26), "XKRX") is not None
    assert market.close_of(dt.date(2026, 12, 31), "XKRX") is None


def test_fx_bar_is_final_only_after_the_next_new_york_close():
    day = dt.date(2026, 12, 1)
    assert not market.is_final(day, "FX", at(2026, 12, 2, 12, 25))  # 실측: 이 시각에도 12-02 바가 움직였다
    assert market.is_final(day, "FX", at(2026, 12, 2, 14, 0))
    assert not market.is_final(dt.date(2026, 12, 2), "FX", at(2026, 12, 2, 14, 0))


def test_naver_adjustment_step_recovers_the_114820_distribution():
    raw = {dt.date(2026, 11, 26): 106980, dt.date(2026, 11, 27): 103875, dt.date(2026, 11, 30): 104030}
    adjusted = {dt.date(2026, 11, 26): 104060, dt.date(2026, 11, 27): 103875, dt.date(2026, 11, 30): 104030}
    implied = market.implied_dividends(raw, adjusted)
    assert list(implied) == [dt.date(2026, 11, 27)]
    assert implied[dt.date(2026, 11, 27)] == pytest.approx(2920, abs=1)
    assert abs(implied[dt.date(2026, 11, 27)] - 2921) <= market.DIVIDEND_TOLERANCE * 2921


def test_no_step_means_no_implied_distribution():
    raw = {dt.date(2026, 11, 23): 73770, dt.date(2026, 11, 24): 78660}
    assert market.implied_dividends(raw, dict(raw)) == {}


def test_cache_never_overwrites_and_records_the_conflict(tmp_path):
    cache = market.Cache(tmp_path)
    day = dt.date(2026, 12, 1)
    assert cache.merge("prices", "VOO", {day: 679.33}) == 1
    assert cache.merge("prices", "VOO", {day: 679.33}) == 0
    assert cache.merge("prices", "VOO", {day: 680.0}) == 0
    assert cache.read("prices", "VOO") == {day: 679.33}
    assert [c.kind for c in cache.checks] == ["prices_changed"]


class FakeGate:
    def call(self, fn, what):
        return fn()


class FakeYF:
    def __init__(self, closes, dividends):
        self.closes, self.dividends = closes, dividends

    def download(self, syms, start, end, **kw):
        idx = sorted({d for s in self.closes.values() for d in s})
        cols = {}
        for s in syms:
            cols[("Close", s)] = [self.closes.get(s, {}).get(d) for d in idx]
            cols[("Dividends", s)] = [self.dividends.get(s, {}).get(d, 0.0) for d in idx]
        return pd.DataFrame(cols, index=pd.DatetimeIndex(idx))


def fixture_closes():
    us_days = [dt.date(2026, 11, 25), dt.date(2026, 11, 27), dt.date(2026, 11, 30), dt.date(2026, 12, 1),
               dt.date(2026, 12, 2)]
    kr_days = [dt.date(2026, 11, 25), dt.date(2026, 11, 26), dt.date(2026, 11, 27), dt.date(2026, 11, 30),
               dt.date(2026, 12, 1), dt.date(2026, 12, 2)]
    closes = {s: {d: 100.0 for d in us_days} for s in SYMS}
    closes[market.YAHOO_FX] = {d: 1340.0 for d in kr_days}
    closes["069500.KS"] = {d: 80000.0 for d in kr_days}
    closes["114820.KS"] = {dt.date(2026, 11, 25): 107025.0, dt.date(2026, 11, 26): 106980.0,
                           dt.date(2026, 11, 27): 103875.0, dt.date(2026, 11, 30): 104030.0,
                           dt.date(2026, 12, 1): 103885.0, dt.date(2026, 12, 2): 103710.0}
    return closes


def naver_for(closes):
    def naver(code, start, end):
        raw = closes[f"{code}.KS"]
        if code == "114820":
            return {d: (v * 104060 / 106980 if d < dt.date(2026, 11, 27) else v) for d, v in raw.items()}
        return dict(raw)
    return naver


def test_fetch_is_idempotent_and_keeps_only_final_bars(tmp_path):
    closes = fixture_closes()
    yf = FakeYF(closes, {"114820.KS": {dt.date(2026, 11, 27): 2921.0}})
    now = at(2026, 12, 2, 12)  # 미국 장중, 서울은 12-03 05:00
    cache = market.Cache(tmp_path)
    first = market.fetch(now, cache=cache, gate=FakeGate(), yf=yf, naver=naver_for(closes), naver_fx=lambda since: {}, rates=NO_RATES, policy=dict)
    assert first["VOO"]["last"] == dt.date(2026, 12, 1)
    assert first["114820.KS"]["last"] == dt.date(2026, 12, 2)
    assert cache.read("dividends", "114820.KS") == {dt.date(2026, 11, 27): 2921.0}
    assert not [c for c in cache.checks if c.kind == "dividend_mismatch"]

    again = market.Cache(tmp_path)
    second = market.fetch(now, cache=again, gate=FakeGate(), yf=yf, naver=naver_for(closes), naver_fx=lambda since: {}, rates=NO_RATES, policy=dict)
    assert all(s["added"] == 0 for s in second.values())


def test_missing_yahoo_dividend_is_flagged_by_the_naver_step(tmp_path):
    closes = fixture_closes()
    cache = market.Cache(tmp_path)
    market.fetch(at(2026, 12, 2, 14), cache=cache, gate=FakeGate(), yf=FakeYF(closes, {}), naver=naver_for(closes), naver_fx=lambda since: {}, rates=NO_RATES, policy=dict)
    kinds = {(c.symbol, c.kind) for c in cache.checks}
    assert ("114820.KS", "dividend_mismatch") in kinds


def test_overrides_win_over_yahoo(tmp_path):
    cache = market.Cache(tmp_path)
    cache.merge("dividends", "114820.KS", {dt.date(2026, 11, 27): 2921.0})
    (tmp_path / "dividend_overrides.yaml").write_text(
        "overrides:\n  - {symbol: '114820.KS', ex_date: 2026-11-27, amount: 2900, source: test}\n", encoding="utf-8")
    assert market.load_dividends(cache)["114820.KS"] == {dt.date(2026, 11, 27): 2900.0}


def test_ystudio_contract():
    assert list(inspect.signature(market.sessions.closes).parameters) == ["start", "end", "calendar"]
    assert list(inspect.signature(market.sessions.close_of).parameters) == ["day", "calendar"]
    assert list(inspect.signature(market.yahoo.Gate.call).parameters) == ["self", "fn", "what"]
    assert "state_dir" in inspect.signature(market.yahoo.yfinance).parameters


def test_fx_gap_compares_naver_day_with_the_next_yahoo_bar(tmp_path):
    cache = market.Cache(tmp_path)
    # 2025-05-02 실측. Yahoo 05-02 봉은 서울 05-02 0시 시세라 원화 급등 전 값이다. 다음 봉과 비교하면 차이가 1.5% 안쪽이다.
    cache.merge("prices", market.YAHOO_FX, {dt.date(2025, 5, 2): 1435.10, dt.date(2025, 5, 5): 1398.90})
    cache.merge("prices", market.FX, {dt.date(2025, 5, 2): 1382.0})
    market._cross_check_fx(cache, dt.date(2025, 5, 1))
    assert cache.checks == []
    cache.merge("prices", market.FX, {dt.date(2025, 5, 2): 1382.0, dt.date(2025, 4, 30): 1300.0})
    cache.merge("prices", market.YAHOO_FX, {dt.date(2025, 5, 1): 1423.75})
    market._cross_check_fx(cache, dt.date(2025, 4, 1))
    assert [(c.date, c.kind) for c in cache.checks] == [(dt.date(2025, 4, 30), "fx_gap")]


def test_us_session_on_a_korean_holiday_settles_at_the_next_korean_business_day():
    naver = {dt.date(2025, 4, 30): 1437.5, dt.date(2025, 5, 2): 1382.0, dt.date(2025, 5, 7): 1398.5}
    got = market.settlement_fx(naver)
    assert got[dt.date(2025, 5, 1)] == 1382.0  # 근로자의 날
    assert got[dt.date(2025, 5, 5)] == got[dt.date(2025, 5, 6)] == 1398.5  # 어린이날, 대체공휴일
    assert dt.date(2025, 5, 3) not in got  # 주말은 채우지 않는다


def test_holiday_session_stays_empty_until_the_next_business_day_rate_exists():
    got = market.settlement_fx({dt.date(2025, 4, 30): 1437.5})
    assert max(got) == dt.date(2025, 4, 30)


def test_naver_fx_close_is_final_the_next_seoul_morning():
    day = dt.date(2026, 12, 1)
    assert not market.is_final(day, "NAVER_FX", dt.datetime(2026, 12, 2, 4, 0, tzinfo=market.SEOUL))
    assert market.is_final(day, "NAVER_FX", dt.datetime(2026, 12, 2, 9, 0, tzinfo=market.SEOUL))


def test_kr_closes_are_cross_checked_on_every_day_since_the_last_dividend_step(tmp_path):
    closes = fixture_closes()
    bad = dict(closes["069500.KS"])
    bad[dt.date(2026, 11, 26)] = 81000.0  # 마지막 날이 아닌 하루만 다르다

    def naver(code, start, end):
        return bad if code == "069500" else naver_for(closes)(code, start, end)

    cache = market.Cache(tmp_path)
    market.fetch(at(2026, 12, 2, 14), cache=cache, gate=FakeGate(), yf=FakeYF(closes, {}), naver=naver,
                 naver_fx=lambda since: {}, rates=NO_RATES, policy=dict)
    got = [(c.date, c.symbol) for c in cache.checks if c.kind == "close_mismatch"]
    assert got == [(dt.date(2026, 11, 26), "069500.KS")]  # 예전에는 마지막 날(12-02)만 대조해서 놓쳤다


def test_naver_fx_pages_back_to_the_window_start(monkeypatch):
    import io
    import json as _json

    pages = []

    def fake_open(req, timeout):
        page = int(req.full_url.split("page=")[1].split("&")[0])
        pages.append(page)
        day = dt.date(2026, 12, 1) - dt.timedelta(days=10 * (page - 1))
        rows = [{"localTradedAt": (day - dt.timedelta(days=i)).isoformat(), "closePrice": "1,330.00"} for i in range(10)]
        return io.BytesIO(_json.dumps({"result": rows}).encode())

    monkeypatch.setattr("urllib.request.urlopen", fake_open)
    got = market.download_naver_fx(dt.date(2026, 10, 25))
    assert pages == [1, 2, 3, 4] and min(got) <= dt.date(2026, 10, 25)


def test_rates_are_cached_for_the_quarterly_premise_check_and_failures_do_not_block(tmp_path):
    cache = market.Cache(tmp_path)
    now = at(2026, 12, 2, 14)
    bond = {dt.date(2026, 11, 30): 3.672, dt.date(2026, 12, 2): 3.733}  # 12-02 값은 아직 확정 전이다
    policy = {"KROCRT=ECIX": {dt.date(2026, 11, 26): 3.25, dt.date(2026, 11, 25): 3.0}}
    out = market._fetch_rates(cache, lambda c, code, since: bond, lambda: policy, now)
    assert cache.read("rates", market.KR3Y) == {dt.date(2026, 11, 30): 3.672}
    bok = cache.read("rates", "KROCRT=ECIX")
    assert market.rate_on(bok, dt.date(2026, 11, 30)) == (dt.date(2026, 11, 26), 3.25)
    assert market.rate_on(bok, dt.date(2026, 11, 25)) == (dt.date(2026, 11, 25), 3.0)
    assert market.rate_on(bok, dt.date(2026, 11, 1)) is None  # 기록 전 날짜는 모른다고 한다
    assert out[market.KR3Y]["added"] == 1

    def down(*a):
        raise OSError("naver down")
    market._fetch_rates(cache, down, down, now)
    assert {c.kind for c in cache.checks} == {"rates_unavailable"}
