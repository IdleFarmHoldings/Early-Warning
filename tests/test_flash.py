"""Conflict flash (user's choice, 2 Jan 2027): the US and Israel struck Iran about five hours after the morning
analysis, and phones got seven separate notes (Iran's internet blackout, "possible flights grounded", six US "Do Not
Travel" changes) but none said what had happened or what to do. flash.py sends one plain alert when 2+ outlets report
strikes on Iran and something measured or official agrees. Threat headlines feed the risk score, never the flash."""
import json
import sys
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "collector"))

import flash  # noqa: E402
import precursors as P  # noqa: E402

CONFIG = json.loads((Path(__file__).resolve().parent.parent / "collector" / "config.json").read_text())
IRAN = next(t for t in CONFIG["flash"]["theatres"] if t["key"] == "iran")
NOW = datetime(2027, 1, 2, 0, 20, tzinfo=timezone.utc)
flash.CFG = dict(flash.CFG, since=None)  # the tests replay 2 Jan 2027, before the check went live

REAL = [  # real headlines, 1-2 Jan 2027
    "Israel closes airspace and shuts down Ben Gurion Airport following strikes on Iran - Times of Israel",
    "US strikes target Iranian nuclear and suspected chemical weapons facilities – NYT - Iran International",
]

NOT_STRIKES = [  # real headlines that are threats, old news, or Iran striking others
    "Trump says Iran strike not imminent as oil holds near 2027 highs, markets shut for holiday - CEO Economy",
    "Tehran ‘ready for war’ as Trump eyes new Iran attacks - The Australian",
    "IDF targets Iran’s chemical weapons program, weighs strikes on energy sites - The Jerusalem Post",
    "Iran-Linked Hackers Target Israel With UEFI Wiper - BankInfoSecurity",
    "Iran Steps Up Attacks on Ships in the Middle East - OilPrice.com",
    "Iran tightens control over Strait of Hormuz, warns ships against using unauthorised routes - Middle East Monitor",
    "US hits Iran with new sanctions on oil exports - Reuters",
    "Iranian missiles strike US base in Qatar - Reuters",
    "One year after US strikes on Iran's nuclear sites, what has changed? - BBC",
]


def item(title, hours_ago=1):
    return {"title": title, "date": format_datetime(NOW - timedelta(hours=hours_ago)), "link": "https://example.com"}


def news(titles, hours_ago=1):
    return {"strikes_iran": {"items": [item(t, hours_ago) for t in titles]}}


def iran_down(pct=87):
    return {"Iran": {"ping-slash24": {"drop_pct": pct, "baseline": 900}}}


def test_real_strike_headlines_are_caught():
    assert flash.strike_headline(REAL[0], IRAN) == {"Israel"}
    assert flash.strike_headline(REAL[1], IRAN) == {"the US"}
    assert flash.strike_headline("US and Israeli jets pound Tehran overnight - AP", IRAN) == {"the US", "Israel"}
    assert flash.strike_headline("Explosions reported after U.S. strikes on Iran - CNN", IRAN) == {"the US"}


def test_threats_and_other_stories_are_not_strikes():
    for t in NOT_STRIKES:
        assert flash.strike_headline(t, IRAN) is None, t


def test_news_plus_internet_blackout_sends_one_alert():
    state = {}
    out, alerts = flash.evaluate(news(REAL), iran_down(), state, [], NOW, False)
    assert len(alerts) == 1
    a = alerts[0]
    assert a["title"] == "Strikes on Iran reported" and a["priority"] == 4 and a["channels"] == ["proactive"]
    assert "the US and Israel struck Iran" in a["message"] and "87% down" in a["message"]
    assert "petrol" in a["message"]  # what it means and what to do
    assert out["iran"]["lined_up"] and out["iran"]["outlets"] == 2
    # the same strikes do not alert again within 48 h
    _, again = flash.evaluate(news(REAL), iran_down(), state, [], NOW + timedelta(hours=6), False)
    assert again == []


def test_travel_warnings_count_as_an_official_sign():
    state = {"us_l4_raised": {"Qatar": "2027-01-02T00:05:00Z", "Bahrain": "2027-01-01T23:35:00Z",
                              "Mexico": "2027-01-01T23:00:00Z"}}
    _, alerts = flash.evaluate(news(REAL), {}, state, [], NOW, False)
    assert len(alerts) == 1 and "Bahrain and Qatar" in alerts[0]["message"] and "Mexico" not in alerts[0]["message"]


def test_news_alone_never_sends_it():
    out, alerts = flash.evaluate(news(REAL), {}, {}, [], NOW, False)
    assert alerts == [] and not out["iran"]["lined_up"]


def test_one_outlet_is_not_enough():
    _, alerts = flash.evaluate(news(REAL[:1]), iran_down(), {}, [], NOW, False)
    assert alerts == []


def test_old_stories_do_not_count():
    _, alerts = flash.evaluate(news(REAL, hours_ago=30), iran_down(), {}, [], NOW, False)
    assert alerts == []


def test_news_only_shock_is_not_a_sign_but_measured_traffic_is():
    shock_news = [{"country": "Israel", "sector": "flights", "signals": ["news"]}]
    assert flash.evaluate(news(REAL), {}, {}, shock_news, NOW, False)[1] == []
    shock_traffic = [{"country": "Israel", "sector": "flights", "signals": ["traffic", "news"]}]
    assert len(flash.evaluate(news(REAL), {}, {}, shock_traffic, NOW, False)[1]) == 1


def test_threat_headlines_light_the_risk_sign_not_the_flash():
    ind = next(i for s in P.PLAYBOOK["scenarios"] if s["key"] == "mideast" for i in s["indicators"] if i["id"] == "threat")
    ctx = {"news": {"strike_threats": {"items": [item("Tehran ‘ready for war’ as Trump eyes new Iran attacks - The Australian")]}},
           "now": NOW}
    assert P._lit(ind, ctx)
    ctx["news"]["strike_threats"]["items"] = [item("Trump rules out new Iran strikes for now - Reuters")]
    assert not P._lit(ind, ctx)


def test_stories_from_before_the_check_went_live_do_not_count(monkeypatch):
    monkeypatch.setattr(flash, "CFG", dict(flash.CFG, since="2027-01-02T12:00:00Z"))
    assert flash.evaluate(news(REAL), iran_down(), {}, [], NOW, False)[1] == []
