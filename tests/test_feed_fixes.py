"""Fixes for feeds that stopped working from GitHub's servers (checked 29 Nov 2026)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "collector"))

import localsa  # noqa: E402
import sources  # noqa: E402
from common import CONFIG, now_utc  # noqa: E402
from rules import evaluate  # noqa: E402

NEWS_RSS = b'''<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Critical vulnerabilities in Fortinet products - Cyber.gov.au</title><link>https://news.google.com/a1</link>
<guid>g1</guid><pubDate>Fri, 27 Nov 2026 03:00:00 GMT</pubDate></item></channel></rss>'''
ACSC_RSS = NEWS_RSS.replace(b"news.google.com/a1", b"www.cyber.gov.au/alerts/x").replace(b"g1", b"acsc-x")


def test_cfs_incidents_read_from_map_service():
    data = {"features": [{"attributes": {"incident_name": "Grass Fire", "name": "SOMEWHERE", "status": "Going",
                                         "region": "Region 2", "event": "Grass Fire"}},
                         {"attributes": {"incident_name": "Vehicle Accident", "name": "ELSEWHERE", "status": "Complete"}}]}
    inc = localsa.parse_cfs_incidents(data)
    assert [i["fire"] for i in inc] == [True, False]
    assert inc[0]["type"] == "Grass Fire" and inc[0]["where"] == "SOMEWHERE" and inc[0]["status"] == "Going"


def test_cfs_incidents_fall_back_and_name_an_html_page(monkeypatch):
    page = b'<html><head><title>SA ESS - File Unavailable</title></head><body>File currently unavailable</body></html>'
    good = b'{"features": [{"attributes": {"incident_name": "Grass Fire", "name": "X", "status": "Going"}}]}'
    monkeypatch.setattr(localsa, "http_get", lambda url, timeout=25, accept="*/*": page if "geohub" in url else good)
    assert localsa.read_cfs_incidents({})[0]["fire"]
    empty_map = b'{"fields": [], "features": []}'
    monkeypatch.setattr(localsa, "http_get", lambda url, timeout=25, accept="*/*": empty_map if "geohub" in url else page)
    try:
        localsa.read_cfs_incidents({})
        raise AssertionError("an empty map service must not count as 'no fires'")
    except RuntimeError as e:
        assert "empty" in str(e)
    monkeypatch.setattr(localsa, "http_get", lambda url, timeout=25, accept="*/*": page)
    try:
        localsa.read_cfs_incidents({})
        raise AssertionError("should fail")
    except RuntimeError as e:
        assert "File Unavailable" in str(e) and "geohub" in str(e) and "data.eso" in str(e)


def test_acsc_falls_back_to_news_and_never_pushes_from_it(monkeypatch):
    def blocked(url, timeout=25, accept="*/*"):
        if "cyber.gov.au/rss" in url:
            raise TimeoutError("The read operation timed out")
        return NEWS_RSS
    monkeypatch.setattr(sources, "http_get", blocked)
    res = sources.fetch_acsc()
    assert res["items"][0]["via"] == "news" and "using news search" in res["errors"][0]
    now = now_utc()
    state = {}
    evaluate({"acsc": {"items": []}}, state, [], now)  # bootstrap: first run never pushes
    alerts, state, _ = evaluate({"acsc": res}, state, [], now)
    assert not [a for a in alerts if a["title"].startswith("ACSC")]


def test_acsc_direct_feed_still_pushes(monkeypatch):
    monkeypatch.setattr(sources, "http_get", lambda url, timeout=25, accept="*/*": ACSC_RSS)
    res = sources.fetch_acsc()
    assert isinstance(res, list) and res[0]["link"].startswith("https://www.cyber.gov.au")
    state = {}
    first = [dict(res[0], id="older")]
    alerts, state, _ = evaluate({"acsc": first}, state, [], now_utc())
    assert not [a for a in alerts if a["title"].startswith("ACSC")]  # first sight is silent
    alerts, state, _ = evaluate({"acsc": res}, state, [], now_utc())
    assert [a for a in alerts if a["title"].startswith("ACSC")] or not CONFIG["acsc_push_all"]


def test_news_fallback_does_not_prime_the_direct_feed(monkeypatch):
    """If cyber.gov.au starts answering again, its backlog must not all push at once."""
    state = {}
    evaluate({"acsc": {"items": [{"id": "n1", "title": "t", "link": "l", "date": "", "via": "news"}]}}, state, [], now_utc())
    alerts, state, _ = evaluate({"acsc": [{"id": "a1", "title": "Old alert", "link": "l", "date": ""}]}, state, [], now_utc())
    assert not [a for a in alerts if a["title"].startswith("ACSC")]


def test_navwarn_is_switched_off():
    assert CONFIG["navwarn"]["enabled"] is False
