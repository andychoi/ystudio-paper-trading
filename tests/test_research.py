import datetime as dt

import yaml

from paper import research

SENTENCE = "The Federal Reserve held its benchmark rate steady on Wednesday, citing elevated uncertainty."
BODY = " ".join(f"Paragraph {i} explains the market context in plain words for readers." for i in range(12))
PAGE = f"<html><head><title>Fed holds</title></head><body><article><h1>Fed holds</h1><p>{BODY}</p><p>{SENTENCE}</p><p>{BODY}</p></article></body></html>"
ROBOTS = {"https://www.cnbc.com/robots.txt": "User-agent: *\nDisallow: /blocked/\n"}


def fake_get(url):
    if url in ROBOTS:
        return ROBOTS[url]
    if "/missing/" in url:
        raise OSError("down")
    return PAGE


def event(**kw):
    item = {"id": "s1", "date": "2026-11-18", "market": "us", "summary": "미국 연준이 기준금리를 동결했다.", "title": "Fed holds",
            "url": "https://www.cnbc.com/2026/11/18/fed.html", "publisher": "CNBC", "published": "2026-11-18",
            "excerpt": SENTENCE}
    return {**item, **kw}


def cal(**kw):
    item = {"id": "c1", "date": "2026-12-10", "what": "미국 연준 통화정책회의", "title": "Fed calendar",
            "url": "https://www.cnbc.com/2026/11/20/calendar.html", "publisher": "CNBC", "published": "2026-11-20",
            "excerpt": SENTENCE}
    return {**item, **kw}


def run(tmp_path, events, calendar=()):
    (tmp_path / "2026-11.yaml").write_text(yaml.safe_dump({"month": "2026-11", "events": events, "calendar": list(calendar)}),
                                          encoding="utf-8")
    counts = research.verify("2026-11", tmp_path, get=fake_get, now=dt.datetime(2026, 12, 2))
    return counts, research.load("2026-11", tmp_path)


def reasons(data, key="events"):
    return {x["id"]: x["reason"] for x in data[key]}


def test_an_allowed_dated_article_with_a_verbatim_excerpt_passes_and_gets_cache_moves(tmp_path):
    counts, data = run(tmp_path, [event()], [cal()])
    assert counts == {"verified": 2, "rejected": 0}
    assert data["events"][0]["verified"] is True
    assert "moves" not in data["events"][0]  # 숫자는 리포트가 가격 캐시에서 계산한다


def test_month_words_are_the_only_digits_allowed(tmp_path):
    counts, data = run(tmp_path, [event(summary="미국 10월 소비자물가가 예상보다 높았다.", market="kr")])
    assert counts["verified"] == 1


def test_the_gate_rejects_each_failure_with_a_reason(tmp_path):
    bad = [
        event(id="host", url="https://news.example.com/a"),
        event(id="digits", summary="연준이 10월에 0.25%p 내렸다."),
        event(id="market", market="eu"),
        event(id="late", published="2026-12-09"),
        event(id="outside", date="2026-10-30"),
        event(id="robots", url="https://www.cnbc.com/blocked/a"),
        event(id="paraphrase", excerpt="The Fed kept its benchmark rate unchanged on Wednesday because of uncertainty."),
        event(id="down", url="https://www.cnbc.com/missing/a"),
        event(id="short", excerpt="Fed held."),
        event(id="nourl", url=""),
    ]
    counts, data = run(tmp_path, bad, [cal(id="wrongmonth", date="2027-01-05"), cal(id="future", published="2026-12-01")])
    assert counts == {"verified": 0, "rejected": 12}
    got = reasons(data)
    assert "host not on" in got["host"]
    assert "digits" in got["digits"]
    assert "market must be" in got["market"]
    assert "published outside" in got["late"]
    assert "outside the month" in got["outside"]
    assert "robots" in got["robots"]
    assert "excerpt not found" in got["paraphrase"]
    assert "fetch failed" in got["down"]
    assert "excerpt must be" in got["short"]
    assert "missing url" in got["nourl"]
    cal_got = reasons(data, "calendar")
    assert "next month" in cal_got["wrongmonth"] and "after the month end" in cal_got["future"]
    assert not any(x["verified"] for x in data["events"] + data["calendar"])


def test_reverify_is_stable(tmp_path):
    run(tmp_path, [event(), event(id="s2", excerpt="This sentence is not in the article at all, really.")])
    first = (tmp_path / "2026-11.yaml").read_text(encoding="utf-8")
    research.verify("2026-11", tmp_path, get=fake_get, now=dt.datetime(2026, 12, 2))
    assert (tmp_path / "2026-11.yaml").read_text(encoding="utf-8") == first


