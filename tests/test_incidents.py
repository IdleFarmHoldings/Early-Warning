import sys
from datetime import timedelta
from email.utils import format_datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "collector"))

from common import now_utc  # noqa: E402
import incidents as I  # noqa: E402

NOW = now_utc().replace(second=0, microsecond=0)


def item(title, mins_ago=30):
    return {"title": title, "date": format_datetime(NOW - timedelta(minutes=mins_ago)), "link": "https://x/" + title[:10]}


def feed(*titles, key="cloud"):
    return {key: {"items": [item(t, 20 * i + 5) for i, t in enumerate(titles)]}}


def by_target(scored):
    return {s["target"]: s for s in scored}


def test_microsoft_outage_in_sa_is_warning():
    news = feed("Microsoft Outlook outage disrupts email services across Australia - Glam Adelaide",
                "Microsoft crash hits hospitals and spy agency - Adelaide Now",
                "SA Govt update as Microsoft outage disrupts ASIO - InDaily South Australia",
                "Microsoft outage recovery 'not progressing as expected' - Michael West Media",
                "A global Microsoft 365 outage has hit thousands - The Guardian")
    s = by_target(I.triage(news, NOW, {}))["Microsoft"]
    assert (s["proximity"], s["criticality"], s["severity"]) == (3, 2, "Warning")
    assert "Proximity" in s["rationale"] and "Velocity" in s["rationale"] and "Criticality" in s["rationale"]


def test_bank_outage_spreading_in_australia_from_news_only_is_a_warning():
    news = feed("CommBank outage leaves Australians unable to pay - ABC News",
                "Westpac and NAB customers report card payments down nationwide - 9News",
                "EFTPOS outage hits supermarkets and airports across Australia - SMH",
                "Banks confirm payments outage, thousands stranded at checkouts - The Guardian",
                "ATMs down as bank outage spreads - news.com.au", key="bank_outage")
    s = by_target(I.triage(news, NOW, {}))["Banking & payments"]
    # Critical-grade, but only news says so: one Warning buzz, flagged for the analysis to confirm (24 Nov 2026)
    assert s["severity"] == "Warning" and s["criticality"] == 3 and s["velocity"] == 3
    assert s["news_only_critical"] is True


def test_obscure_app_overseas_is_info():
    news = feed("Little-known note app Zappy down for some users in Germany - TechBlog")
    s = I.triage(news, NOW, {})[0]
    assert s["severity"] == "Info" and s["proximity"] == 0


def test_single_unconfirmed_report_never_pushes():
    news = feed("Optus outage? Some users say mobile network down - Reddit roundup")
    s = I.triage(news, NOW, {})[0]
    assert s["criticality"] == 4 and s["severity"] in ("Info", "Warning")
    assert s["confirmed"] is False and s["severity"] == "Info"


def test_carrier_telemetry_counts_as_core_incident():
    tele = {"Telstra": {"bgp": {"drop_pct": 0}, "ping-slash24": {"drop_pct": 35}}}
    s = by_target(I.triage({}, NOW, {}, telecom=tele))["Phone & internet networks"]
    assert s["criticality"] == 4 and s["confirmed"]


def test_old_and_non_live_headlines_are_ignored():
    news = {"cloud": {"items": [item("Microsoft outage hits Australia - ABC", mins_ago=60 * 30),
                                item("Cloud outage market size to exceed $5 billion - PR Wire")]}}
    assert I.triage(news, NOW, {}) == []


def test_alerts_once_then_again_only_when_severity_rises():
    state = {}
    warn = feed("Microsoft outage hits Adelaide hospitals - Adelaide Now", "Microsoft 365 down across Australia - ABC")
    a1 = I.incident_alerts(I.triage(warn, NOW, state), state, NOW, first_run=False)
    assert len(a1) == 1 and a1[0]["channels"] == ["proactive"] and a1[0]["priority"] == 4
    a2 = I.incident_alerts(I.triage(warn, NOW + timedelta(minutes=15), state), state, NOW + timedelta(minutes=15), False)
    assert a2 == []
    # Same target escalates to Critical (simulated) -> re-alert on both channels
    sc = I.triage(warn, NOW + timedelta(minutes=30), state)
    sc[0]["severity"] = "Critical"
    a3 = I.incident_alerts(sc, state, NOW + timedelta(minutes=30), False)
    assert len(a3) == 1 and set(a3[0]["channels"]) == {"proactive", "reactive"} and a3[0]["priority"] == 5


