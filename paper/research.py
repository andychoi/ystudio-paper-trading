"""그달 시장이 왜 움직였나: 사건과 다음 달 일정(분기 점검월이면 엇갈리는 견해)을 출처와 함께 모은다.

1. collect: 헤드리스 Claude가 WebSearch로 기사를 찾아 inputs/monthly/YYYY-MM.yaml 초안을 쓴다.
2. verify: 결정적 게이트. 허용 도메인(ystudio channel.yaml research.news.allow), 게시일, robots, 원문 발췌 일치를
   확인하고 항목마다 verified와 사유를 남긴다. 리포트는 verified 항목만 싣는다(paper/monthly.py load_research).

요약 문장에는 숫자를 쓰지 않는다. 숫자는 리포트가 가격 캐시와 엔진에서만 가져온다(ystudio numbers-are-facts).
기준일(월말) 뒤에 게시·수정된 기사와 나중 일을 아는 요약은 싣지 않는다.
"""
from __future__ import annotations

import datetime as dt
import os
import re
import subprocess
from pathlib import Path

import yaml

from paper import market  # noqa: F401  ystudio engine 경로를 sys.path에 넣는다
from research.article_fetch import Robots, _get  # noqa: E402
from research.brief_gate import EXCERPT_CHARS, norm  # noqa: E402
from research.news_scan import allow_list, on_allowlist  # noqa: E402

from paper.engine import month_end
from paper.snapshot import ROOT, load_assumptions

RESEARCH = ROOT / "inputs" / "monthly"
SETTINGS = ROOT / ".claude" / "settings.research.json"
CLAUDE = Path(os.environ.get("CLAUDE_BIN", Path.home() / ".local" / "bin" / "claude"))
PUBLISHED_SLACK = dt.timedelta(days=3)  # 사건 전날 나온 예고 기사까지. 위쪽(기준일 뒤)으로는 하루도 허용하지 않는다
# 기준일(월말) 뒤에 알게 된 것을 쓰지 않는다. 요약에 이런 말이 있으면 나중 일을 아는 문장이다.
HINDSIGHT = re.compile(r"결국|나중에|훗날|이후로도|이듬해|다음 달|그 뒤로|뒤늦게")
MODIFIED = (re.compile(r'"dateModified"\s*:\s*"(\d{4}-\d{2}-\d{2})'),
            re.compile(r'<meta[^>]+(?:article:modified_time|og:updated_time|itemprop="dateModified")[^>]*>', re.I))
ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
TIMEOUT_S = 1200
MOVE_SYMBOLS = {"^GSPC": "S&P 500", "^IXIC": "나스닥 종합", "^KS11": "KOSPI"}
MARKET_SYMBOLS = {"us": ("^GSPC", "^IXIC"), "kr": ("^KS11",), "fx": (market.FX,)}  # 사건이 난 시장의 지수(환율 사건은 원/달러)만 붙인다
# 통화가 주어인 사건. 요약이 이 말을 담으면 market은 fx여야 하고, fx 사건은 이 말을 담아야 한다.
CURRENCY = re.compile(r"원화|환율|외환|원/달러|달러[가는]? ?(크게 )?(약세|강세)")
MONTH_WORD = re.compile(r"(?<!\d)(1[0-2]|[1-9])월")
EVENT_KEYS = ("id", "date", "market", "summary", "title", "url", "publisher", "published", "excerpt")
CALENDAR_KEYS = ("id", "date", "what", "title", "url", "publisher", "published", "excerpt")
VIEW_KEYS = ("id", "side", "summary", "title", "url", "publisher", "published", "excerpt")
# 분기 점검월에만 모은다. 분기 리포트 전망 장면이 양쪽 견해를 하나씩 싣는다.
SIDES = {"risk_on": "주식에 우호적인 견해", "risk_off": "주식에 신중한 견해"}
SECTIONS = (("events", EVENT_KEYS, "event"), ("calendar", CALENDAR_KEYS, "calendar"), ("views", VIEW_KEYS, "view"))


class ResearchError(RuntimeError):
    pass


def path_for(month: str, root: Path = RESEARCH) -> Path:
    return root / f"{month}.yaml"