def test_batch_step_never_raises(tmp_path):
    logs = []

    def boom(*a, **k):
        raise RuntimeError("no network")

    assert research.run_month("2026-11", {}, log=logs.append, root=tmp_path, collect_fn=boom) is None
    assert "research 2026-11 failed" in logs[0]


def test_nothing_after_the_base_date_gets_in(tmp_path):
    """기준일(월말) 뒤에 게시·수정된 페이지와 나중 일을 아는 요약은 싣지 않는다."""
    updated = PAGE.replace("<head>", '<head><script type="application/ld+json">{"dateModified": "2026-12-01T08:00:00Z"}</script>')
    pages = {"https://www.cnbc.com/2026/11/30/live.html": updated}

    def get(url):
        return pages.get(url) or fake_get(url)

    items = [event(id="updated", url="https://www.cnbc.com/2026/11/30/live.html"),
             event(id="nextday", published="2026-12-01"),
             event(id="hindsight", summary="미국 연준이 기준금리를 동결했고 결국 다음 회의에서 올렸다.")]
    (tmp_path / "2026-11.yaml").write_text(yaml.safe_dump({"month": "2026-11", "events": items}), encoding="utf-8")
    counts = research.verify("2026-11", tmp_path, get=get, now=dt.datetime(2026, 12, 2))
    got = reasons(research.load("2026-11", tmp_path))
    assert counts == {"verified": 0, "rejected": 3}
    assert "page modified after the base date (2026-12-01)" in got["updated"]
    assert "published outside" in got["nextday"]
    assert "hindsight" in got["hindsight"]


def test_views_need_a_side_and_a_date_inside_the_quarter(tmp_path):
    view = {"id": "v1", "side": "risk_on", "summary": "한 운용사는 실적 개선을 근거로 주식 비중 유지를 권했다.", "title": "Outlook",
            "url": "https://www.cnbc.com/2026/10/01/outlook.html", "publisher": "CNBC", "published": "2026-10-01", "excerpt": SENTENCE}
    bad = [{**view, "id": "v2", "side": "neutral"}, {**view, "id": "v3", "published": "2026-08-20"}]
    (tmp_path / "2026-11.yaml").write_text(yaml.safe_dump({"month": "2026-11", "views": [view, *bad]}), encoding="utf-8")
    counts = research.verify("2026-11", tmp_path, get=fake_get, now=dt.datetime(2026, 12, 2))
    got = reasons(research.load("2026-11", tmp_path), "views")
    assert counts == {"verified": 1, "rejected": 2}, got
    assert "side must be" in got["v2"] and "quarter window" in got["v3"]


def test_modified_date_is_the_articles_own_not_a_related_story_on_the_page():
    page = ('<meta property="article:modified_time" content="2026-11-05T21:16:39+0000"/>'
            '<script>{"dateModified":"2026-11-05T21:16:39+0000"} {"related":{"dateModified":"2026-12-03T01:23:50+0000"}}</script>')
    assert research.modified_on(page) == dt.date(2026, 11, 5)
    assert research.modified_on('<script>{"dateModified":"2026-12-01T08:00:00Z"} {"dateModified":"2026-11-02"}</script>') == dt.date(2026, 12, 1)
    assert research.modified_on("<p>no dates</p>") is None


def test_paragraphs_hidden_behind_read_more_count_but_sidebars_do_not():
    hidden = "The won has gained more than 7.5% this month as companies repatriated dollars."
    side = "A different story in the sidebar says the won will crash next year, analysts warned."
    page = (f"<html><body><article><h1>Won</h1><p>{BODY}</p>"
            f"<div class='read-more-wrapper'><p>{hidden}</p></div></article>"
            f"<aside><p>{side}</p></aside></body></html>")
    body = research.extract(page, "https://finance.yahoo.com/a")
    rest = research.article_paragraphs(page, body)
    assert hidden in rest and side not in rest
    assert research.article_paragraphs("<html><body><p>x</p></body></html>", "") == ""


def test_currency_events_must_be_marked_fx_and_fx_events_must_be_about_currency(tmp_path):
    won = "원화가 달러 대비 크게 강세를 보였다."
    counts, data = run(tmp_path, [event(id="s1", market="fx", summary=won),
                                  event(id="s2", market="kr", summary=won),
                                  event(id="s3", market="fx", summary="미국 연준이 기준금리를 동결했다.")])
    got = {e["id"]: e["reason"] for e in data["events"]}
    assert got["s1"] == "ok"
    assert "currency event must use market fx" in got["s2"]
    assert "fx event summary must be about" in got["s3"]