def test_old_two_part_record_does_not_crash_or_resend():
    # Records saved before the "last live report" field had only "<when>|<severity>" (live state, Nov 2026).
    state = {"cooldown": {"inc-microsoft": "2026-11-16T13:34:00Z|Warning"}}
    warn = feed("Microsoft outage hits Adelaide hospitals - Adelaide Now", "Microsoft 365 down across Australia - ABC")
    assert I.incident_alerts(I.triage(warn, NOW, state), state, NOW, first_run=False) == []
    assert state["cooldown"]["inc-microsoft"].count("|") == 3, "record upgraded to the four-part form"
    # ...but it still re-alerts if the same incident gets worse
    sc = I.triage(warn, NOW + timedelta(minutes=15), state)
    sc[0]["severity"] = "Critical"
    out = I.incident_alerts(sc, state, NOW + timedelta(minutes=15), False)
    assert len(out) == 1 and set(out[0]["channels"]) == {"proactive", "reactive"}


def test_unreadable_record_does_not_stop_alerts():
    state = {"cooldown": {"inc-microsoft": "garbage|Warning|not-a-time"}}
    warn = feed("Microsoft outage hits Adelaide hospitals - Adelaide Now", "Microsoft 365 down across Australia - ABC")
    assert I.incident_alerts(I.triage(warn, NOW, state), state, NOW, first_run=False) == []


def test_first_run_is_silent():
    state = {}
    warn = feed("Microsoft outage hits Adelaide hospitals - Adelaide Now", "Microsoft 365 down across Australia - ABC")
    assert I.incident_alerts(I.triage(warn, NOW, state), state, NOW, first_run=True) == []


def test_immigration_visas_and_statistics_are_not_bank_outages():
    assert I.classify("Global Microsoft outage: New Zealand suspends visa processing")[1] == "Microsoft"
    assert I.classify("Immigration Online: Microsoft outage blocks visa applications")[1] == "Microsoft"
    assert I.classify("Visa card payments down across Australia")[1] == "Banking & payments"
    assert I.classify("NAB app down for thousands")[1] == "Banking & payments"
    assert I.classify("Snab Ltd shares fall")[1] is None
    news = feed("UK student visa applications down 31% as Russell Group warns of volatility - The PIE News")
    assert I.triage(news, NOW, {}) == []