def load(month: str, root: Path = RESEARCH) -> dict:
    return yaml.safe_load(path_for(month, root).read_text(encoding="utf-8")) or {}


def _bounds(month: str) -> tuple[dt.date, dt.date]:
    y, m = (int(x) for x in month.split("-"))
    return dt.date(y, m, 1), month_end(y, m)


def _quarter_start(month: str) -> dt.date:
    y, m = (int(x) for x in month.split("-"))
    k = y * 12 + m - 1 - 2
    return dt.date(k // 12, k % 12 + 1, 1)


def is_review(month: str) -> bool:
    return int(month[5:]) in load_assumptions()["rebalance"]["review_months"]


def prompt(month: str, snap: dict, out: Path) -> str:
    first, last = _bounds(month)
    nxt = last + dt.timedelta(days=1)
    idx = snap["markets"].get("indices", {})
    moves = ", ".join(f"{MOVE_SYMBOLS.get(s, s)} {100 * x['change']:+.2f}%" for s, x in idx.items() if s in MOVE_SYMBOLS)
    fx = 100 * snap["markets"]["fx"]["change"]
    allow = ", ".join(allow_list(market.YSTUDIO))
    return f"""You are researching why markets moved in {first:%B %Y} ({first} to {last}) for a Korean monthly portfolio report.
Write as of {last}, the report's base date. Use only articles published on or before {last} and only what was known by
then. Never mention anything that happened after {last}, how things turned out later, or what came next, even if you know it.
Month moves (our price cache): {moves}, USD/KRW {fx:+.2f}%, US 10-year yield change {idx.get('^TNX', {}).get('change_pp', 0):+.2f}pp.

Task:
1. Use WebSearch to find the 2 or 3 events that most explain these moves (Fed decisions, inflation or jobs data, tariffs,
   earnings, Korea-specific news for KOSPI, and what moved the won against the dollar). If USD/KRW moved more than
   2% in the month, include at least one event that explains the won's move and mark it market: fx. Each must be reported by an article on one of these hosts only:
   {allow}. Never cite any other host, Google News, or an aggregator. bls.gov refuses automated checks, so cite its releases through another listed host.
2. Find up to 3 dated events scheduled in {nxt:%B %Y} (FOMC meeting, CPI release, jobs report) that were announced
   by {last}, each with an article or official page on the same hosts published by {last}.
3. Open each article with WebFetch and copy one sentence from its body verbatim (20 to 400 characters, English as written).

Write the YAML file {out} with exactly this shape and nothing else:
month: "{month}"
reviewed: false
events:
  - id: s1
    date: YYYY-MM-DD        # the day the event happened, inside {month}
    market: us               # fx if the event is about the won or the dollar itself (currency moves, FX intervention or policy);
                             # otherwise us if it happened in US trading hours or moved US stocks first, kr for Korea or Asia
    summary: 한국어 한 문장. 월은 "10월"처럼 쓰고, 그 밖의 숫자(퍼센트, 금액, 날짜)는 쓰지 않는다. 숫자를 한글로 풀어 쓰지도 않는다.
    title: article title as published
    url: https://...
    publisher: CNBC          # the outlet
    published: YYYY-MM-DD   # article date, between {first - PUBLISHED_SLACK} and {last}
    excerpt: "verbatim sentence from the article body"
calendar:
  - id: c1
    date: YYYY-MM-DD        # inside {nxt:%Y-%m}
    what: 한국어 짧은 명사구, 월 표기 외 숫자 없이 (예: 미국 11월 고용보고서 발표)
    title: ...
    url: https://...
    publisher: ...
    published: YYYY-MM-DD   # on or before {last}
    excerpt: "verbatim sentence that states the date"

{_views_task(month) if is_review(month) else ""}
Rules: no digits in summary or what except a month written like "10월"; never spell numbers out in Korean words. Never add a forecast or a buy or sell view of your own; a views item only reports what a named institution published by then. Only facts the excerpt supports.
If you cannot find a qualifying article for an item, leave it out. Do not write any other file.
"""


def _views_task(month: str) -> str:
    q0, (_, last) = _quarter_start(month), _bounds(month)
    return f"""
Quarterly review month: also add a views section with exactly one item per side, opposing each other on stocks for the
next quarter. risk_on = a reasoned case for staying invested in equities, risk_off = a reasoned case for caution.
Each must be an outlook or strategy article from the same hosts, published between {q0} and {last}, by a named
institution or analyst. Copy one verbatim sentence that states the view.
views:
  - id: v1
    side: risk_on
    summary: 한국어 한 문장, 누가 어떤 근거로 어떤 견해인지. 월 표기 외 숫자 없이.
    title: ...
    url: https://...
    publisher: ...
    published: YYYY-MM-DD
    excerpt: "verbatim sentence"
  - id: v2
    side: risk_off
    ...
"""


def collect(month: str, snap: dict, root: Path = RESEARCH, run=subprocess.run) -> Path:
    """헤드리스 Claude가 초안을 쓴다. 쓰기 권한은 inputs/monthly/ 아래뿐이다(.claude/settings.research.json)."""
    out = path_for(month, root)
    out.parent.mkdir(parents=True, exist_ok=True)
    if not CLAUDE.exists():
        raise ResearchError(f"claude CLI가 없다: {CLAUDE}")
    res = run([str(CLAUDE), "-p", prompt(month, snap, out), "--permission-mode", "dontAsk", "--settings", str(SETTINGS),
               "--output-format", "json"], cwd=ROOT, capture_output=True, text=True, timeout=TIMEOUT_S)
    if res.returncode != 0 or not out.exists():
        raise ResearchError(f"research run failed (exit {res.returncode}): {(res.stderr or res.stdout)[-400:]}")
    return out


def _date(x) -> dt.date | None:
    if isinstance(x, dt.date):
        return x
    try:
        return dt.date.fromisoformat(str(x))
    except ValueError:
        return None


def _problems(item: dict, keys, month: str, kind: str, allow) -> list[str]:
    first, last = _bounds(month)
    out = [f"missing {k}" for k in keys if not item.get(k)]
    if out:
        return out
    text = item["what"] if kind == "calendar" else item["summary"]
    if re.search(r"\d", MONTH_WORD.sub("", str(text))):
        out.append("digits in summary")
    if HINDSIGHT.search(str(text)):
        out.append("hindsight wording in summary")
    if not on_allowlist(str(item["url"]), allow):
        out.append("host not on research.news.allow")
    day, pub = _date(item.get("date")), _date(item["published"])
    if kind == "event":
        if item["market"] not in MARKET_SYMBOLS:
            out.append("market must be us, kr or fx")
        elif CURRENCY.search(str(text)) and item["market"] != "fx":
            out.append("currency event must use market fx")
        elif item["market"] == "fx" and not CURRENCY.search(str(text)):
            out.append("fx event summary must be about the won or the dollar")
    if kind == "view":
        if item["side"] not in SIDES:
            out.append("side must be risk_on or risk_off")
        pub = _date(item["published"])
        if pub is None:
            return out + ["bad date"]
        if not _quarter_start(month) - PUBLISHED_SLACK <= pub <= last:
            out.append("published outside the quarter window")
        return out + _excerpt_problems(item)
    if day is None or pub is None:
        return out + ["bad date"]
    if kind == "event":
        if not first <= day <= last:
            out.append("event date outside the month")
        if not first - PUBLISHED_SLACK <= pub <= last:
            out.append("published outside the month window")
    else:
        nxt = last + dt.timedelta(days=1)
        if (day.year, day.month) != (nxt.year, nxt.month):
            out.append("calendar date not in the next month")
        if pub > last:
            out.append("published after the month end")
    return out + _excerpt_problems(item)


def _excerpt_problems(item: dict) -> list[str]:
    lo, hi = EXCERPT_CHARS
    return [] if lo <= len(str(item["excerpt"])) <= hi else [f"excerpt must be {lo}-{hi} characters"]


def extract(page: str, url: str) -> str:
    """기사 본문. ystudio article_fetch.extract와 같은 설정이되 deduplicate는 끈다. trafilatura의 중복 제거는
    프로세스 전체에 걸린 캐시라, 한 번 본 문단을 다음 페이지에서 지워 맞는 발췌도 탈락시킨다(백필은 한 프로세스에서 여러 달을 본다)."""
    import trafilatura

    return trafilatura.extract(page, url=url, include_comments=False, include_tables=False, favor_precision=True,
                               deduplicate=False) or ""


def article_paragraphs(page: str, body: str) -> str:
    """trafilatura가 잘라 낸 본문 뒷부분. Yahoo 기사는 뒷문단을 '더 보기'(read-more) 안에 숨기고, trafilatura는 거기서 멈춘다.
    추출된 본문의 첫 줄을 담은 <article> 하나의 <p> 문단만 읽는다. 그 밖의 문단(관련 기사, 사이드바)은 읽지 않는다."""
    import lxml.html

    head = norm(body.strip().splitlines()[0])[:80] if body.strip() else ""
    if not head:
        return ""
    try:
        tree = lxml.html.fromstring(page)
    except (ValueError, lxml.etree.ParserError):
        return ""
    for art in tree.xpath("//article"):
        paras = [p.text_content() for p in art.xpath(".//p")]
        if head in norm(" ".join(paras)):
            return "\n".join(paras)
    return ""


def modified_on(html: str) -> dt.date | None:
    """기사가 밝힌 마지막 수정일. 지금 받은 본문이 기준일 뒤에 고쳐졌다면 발췌가 나중에 덧붙은 문장일 수 있다.
    <meta>(article:modified_time, og:updated_time, itemprop=dateModified)가 그 기사 자신의 값이다. 없을 때만
    문서의 첫 dateModified를 쓴다. 페이지에 함께 실린 다른 기사(관련·최신 기사 목록)의 날짜를 읽지 않기 위해서다."""
    found = [d for tag in MODIFIED[1].findall(html) for d in ISO_DAY.findall(tag)[:1]]
    if not found:
        first = MODIFIED[0].search(html)
        found = [first.group(1)] if first else []
    days = [d for d in map(_date, found) if d]
    return max(days) if days else None


def verify(month: str, root: Path = RESEARCH, get=_get, robots: Robots | None = None,
           now: dt.datetime | None = None) -> dict:
    """항목마다 verified와 reason을 쓴다. 다시 돌려도 같은 페이지면 같은 결과다."""
    path = path_for(month, root)
    data = load(month, root)
    allow = allow_list(market.YSTUDIO)
    robots = robots or Robots(get)
    pages: dict[str, tuple[str, dt.date | None]] = {}
    counts = {"verified": 0, "rejected": 0}
    for key, keys, kind in SECTIONS:
        for item in data.get(key) or []:
            problems = _problems(item, keys, month, kind, allow)
            if not problems:
                url = str(item["url"])
                try:
                    if not robots.allowed(url):
                        problems.append("robots.txt disallows")
                    else:
                        if url not in pages:
                            raw = get(url)
                            body = extract(raw, url)
                            pages[url] = (body, article_paragraphs(raw, body), modified_on(raw))
                        body, rest, modified = pages[url]
                        if modified and modified > _bounds(month)[1]:
                            problems.append(f"page modified after the base date ({modified})")
                        elif norm(str(item["excerpt"])) not in norm(body) and norm(str(item["excerpt"])) not in norm(rest):
                            problems.append("excerpt not found in the article body")
                except Exception as e:  # 받지 못한 페이지는 확인할 수 없으니 싣지 않는다
                    problems.append(f"fetch failed: {type(e).__name__}")
            item["verified"] = not problems
            item["reason"] = "; ".join(problems) if problems else "ok"
            item.pop("moves", None)  # 지수 변화는 리포트가 가격 캐시에서 계산한다(paper/monthly.event_moves)
            counts["verified" if not problems else "rejected"] += 1
    data["checked_at"] = (now or dt.datetime.now(dt.timezone.utc)).isoformat(timespec="seconds")
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=200), encoding="utf-8")
    return counts


def run_month(month: str, snap: dict, log=print, root: Path = RESEARCH, collect_fn=collect, verify_fn=verify) -> dict | None:
    """배치용. 파일이 없으면 수집하고, 있으면 다시 검증만 한다. 실패해도 리포트는 막지 않는다."""
    try:
        if not path_for(month, root).exists():
            collect_fn(month, snap, root)
        counts = verify_fn(month, root)
        log(f"research {month} verified={counts['verified']} rejected={counts['rejected']}")
        return counts
    except Exception as e:
        log(f"research {month} failed: {e}")
        return None
