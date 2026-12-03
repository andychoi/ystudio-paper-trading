"""확정 종가·분배금 캐시. 규칙과 근거는 docs/data-sources.md.

캐시는 확정 바만 추가한다. 이미 있는 날짜에 다른 값이 오면 덮지 않고 checks.csv에 남긴다.
"""
from __future__ import annotations

import bisect
import csv
import datetime as dt
import os
import sys
import warnings
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import yaml

from paper.model import Market, load_holdings

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
YSTUDIO = Path(os.environ.get("YSTUDIO_DIR", Path.home() / "project" / "ystudio"))
sys.path.insert(0, str(YSTUDIO / "engine"))
from market import sessions, yahoo  # noqa: E402

# 평가 환율은 네이버 원/달러 종가다. 서울 D+1일 새벽 2~4시 시세라 뉴욕 D일 종가와 3~4시간 차이다.
# Yahoo KRW=X의 D일 봉은 서울 D일 새벽 시세(전날 미국 시간대)라 교차 확인에만 쓴다(docs/data-sources.md).
FX = "USDKRW"
YAHOO_FX = "KRW=X"
HISTORY_START = dt.date(2024, 12, 1)
REFETCH_DAYS = 10
GRACE = dt.timedelta(minutes=30)
SEOUL = ZoneInfo("Asia/Seoul")
DIVIDEND_TOLERANCE = 0.03  # 네이버 조정 계수 역산은 분배금의 0.03~1.6% 어긋난다(docs/data-sources.md)
RATIO_JUMP = 1e-4
FX_FINAL_UTC = dt.time(22, 0)  # Yahoo FX 일봉의 마감 시각을 확인하지 못해 다음 날 뉴욕 장 마감 뒤에 확정한다
NAVER_FX_FINAL_KST = dt.time(9, 0)  # 네이버 D일 종가는 D+1일 새벽 시세와 맞는다. 여유를 두고 D+1일 09시에 확정한다
FX_GAP = 0.015
NAVER_FX = "https://m.stock.naver.com/front-api/marketIndex/prices"
NAVER_MAJORS = "https://m.stock.naver.com/front-api/marketIndex/majors?category=standardInterest"
# 분기 리포트의 전제 점검에만 쓴다. 매매·평가에는 쓰지 않는다. 캐시 data/rates/<코드>.csv
KR3Y = "KR3YT=RR"  # 한국 국채 3년 금리(%), 네이버 일별 종가
POLICY_RATES = {"KROCRT=ECIX": "한국은행 기준금리", "USFOMC=ECIX": "미국 연준 정책금리"}


@dataclass(frozen=True)
class Check:
    date: dt.date
    symbol: str
    kind: str
    detail: str


# 시장 리뷰용 지수와 금리. 리포트 슬라이드 1에만 쓰고 매매·평가에는 쓰지 않는다. ^TNX는 미국 10년물 금리(%)다.
INDICES = {"^GSPC": "XNYS", "^IXIC": "XNYS", "^KS11": "XKRX", "^TNX": "XNYS"}


def symbols() -> dict[str, str]:
    """Yahoo에서 받는 {심볼: 캘린더}. Yahoo 환율은 거래소 캘린더 대신 FX 확정 규칙(is_final)을 쓴다."""
    out = {h.ticker: h.market.value for h in load_holdings().values() if h.market is not Market.ACCRUAL}
    out[YAHOO_FX] = "FX"
    out.update(INDICES)
    return out


@cache
def _closes_in_year(calendar: str, year: int) -> dict[dt.date, dt.datetime]:
    return sessions.closes(dt.date(year, 1, 1), dt.date(year, 12, 31), calendar)


def close_of(day: dt.date, calendar: str) -> dt.datetime | None:
    return _closes_in_year(calendar, day.year).get(day)


def is_final(day: dt.date, calendar: str, now: dt.datetime) -> bool:
    if calendar == "FX":
        return now >= dt.datetime.combine(day + dt.timedelta(days=1), FX_FINAL_UTC, dt.timezone.utc)
    if calendar == "NAVER_FX":
        return now >= dt.datetime.combine(day + dt.timedelta(days=1), NAVER_FX_FINAL_KST, SEOUL)
    close = close_of(day, calendar)
    return close is not None and now >= close + GRACE


def sessions_between(start: dt.date, end: dt.date, calendar: str) -> list[dt.date]:
    days = (d for y in range(start.year, end.year + 1) for d in _closes_in_year(calendar, y))
    return sorted(d for d in days if start <= d <= end)