def test_aftermath_and_unrelated_headlines_do_not_alert():
    """Replay of real headlines from 13-16 Nov 2026 that each pushed a phone alert under the old rules."""
    from datetime import datetime, timezone
    from email.utils import format_datetime
    import incidents
    now = datetime(2026, 11, 15, 2, 0, tzinfo=timezone.utc)

    def news(titles, feed="cloud"):
        return {feed: {"items": [{"title": t, "date": format_datetime(now - timedelta(minutes=20 + i)), "link": ""}
                                 for i, t in enumerate(titles)]}}
    after = ["Microsoft 365 services fully restored after global outage - Reuters",
             "Microsoft 'deeply sorry' as services restored after global outage - Nine.com.au",
             "Insurers dodge payouts after global Microsoft outage - The Australian",
             "Microsoft restores services after network outage, rules out cyberattack - ET Datacenters",
             "The Microsoft Global Outage: Should The Gulf Be Worried? – Analysis - Eurasia Review",
             "Microsoft 365 outage loss estimates range from minimal to US$700 million - Insurance Business"]
    state = {}
    scored = incidents.triage(news(after), now, state)
    assert incidents.incident_alerts(scored, state, now, False) == [], [s["severity"] for s in scored]
    # unrelated stories about different companies no longer add up to one "Other services outage in SA"
    mixed = ["Workday Outage Locks Employees at Thousands of Companies Out of Accounts - Adelaide Now",
             "1,000 servers suspected of powering AI-driven cyberattacks identified worldwide - InDaily",
             "UK student visa applications down 31% as Russell Group warns of volatility - The Guardian"]
    state = {}
    assert incidents.incident_alerts(incidents.triage(news(mixed), now, state), state, now, False) == []
    # a live Coles cyber attack alerts once, named properly, and stays quiet as follow-up stories arrive
    coles = ["Coles investigates cyber attack but provides little detail - ABC News",
             "Coles investigates cyber-attack and apologises to customers - The Guardian",
             "Major supermarket chain Coles suffers cyber attack - News24",
             "Coles Group investigating a cyber incident - iTnews"]
    state = {}
    out = incidents.incident_alerts(incidents.triage(news(coles, "cyber_au"), now, state), state, now, False)
    assert len(out) == 1 and out[0]["title"] == "Supermarkets & food: cyber attack in Australia", out
    assert "wary of emails" in out[0]["message"]
    later = now + timedelta(hours=13)
    more = {"cyber_au": {"items": [{"title": t, "date": format_datetime(later - timedelta(minutes=30)), "link": ""}
                                   for t in ["What Coles shoppers need to know about cyber attack on the retailer - 9News",
                                             "Coles cyber attack: stores open as investigation continues - ABC News",
                                             "Coles cyber attack disrupts online orders - SMH"]]}}
    assert incidents.incident_alerts(incidents.triage(more, later, state), state, later, False) == []


def test_blackout_risk_and_politics_headlines_are_not_an_sa_power_outage():
    # 23 Nov 2026: these two went out as a Critical "Power grid: outage in SA" on both channels.
    news = feed("Not reliable, not affordable: Report shows ageing coal plants boost blackout risk, push up prices - The Advertiser",
                "SA Health denies using blackout as smokescreen for apology and backflip - InDaily South Australia",
                key="sapn")
    assert "Power grid" not in by_target(I.triage(news, NOW, {}))


def test_two_slow_sa_reports_are_warning_not_critical():
    news = feed("Blackout hits Adelaide suburbs - Adelaide Now", "Adelaide suburbs blackouts tonight - InDaily", key="sapn")
    s = by_target(I.triage(news, NOW, {}))["Power grid"]
    assert s["reports"] == 2 and s["severity"] == "Warning"


SA_BLACKOUT = ("Thousands without power across Adelaide as blackout spreads - ABC News",
               "Statewide blackout hits South Australia, traffic lights out - Adelaide Now",
               "SA Power Networks confirms widespread outage across Adelaide - InDaily")


def test_real_sa_blackout_is_critical_when_the_grid_data_agrees():
    s = by_target(I.triage(feed(*SA_BLACKOUT, key="sapn"), NOW, {}, local={"possible_blackout": True}))["Power grid"]
    assert s["severity"] == "Critical" and s["measured"] is True and s["news_only_critical"] is False
    out = I.incident_alerts([s], {}, NOW, first_run=False)
    assert out[0]["priority"] == 5 and out[0]["channels"] == ["proactive", "reactive"]


def test_sa_blackout_in_the_news_only_is_one_warning_until_measured():
    """24 Nov 2026: headlines alone never set off the loud, repeating emergency alarm. A news-only blackout buzzes
    once on the Early warning channel; when the grid data agrees it goes up to Critical on both channels."""
    state = {}
    s = by_target(I.triage(feed(*SA_BLACKOUT, key="sapn"), NOW, state))["Power grid"]
    assert s["severity"] == "Warning" and s["news_only_critical"] is True
    out = I.incident_alerts([s], state, NOW, first_run=False)
    assert len(out) == 1 and out[0]["priority"] == 4 and out[0]["channels"] == ["proactive"]
    assert "our own checks have not confirmed it" in out[0]["message"]
    later = NOW + timedelta(minutes=15)
    s2 = by_target(I.triage(feed(*SA_BLACKOUT, key="sapn"), later, state, local={"possible_blackout": True}))["Power grid"]
    out2 = I.incident_alerts([s2], state, later, first_run=False)
    assert len(out2) == 1 and out2[0]["priority"] == 5 and out2[0]["channels"] == ["proactive", "reactive"]


