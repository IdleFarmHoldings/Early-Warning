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


# ---------- Any country striking any other (user's choice, 2 Jan 2027) ----------

WORLD_REAL = {  # real headlines from 1-2 Jan 2027, and the forms past escalations took
    "Ukrainian missile reportedly strikes southern Russian air base - The Kyiv Independent": [("Ukraine", "Russia")],
    "Saudi-Led Coalition Says It Intercepted Houthi Missile Fired at Riyadh - The Defense Post": [("Yemen", "Saudi Arabia")],
    "Iran launches retaliatory strikes on US bases in Middle East as several countries report attacks - Zaobao":
        [("Iran", "United States")],
    "Live updates: U.S., Israel launch new strikes against Iran - PBS": [("United States", "Iran"), ("Israel", "Iran")],
    "Iran fires missiles at Israel in retaliation to US-Israeli strikes - Al Jazeera": [("Iran", "Israel")],
    "Kyiv hit by Russian missiles overnight - BBC": [("Russia", "Ukraine")],
    "China fires missiles at Taiwan as drills turn live - Reuters": [("China", "Taiwan")],
    "North Korea fires ballistic missile toward Japan - NHK": [("North Korea", "Japan")],
    "Pakistan launches strikes on Afghanistan after border attack - Al Jazeera": [("Pakistan", "Afghanistan")],
    "Thailand and Cambodia trade artillery fire in border clashes - Reuters": [("Thailand", "Cambodia")],
    "Israel strikes Hezbollah targets in Lebanon - Times of Israel": [("Israel", "Lebanon")],
    "Cuba says drones targeted in US strikes were for 'defensive' use - Reuters": [("United States", "Cuba")],
}

WORLD_NOT = [  # real or typical headlines that are not one country striking another
    "2 Indian sailors missing after tanker struck off Oman - The New Arab",
    "Two women killed from intercepted Houthi missile over Riyadh region, Saudi Arabia says - CNN",
    "Russian Sandworm group attacks energy company in Poland with DynoWiper, ESET Research discovers - ESET",
    "Trump reportedly meets with aides to discuss options for new strikes on Iran - The Guardian",
    "US warship seen off Cuba as fears of strike mount - The New Daily",
    "Australia strikes early against India in Boxing Day Test - ABC",
    "Rail workers strike across Britain - BBC",
    "China strikes trade deal with Brazil - Reuters",
    "Typhoon hits Philippines - CNN",
    "China and Australia clash over trade - ABC",
    "Fans clash after Argentina beat Brazil - ESPN",
    "India hits Australia for 350 in Perth - Cricket Australia",
]


def test_world_pairs_find_who_struck_whom():
    for t, want in WORLD_REAL.items():
        assert flash.world_pairs(t) == want, t


def test_world_pairs_ignore_other_stories():
    for t in WORLD_NOT:
        assert flash.world_pairs(t) == [], t


def wnews(titles, hours_ago=1):
    return {"world_strikes": {"items": [item(t, hours_ago) for t in titles]}}


def learned(state):
    state["flash_world_since"] = "2026-12-30T00:00:00Z"  # past the first day's learning
    return state


def test_a_war_that_is_already_going_stays_quiet():
    state = learned({"flash_pairs": {"Russia>Ukraine": "2027-01-01T10:00:00Z"}})
    titles = ["Ukrainian missile strikes Russian air base - A", "Ukraine strikes Russian refinery with drones - B",
              "Ukrainian drones hit Moscow region - C"]
    _, alerts = flash.evaluate(wnews(titles), {}, state, [], NOW, False)
    assert alerts == []


def test_a_new_front_alerts_once_with_the_evidence():
    state = learned({"flash_pairs": {"Yemen>Saudi Arabia": "2027-01-01T10:00:00Z"},
                     "us_l4_raised": {"Qatar": "2027-01-02T00:05:00Z"}})
    titles = ["Iran fires missiles at Qatar's Al Udeid base - Reuters", "Iranian missiles strike Qatar - Al Jazeera"]
    out, alerts = flash.evaluate(wnews(titles), {}, state, [], NOW, False)
    assert len(alerts) == 1
    a = alerts[0]
    assert a["title"] == "Strikes on Qatar reported" and a["priority"] == 4
    assert "Iran struck Qatar" in a["message"] and "not to travel to Qatar" in a["message"] and "petrol" in a["message"]
    assert flash.evaluate(wnews(titles), {}, state, [], NOW + timedelta(hours=1), False)[1] == []  # now known


def test_news_only_needs_three_outlets_and_says_it_is_unconfirmed():
    titles = ["China fires missiles at Taiwan as drills turn live - Reuters",
              "Chinese rockets hit Taiwan's Kinmen island - AP"]
    assert flash.evaluate(wnews(titles), {}, learned({}), [], NOW, False)[1] == []
    titles.append("China strikes Taiwan's Kinmen with artillery - BBC")
    _, alerts = flash.evaluate(wnews(titles), {}, learned({}), [], NOW, False)
    assert len(alerts) == 1 and alerts[0]["priority"] == 3 and alerts[0]["title"] == "Reports of strikes on Taiwan"
    assert "do not show it yet" in alerts[0]["message"] and "fuel, medicines" in alerts[0]["message"]


def test_the_first_day_only_learns():
    titles = ["China fires missiles at Taiwan - A", "Chinese rockets hit Taiwan - B", "China strikes Taiwan - C"]
    state = {}
    assert flash.evaluate(wnews(titles), {}, state, [], NOW, False)[1] == []
    assert "China>Taiwan" in state["flash_pairs"]


def test_strikes_on_iran_are_left_to_the_iran_rule():
    titles = ["Pakistan strikes Iran border posts with drones - A", "Pakistani jets strike Iran - B", "Pakistan bombs Iran - C"]
    assert flash.evaluate(wnews(titles), {}, learned({}), [], NOW, False)[1] == []