class Cache:
    def __init__(self, root: Path = DATA):
        self.root = root
        self.checks: list[Check] = []

    def _path(self, kind: str, symbol: str) -> Path:
        return self.root / kind / f"{symbol}.csv"

    def read(self, kind: str, symbol: str) -> dict[dt.date, float]:
        path = self._path(kind, symbol)
        if not path.exists():
            return {}
        with path.open(encoding="utf-8") as f:
            return {dt.date.fromisoformat(r["date"]): float(r["value"]) for r in csv.DictReader(f)}

    def merge(self, kind: str, symbol: str, new: dict[dt.date, float]) -> int:
        """확정 값을 추가한다. 다른 값이 오면 기존 값을 지키고 check를 남긴다. 추가한 행 수를 돌려준다."""
        old = self.read(kind, symbol)
        added = {}
        for day, value in new.items():
            if day not in old:
                added[day] = value
            elif abs(old[day] - value) > 1e-6 * max(1.0, abs(old[day])):
                self.checks.append(Check(day, symbol, f"{kind}_changed", f"cached {old[day]} source {value}"))
        if added:
            merged = {**old, **added}
            path = self._path(kind, symbol)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            with tmp.open("w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(["date", "value"])
                for day in sorted(merged):
                    w.writerow([day.isoformat(), _fmt(merged[day])])
            os.replace(tmp, path)
        return len(added)

    def last_date(self, symbol: str) -> dt.date | None:
        rows = self.read("prices", symbol)
        return max(rows) if rows else None

    def write_checks(self) -> None:
        if not self.checks:
            return
        path = self.root / "checks.csv"
        seen = set()
        if path.exists():
            with path.open(encoding="utf-8") as f:
                seen = {tuple(r.values()) for r in csv.DictReader(f)}
        rows = [(c.date.isoformat(), c.symbol, c.kind, c.detail) for c in self.checks]
        fresh = [r for r in rows if r not in seen]
        if not fresh:
            return
        new_file = not path.exists()
        with path.open("a", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            if new_file:
                w.writerow(["date", "symbol", "kind", "detail"])
            w.writerows(fresh)


def _fmt(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else f"{x:.6f}".rstrip("0").rstrip(".")


def _column(frame: pd.DataFrame, field: str, symbol: str) -> dict[dt.date, float]:
    s = frame[field][symbol].dropna()
    return {ts.date(): float(v) for ts, v in s.items()}


def download_yahoo(syms: list[str], start: dt.date, end: dt.date, gate=None, yf=None) -> pd.DataFrame:
    yf = yf or yahoo.yfinance()
    gate = gate or yahoo.Gate()
    # yfinance는 import할 때 자기 DeprecationWarning을 'default'로 되돌린다. 그 뒤에 끈다.
    warnings.filterwarnings("ignore", category=DeprecationWarning, module="^yfinance")
    return gate.call(lambda: yf.download(syms, start=start.isoformat(), end=(end + dt.timedelta(days=1)).isoformat(),
                                         auto_adjust=False, actions=True, progress=False, threads=False),
                     f"daily closes {','.join(syms)}")


def download_naver(code: str, start: dt.date, end: dt.date) -> dict[dt.date, float]:
    import FinanceDataReader as fdr

    frame = fdr.DataReader(code, start.isoformat(), end.isoformat())
    return {ts.date(): float(v) for ts, v in frame["Close"].dropna().items()}


def download_naver_series(category: str, code: str, since: dt.date, max_pages: int = 200) -> dict[dt.date, float]:
    """네이버 시장지표의 일별 종가(서울 날짜별). since까지 거슬러 페이지를 넘긴다."""
    import json
    import urllib.parse
    import urllib.request

    out = {}
    for page in range(1, max_pages + 1):
        q = urllib.parse.urlencode({"category": category, "reutersCode": code, "page": page, "pageSize": 10})
        req = urllib.request.Request(f"{NAVER_FX}?{q}", headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            rows = json.load(resp)["result"]
        for row in rows:
            out[dt.date.fromisoformat(row["localTradedAt"][:10])] = float(row["closePrice"].replace(",", ""))
        if not rows or min(out) <= since:
            break
    return out


def download_naver_fx(since: dt.date, max_pages: int = 200) -> dict[dt.date, float]:
    """네이버의 원/달러 종가. 평가 환율의 원천이다."""
    return download_naver_series("exchange", "FX_USDKRW", since, max_pages)


def download_policy_rates() -> dict[str, dict[dt.date, float]]:
    """한국은행·연준 정책금리. 네이버는 마지막 결정만 준다: 결정일의 새 값과, 변화폭으로 되돌린 직전 값(결정 전날)."""
    import json
    import urllib.request

    req = urllib.request.Request(NAVER_MAJORS, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        rows = json.load(resp)["result"]["standardInterest"]
    out = {}
    for row in rows:
        if row["reutersCode"] in POLICY_RATES:
            day = dt.date.fromisoformat(row["localTradedAt"][:10])
            value = float(row["closePrice"])
            change = float(row["fluctuations"] or 0)
            out[row["reutersCode"]] = {day: value, **({day - dt.timedelta(days=1): round(value - change, 4)} if change else {})}
    return out


def implied_dividends(raw: dict[dt.date, float], adjusted: dict[dt.date, float]) -> dict[dt.date, float]:
    """네이버 수정주가와 원시 종가의 비율이 뛰는 날이 분배 기준일이다. 금액 = 전날 원시 종가 × (1 − 비율 변화)."""
    days = sorted(set(raw) & set(adjusted))
    out = {}
    for prev, day in zip(days, days[1:]):
        r_prev, r_day = adjusted[prev] / raw[prev], adjusted[day] / raw[day]
        if r_day - r_prev > RATIO_JUMP:
            out[day] = raw[prev] * (1 - r_prev / r_day)
    return out


def fetch(now: dt.datetime, cache: Cache | None = None, gate=None, yf=None, naver=download_naver,
          naver_fx=download_naver_fx, rates=download_naver_series, policy=download_policy_rates) -> dict:
    """확정 종가와 분배금을 캐시에 추가한다. 몇 번을 돌려도 같은 캐시로 수렴한다."""
    cache = cache or Cache()
    cal = symbols()
    today = now.astimezone(SEOUL).date()
    lasts = [cache.last_date(s) for s in [*cal, FX]]
    start = HISTORY_START if None in lasts else min(lasts) - dt.timedelta(days=REFETCH_DAYS)
    frame = download_yahoo(list(cal), start, today, gate=gate, yf=yf)

    summary = {}
    for sym, calendar in cal.items():
        closes = {d: v for d, v in _column(frame, "Close", sym).items() if is_final(d, calendar, now)}
        added = cache.merge("prices", sym, closes)
        divs = {}
        if sym != YAHOO_FX and sym not in INDICES:
            divs = {d: v for d, v in _column(frame, "Dividends", sym).items() if v > 0 and is_final(d, calendar, now)}
            cache.merge("dividends", sym, divs)
        summary[sym] = {"added": added, "last": cache.last_date(sym), "source": "yahoo"}

        if calendar == "XKRX" and sym not in INDICES:
            _cross_check_kr(sym, start, today, now, cache, naver)
        if calendar in ("XNYS", "XKRX"):
            cached = cache.read("prices", sym)
            for day in sessions_between(start, today, calendar):
                if is_final(day, calendar, now) and day not in cached:
                    cache.checks.append(Check(day, sym, "missing_bar", f"{calendar} session without a Yahoo close"))
    summary[FX] = _fetch_naver_fx(cache, naver_fx, start, now)
    summary.update(_fetch_rates(cache, rates, policy, now))
    _cross_check_fx(cache, start)
    cache.write_checks()
    return summary


def _fetch_naver_fx(cache, naver_fx, since: dt.date, now: dt.datetime) -> dict:
    """네이버가 죽으면 캐시가 그대로라 cutoff가 멈추고, 그달 리포트는 다음 실행까지 기다린다."""
    try:
        rows = naver_fx(since)
    except Exception as e:
        cache.checks.append(Check(now.astimezone(SEOUL).date(), FX, "fx_unavailable", f"naver fx: {e}"[:200]))
        rows = {}
    added = cache.merge("prices", FX, {d: v for d, v in rows.items() if is_final(d, "NAVER_FX", now)})
    return {"added": added, "last": cache.last_date(FX), "source": "naver"}


def _fetch_rates(cache, rates, policy, now: dt.datetime) -> dict:
    """전제 점검용 금리. 실패해도 평가와 리포트는 막지 않는다(분기 리포트에 '기록 없음'으로 나간다)."""
    today = now.astimezone(SEOUL).date()
    out = {}
    last = max(cache.read("rates", KR3Y), default=None)
    try:
        rows = rates("bond", KR3Y, (last - dt.timedelta(days=REFETCH_DAYS)) if last else HISTORY_START)
        added = cache.merge("rates", KR3Y, {d: v for d, v in rows.items() if is_final(d, "NAVER_FX", now)})
        out[KR3Y] = {"added": added, "last": max(cache.read("rates", KR3Y), default=None), "source": "naver"}
    except Exception as e:
        cache.checks.append(Check(today, KR3Y, "rates_unavailable", f"naver: {e}"[:200]))
    try:
        for code, rows in policy().items():
            out[code] = {"added": cache.merge("rates", code, rows), "last": max(cache.read("rates", code), default=None),
                         "source": "naver"}
    except Exception as e:
        cache.checks.append(Check(today, "policy_rates", "rates_unavailable", f"naver: {e}"[:200]))
    return out


def rate_on(series: dict[dt.date, float], day: dt.date) -> tuple[dt.date, float] | None:
    """day 이전 마지막 관측(정책금리는 마지막 결정). 기록이 day보다 늦게 시작하면 None."""
    days = [d for d in series if d <= day]
    return (max(days), series[max(days)]) if days else None


def _cross_check_fx(cache, since: dt.date):
    """네이버 D일 종가를 Yahoo의 다음 봉과 비교한다. 둘 다 뉴욕 D일 종가 무렵의 시세다."""
    yahoo_fx = cache.read("prices", YAHOO_FX)
    yahoo_days = sorted(yahoo_fx)
    for day, ref in sorted(cache.read("prices", FX).items()):
        if day < since:
            continue
        i = bisect.bisect_right(yahoo_days, day)
        if i == len(yahoo_days):
            break
        got = yahoo_fx[yahoo_days[i]]
        if abs(got - ref) / ref > FX_GAP:
            cache.checks.append(Check(day, FX, "fx_gap", f"naver {ref} yahoo {yahoo_days[i]} 봉 {got}"))


def _cross_check_kr(sym, start, today, now, cache, naver):
    code = sym.split(".")[0]
    adjusted = {d: v for d, v in naver(code, start, today).items() if is_final(d, "XKRX", now)}
    raw = cache.read("prices", sym)
    implied = implied_dividends(raw, adjusted)
    # 수정주가는 마지막 분배 기준일부터만 원시 종가와 같다. 그 구간의 모든 날을 대조한다.
    since = max(implied, default=start)
    for day in sorted(d for d in set(adjusted) & set(raw) if d >= since):
        if adjusted[day] != raw[day]:
            cache.checks.append(Check(day, sym, "close_mismatch", f"yahoo {raw[day]} naver {adjusted[day]}"))
    yahoo_divs = cache.read("dividends", sym)
    for day, amount in implied.items():
        got = yahoo_divs.get(day)
        if got is None or abs(got - amount) > DIVIDEND_TOLERANCE * amount:
            cache.checks.append(Check(day, sym, "dividend_mismatch", f"yahoo {got} naver-implied {amount:.0f}"))
    for day, got in yahoo_divs.items():
        if day in adjusted and day not in implied and day > min(adjusted):
            cache.checks.append(Check(day, sym, "dividend_unconfirmed", f"yahoo {got}, no step in naver adjustment"))
    for day in sessions_between(start, today, "XKRX"):
        if is_final(day, "XKRX", now) and day not in raw and day not in adjusted:
            cache.checks.append(Check(day, sym, "calendar_mismatch", "XKRX session with no bar in yahoo or naver"))


def load_overrides(path: Path = DATA / "dividend_overrides.yaml") -> dict[str, dict[dt.date, float]]:
    if not path.exists():
        return {}
    out: dict[str, dict[dt.date, float]] = {}
    for row in yaml.safe_load(path.read_text(encoding="utf-8")).get("overrides") or []:
        out.setdefault(row["symbol"], {})[row["ex_date"]] = float(row["amount"])
    return out


def load_prices(cache: Cache | None = None) -> dict[str, dict[dt.date, float]]:
    cache = cache or Cache()
    return {**{s: cache.read("prices", s) for s in symbols()}, FX: settlement_fx(cache.read("prices", FX))}


def settlement_fx(naver: dict[dt.date, float]) -> dict[dt.date, float]:
    """한국 휴일의 미국 거래일은 연휴 뒤 첫 영업일 환율로 정산된다. 그 값을 그날에 붙인다.
    아직 첫 영업일 값이 없으면 그날을 비워 둔다. 그러면 cutoff가 그 앞에서 멈춘다."""
    if not naver:
        return {}
    days = sorted(naver)
    out = dict(naver)
    for d in sessions_between(days[0], days[-1], "XNYS"):
        if d not in out:
            out[d] = naver[days[bisect.bisect_right(days, d)]]
    return out


def load_dividends(cache: Cache | None = None) -> dict[str, dict[dt.date, float]]:
    """원장에 쓰는 분배금. 오버라이드가 Yahoo보다 우선한다."""
    cache = cache or Cache()
    overrides = load_overrides(cache.root / "dividend_overrides.yaml")
    return {s: {**cache.read("dividends", s), **overrides.get(s, {})} for s in symbols() if s != YAHOO_FX}