def test_carrier_drop_telemetry_makes_a_phone_outage_critical():
    news = feed("Telstra outage: mobile network down across Australia - ABC News",
                "Telstra confirms nationwide mobile outage, triple zero affected - 9News",
                "Telstra customers across Australia unable to call - SMH",
                "Thousands hit as Telstra network goes down nationwide - The Guardian",
                "Telstra outage spreads to hospitals and police - news.com.au", key="outage_au")
    tele = {"Telstra": {"bgp": {"drop_pct": 45}}}
    s = by_target(I.triage(news, NOW, {}, telecom=tele))["Phone & internet networks"]
    assert s["severity"] == "Critical" and s["measured"] is True


def test_confirmed_hack_of_big_australian_company_also_goes_to_confirmed_only():
    """4 Dec 2026: the Woolworths breach (14 million members) reached only the Early warning channel. Confirmed hacks
    of big Australian companies now go to both channels at priority 4, without the emergency alarm."""
    woolies = feed("Woolworths Database of 14 Million Australian Shoppers Hacked - Bloomberg.com",
                   "Woolworths confirms data breach by cybercriminals impacting customers - ABC News",
                   "Woolworths hit by cyberattack on massive customer database - Nine.com.au", key="cyber_au")
    state = {}
    out = I.incident_alerts(I.triage(woolies, NOW, state), state, NOW, first_run=False)
    assert len(out) == 1, out
    assert out[0]["channels"] == ["proactive", "reactive"] and out[0]["priority"] == 4, out[0]
    # A small company's breach stays on the Early warning channel only
    ivf = feed("Monash IVF confirms patient data was stolen by hackers in cyberattack - ABC News",
               "Monash IVF hacked - highly sensitive data stolen - Insurance Business",
               "Australia's Monash IVF says cyberattack exposed sensitive patient information - Reuters", key="cyber_au")
    state = {}
    for a in I.incident_alerts(I.triage(ivf, NOW, state), state, NOW, first_run=False):
        assert a["channels"] == ["proactive"], a
    # An overseas card hack carried by an Australian paper is not an Australian hack
    us = feed("Hackers breach US bank vendor, thousands of customers' data leaked - Herald Sun",
              "US bank vendor hacked, customer data stolen - Reuters",
              "Bank vendor breach hits thousands of US customers - CNN", key="cyber_au")
    state = {}
    for a in I.incident_alerts(I.triage(us, NOW, state), state, NOW, first_run=False):
        assert a["channels"] == ["proactive"], a


def test_apple_news_needs_three_outlets_for_the_confirmed_only_channel():
    two = feed("Apple Pay down for thousands of users worldwide - The Verge",
               "Apple Pay outage: iPhone users unable to pay in stores worldwide - 9to5Mac",
               "Apple Pay not working for millions, Apple says it is investigating - The Verge")
    s = by_target(I.triage(two, NOW, {}))["Apple"]
    assert s["severity"] == "Warning" and s["outlets"] == 2
    a = I.incident_alerts([s], {}, NOW, first_run=False)
    assert a[0]["channels"] == ["proactive"], "two outlets: Early warning only"
    assert "physical bank card" in a[0]["message"]
    three = feed("Apple Pay down for thousands of users worldwide - The Verge",
                 "Apple Pay outage: iPhone users unable to pay in stores worldwide - 9to5Mac",
                 "Apple Pay not working for millions, Apple says it is investigating - Reuters")
    s3 = by_target(I.triage(three, NOW, {}))["Apple"]
    a3 = I.incident_alerts([s3], {}, NOW, first_run=False)
    assert a3[0]["channels"] == ["proactive", "reactive"] and a3[0]["priority"] == 4
    # Other platforms keep the old rule
    ms = feed("Microsoft 365 down for thousands worldwide - The Verge", "Microsoft Outlook outage worldwide - 9to5Mac",
              "Microsoft says it is investigating a global Teams outage - Reuters")
    am = I.incident_alerts([by_target(I.triage(ms, NOW, {}))["Microsoft"]], {}, NOW, first_run=False)
    assert am and am[0]["channels"] == ["proactive"]


def test_rate_and_share_market_news_is_not_a_bank_outage():
    news = feed("Business conditions slump as bank tips next rate move will be down - Australian Broker",
                "ASX slides lower; Woolworths shares slump after breach; Northern Star tumbles - SMH.com.au",
                key="bank_outage")
    assert I.triage(news, NOW, {}) == []


def test_new_bank_hit_after_an_earlier_bank_alert_is_still_told():
    # 9 Dec 2026: an earlier "Banking & payments" alert (about Westpac here) held back the NAB cyber attack for
    # two days, because both fell under the same target at the same severity.
    state = {}
    first = feed("Westpac outage leaves customers unable to log in - ABC News",
                 "Westpac app down across Australia - 9News", key="bank_outage")
    a1 = I.incident_alerts(I.triage(first, NOW, state), state, NOW, first_run=False)
    assert len(a1) == 1
    later = NOW + timedelta(hours=3)
    nab = {"bank_outage": {"items": [
        {"title": t, "date": format_datetime(later - timedelta(minutes=10 * i + 5)), "link": "https://x/" + str(i)}
        for i, t in enumerate(["NAB hit by cyber attack - Broker Daily",
                               "NAB internet banking knocked offline by cyberattack - The Age",
                               "NAB customers report online bank and app outage - Forbes Australia",
                               "NAB experiences nationwide outage - Nine.com.au",
                               "NAB online banking outage leaves thousands unable to access accounts - 7NEWS"])]}}
    a2 = I.incident_alerts(I.triage(nab, later, state), state, later, first_run=False)
    assert len(a2) == 1 and "NAB" in a2[0]["message"]
    # Two of five headlines say cyber attack: told as an attack, so it also reaches the Confirmed-only channel.
    assert "cyber attack" in a2[0]["title"] and set(a2[0]["channels"]) == {"proactive", "reactive"}
    assert a2[0]["priority"] == 4
    # ...and only once
    again = later + timedelta(minutes=15)
    assert I.incident_alerts(I.triage(nab, again, state), state, again, first_run=False) == []


def test_three_part_record_with_a_live_incident_does_not_resend_on_upgrade():
    state = {"cooldown": {"inc-banking-payments": f"{(NOW - timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%SZ')}|Warning|"
                                                   f"{(NOW - timedelta(minutes=15)).strftime('%Y-%m-%dT%H:%M:%SZ')}"}}
    nab = feed("NAB hit by cyber attack - Broker Daily", "NAB internet banking knocked offline by cyberattack - The Age",
               key="bank_outage")
    assert I.incident_alerts(I.triage(nab, NOW, state), state, NOW, first_run=False) == []
    assert state["cooldown"]["inc-banking-payments"].endswith("|nab")


def test_passing_mention_of_another_bank_does_not_re_alert():
    state = {}
    nab = feed("NAB online banking outage leaves thousands locked out - ABC News",
               "NAB app down across Australia - 9News", key="bank_outage")
    assert len(I.incident_alerts(I.triage(nab, NOW, state), state, NOW, first_run=False)) == 1
    later = NOW + timedelta(minutes=30)
    more = {"bank_outage": {"items": [
        {"title": t, "date": format_datetime(later - timedelta(minutes=5 * i + 5)), "link": "https://x/m" + str(i)}
        for i, t in enumerate(["NAB online banking outage leaves thousands locked out - ABC News",
                               "NAB app down across Australia - 9News",
                               "NAB outage drags on while CBA and ANZ apps working normally - SMH"])]}}
    assert I.incident_alerts(I.triage(more, later, state), state, later, first_run=False) == []
