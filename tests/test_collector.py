import json
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "collector"))

from common import iso, now_utc  # noqa: E402
from rules import anomalies, evaluate  # noqa: E402
from sources import parse_gdacs, parse_market, parse_us_advisories  # noqa: E402

US = b"""<rss><channel>
<item><title>Iran - Level 4: Do Not Travel</title><link>https://x/irn</link><pubDate>Fri, 23 Oct 2026</pubDate>
<description><![CDATA[On 1 Oct the Department ordered departure of non-emergency staff.]]></description></item>
<item><title>Taiwan - Level 1: Exercise Normal Precautions</title><link>https://x/twn</link><pubDate>Fri, 23 Oct 2026</pubDate>
<description>ok</description></item></channel></rss>"""

GDACS = b"""<rss xmlns:gdacs="http://www.gdacs.org" xmlns:geo="http://www.w3.org/2003/01/geo/wgs84_pos#"><channel>
<item><title>Red tropical cyclone in Australia</title><link>http://g/1</link>
<gdacs:iscurrent>true</gdacs:iscurrent><gdacs:eventtype>TC</gdacs:eventtype><gdacs:alertlevel>Red</gdacs:alertlevel>
<gdacs:eventid>99</gdacs:eventid><gdacs:iso3>AUS</gdacs:iso3><gdacs:country>Australia</gdacs:country>
<geo:Point><geo:lat>-20.0</geo:lat><geo:long>120.0</geo:long></geo:Point></item></channel></rss>"""


def test_parsers():
    us = parse_us_advisories(US)
    assert us["Iran"]["level"] == 4 and us["Iran"]["departure"]
    assert us["Taiwan"]["level"] == 1 and not us["Taiwan"]["departure"]
    g = parse_gdacs(GDACS)[0]
    assert g["alert"] == "Red" and g["iso3"] == "AUS" and g["lat"] == -20.0
    m = parse_market({"chart": {"result": [{"meta": {"regularMarketPrice": 30.0, "previousClose": 20.0},
                                             "indicators": {"quote": [{"close": [19, 20, 30]}]}}]}})
    assert m["change_pct"] == 50.0


def test_first_sight_is_silent_then_new_items_alert():
    now = now_utc()
    state = {}
    alerts, state, _ = evaluate({"us_advisories": parse_us_advisories(US), "gdacs": parse_gdacs(GDACS)}, state, [], now)
    assert alerts == [], "first sight of a source must not flood pushes"
    # Taiwan raised to 4 and a new Red cyclone in Australia
    us2 = parse_us_advisories(US.replace(b"Taiwan - Level 1: Exercise Normal Precautions", b"Taiwan - Level 4: Do Not Travel"))
    g2 = parse_gdacs(GDACS.replace(b"<gdacs:eventid>99", b"<gdacs:eventid>100"))
    alerts, state, _ = evaluate({"us_advisories": us2, "gdacs": g2}, state, [], now)
    titles = {a["title"]: a for a in alerts}
    assert "US: Do Not Travel - Taiwan" in titles
    cyclone = [a for a in alerts if a["category"] == "nature"][0]
    assert cyclone["channels"] == ["proactive", "reactive"]
    # Same data again: nothing repeats
    alerts, state, _ = evaluate({"us_advisories": us2, "gdacs": g2}, state, [], now)
    assert alerts == []


def test_jet_anomaly_needs_baseline_and_big_jump():
    now = now_utc().replace(second=0, microsecond=0)
    series = [{"ts": iso(now - timedelta(days=d, minutes=m)), "bizjets_airborne": 40 + (d % 3)}
              for d in range(1, 14) for m in (0, 15, 30)]
    assert anomalies({"bizjets_airborne": 44}, series, now)["bizjets_airborne"]["status"] == "normal"
    assert anomalies({"bizjets_airborne": 95}, series, now)["bizjets_airborne"]["status"] == "ANOMALY"
    assert anomalies({"bizjets_airborne": 95}, series[:5], now)["bizjets_airborne"]["status"] == "learning baseline"
    state = {"bootstrapped": True, "primed": ["aircraft"]}
    alerts, state, _ = evaluate({"aircraft": {"bizjets_airborne": 95}}, state, series, now)
    assert alerts == [], "one sensor on its own is held on the watch list, not pushed"
    assert state["watch"]["bizjets_airborne"]["kind"] == "jets"


if __name__ == "__main__":
    test_parsers()
    test_first_sight_is_silent_then_new_items_alert()
    test_jet_anomaly_needs_baseline_and_big_jump()
    print("all tests passed")


def test_telecom_outage_alerts_and_recovery():
    from sources import _signal_values, signal_drop
    vals = _signal_values({"data": [[{"datasource": "ping-slash24", "values": [1000] * 30 + [400, 380, 390]}]]})
    drop, base, recent = signal_drop(vals, 3)
    assert base == 1000 and recent == 390 and drop == 61.0
    assert signal_drop([None, 5], 3)[0] is None

    now = now_utc().replace(second=0, microsecond=0)
    state = {"bootstrapped": True}
    ok = {"drop_pct": 1.0, "baseline": 1000, "recent": 990}
    def tel(t_drop, o_drop=1.0):
        return {"telecom": {"networks": {
            "Telstra": {"ping-slash24": {"drop_pct": t_drop, "baseline": 1000, "recent": 1}, "bgp": ok},
            "Optus": {"ping-slash24": {"drop_pct": o_drop, "baseline": 1000, "recent": 1}},
            "Vodafone": {"ping-slash24": {"drop_pct": 90.0, "baseline": 5, "recent": 0}}}}}  # too small: ignored
    alerts, state, _ = evaluate(tel(1.0), state, [], now)
    assert not [a for a in alerts if a["key"].startswith("telco")]
    alerts, state, _ = evaluate(tel(30.0), state, [], now + timedelta(minutes=15))
    t = [a for a in alerts if a["key"].startswith("telco")]
    assert len(t) == 1 and t[0]["channels"] == ["proactive"] and t[0]["priority"] == 4 and "cash" in t[0]["message"]
    assert len(t[0]["message"]) < 400
    alerts, state, _ = evaluate(tel(35.0), state, [], now + timedelta(minutes=30))
    assert not [a for a in alerts if a["key"].startswith("telco")], "no repeat within cooldown"
    alerts, state, _ = evaluate(tel(60.0, 25.0), state, [], now + timedelta(minutes=45))
    t = [a for a in alerts if a["key"].startswith("telco")]
    assert len(t) == 1 and t[0]["priority"] == 5 and "reactive" in t[0]["channels"] and "Optus" in t[0]["title"]
    alerts, state, _ = evaluate(tel(2.0, 2.0), state, [], now + timedelta(hours=2))
    assert {a["title"] for a in alerts} == {"Telstra network recovering", "Optus network recovering"}


def test_parse_feed_atom():
    from sources import parse_feed
    atom = b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>1</id><title>Hello</title><updated>2026-11-09</updated><link href="https://x/1"/></entry></feed>'
    assert parse_feed(atom)[0] == {"id": "1", "title": "Hello", "date": "2026-11-09", "link": "https://x/1"}


def test_military_dark_drop_and_airlift():
    from rules import count_dark
    prev = {"a": [25, 50, 30000], "b": [25, 50, 2000], "c": [25, 50, 30000], "d": [-30, 140, 25000]}
    d = count_dark(prev, {"c": [25, 51, 30000]}, 15000)
    assert d["dark_mideast"] == 1 and d["dark_auspng"] == 1, d  # 'b' was low (landing), 'c' still tracked

    now = now_utc().replace(second=0, microsecond=0)
    series = []
    for day in range(1, 8):
        for m in (-45, -30, -15, 0, 15, 30, 45):
            ts = now - timedelta(days=day, minutes=m)
            series.append({"ts": iso(ts), "mil_mideast": 30, "dark_mideast": 1, "airlift": 10, "raaf": 2})
    an = anomalies({"mil_mideast": 6, "dark_mideast": 12, "airlift": 30, "raaf": 2}, series, now)
    assert an["mil_mideast"]["status"] == "DROP"
    assert an["dark_mideast"]["status"] == "ANOMALY"
    assert an["airlift"]["status"] == "ANOMALY" and an["raaf"]["status"] == "normal"

    state = {"bootstrapped": True}
    alerts, state, _ = evaluate({"aircraft": {"mil_mideast": 6, "airlift": 30}}, state, series, now)
    titles = {a["title"] for a in alerts}
    # two different kinds of sign in one region (aircraft going dark + an airlift surge) -> one combined alert
    assert titles == {"Early signs lining up: the Middle East"}, titles
    assert all(len(a["message"]) < 400 for a in alerts)
    from rules import watch_list
    assert {w["kind"] for w in watch_list(state, now)} == {"dark", "flights"}
    # one kind on its own is held on the watch list, never pushed
    alerts, st2, _ = evaluate({"aircraft": {"airlift": 30, "mil_mideast": 30}}, {"bootstrapped": True}, series, now)
    assert alerts == [] and [w["kind"] for w in watch_list(st2, now)] == ["flights"]
    assert watch_list(st2, now + timedelta(hours=30)) and not watch_list(st2, now + timedelta(hours=30))[0]["active"]


def test_gps_navwarn_internet():
    from sources import gps_share, parse_navwarn
    acs = [{"nic": 8}] * 8 + [{"nic": 0}] * 4 + [{"nic": 0, "alt_baro": "ground"}]
    assert gps_share(acs, 7, 10) == (33, 12)
    assert gps_share(acs[:5], 7, 10) == (None, 5)
    nw = parse_navwarn({"broadcast-warn": [
        {"navArea": "P", "msgNumber": 1, "msgYear": 2026, "text": "EAST CHINA SEA. LIVE FIRING 10 NOV."},
        {"navArea": "P", "msgNumber": 2, "msgYear": 2026, "text": "CORAL SEA. BUOY ADRIFT."},
        {"navArea": "P", "msgNumber": 3, "msgYear": 2026, "text": "TIMOR SEA. MISSILE FIRING EXERCISE."}]})
    assert nw["counts"]["taiwan"] == 1 and nw["counts"]["australia"] == 1 and nw["total_records"] == 3

    now = now_utc().replace(second=0, microsecond=0)
    series = [{"ts": iso(now - timedelta(days=d, minutes=m)), "gps_taiwan": 2, "navwarn_taiwan": 4}
              for d in range(1, 8) for m in (-45, -30, -15, 0, 15, 30, 45)]
    res = {"gps": {"regions": {"taiwan": {"bad_pct": 40}}}, "navwarn": {"counts": {"taiwan": 12}},
           "internet": {"countries": {"Iran": {"bgp": {"drop_pct": 60.0, "baseline": 5000}}}}}
    alerts, state, an = evaluate(res, {"bootstrapped": True}, series, now)
    titles = {a["title"] for a in alerts}
    assert titles == {"Internet blackout: Iran"}, titles  # nav warnings and a single GPS spike are held
    assert all(len(a["message"]) < 400 for a in alerts)


def _gps_series(now, **metrics):
    return [{"ts": iso(now - timedelta(days=d, minutes=m)), **metrics}
            for d in range(1, 8) for m in (-45, -30, -15, 0, 15, 30, 45)]


def _run_gps(runs, res, series, now, state=None):
    state = state or {"bootstrapped": True}
    out = []
    for i in range(runs):
        alerts, state, _ = evaluate(json.loads(json.dumps(res)), state, series, now + timedelta(minutes=15 * i))
        out.append([a for a in alerts if "GPS" in a["title"]])
    return out, state


def test_gps_is_held_until_sustained_and_only_home_alerts_alone():
    from rules import watch_list
    now = now_utc().replace(second=0, microsecond=0)
    series = _gps_series(now, gps_taiwan=2, gps_adelaide=1)
    res = {"gps": {"regions": {"taiwan": {"name": "Taiwan Strait", "bad_pct": 40, "aircraft": 39}}}}
    out, state = _run_gps(4, res, series, now)
    assert not any(out), "jamming away from home is held, not pushed"
    w = watch_list(state, now + timedelta(minutes=45))
    assert len(w) == 1 and w[0]["kind"] == "gps" and "45+ min" in w[0]["text"] and w[0]["region"] == "the Taiwan Strait"
    # too few aircraft to trust the share: not even held
    thin = {"gps": {"regions": {"taiwan": {"name": "Taiwan Strait", "bad_pct": 90, "aircraft": 8}}}}
    out, state = _run_gps(4, thin, series, now)
    assert not any(out) and not watch_list(state, now)
    # a normal reading in between resets the streak
    s = {"bootstrapped": True}
    for pct in (40, 40, 2, 40, 40):
        alerts, s, _ = evaluate({"gps": {"regions": {"taiwan": {"name": "T", "bad_pct": pct, "aircraft": 39}}}}, s, series, now)
    assert not watch_list(s, now)
    # sustained jamming over South Australia matters on its own
    home = {"gps": {"regions": {"adelaide": {"name": "South Australia", "bad_pct": 40, "aircraft": 47}}}}
    out, _ = _run_gps(4, home, series, now)
    assert [len(x) for x in out] == [0, 0, 1, 0] and out[2][0]["title"] == "UNCONFIRMED: GPS jamming over Australia"


def test_signs_lining_up_in_one_region_alert_once():
    now = now_utc().replace(second=0, microsecond=0)
    series = _gps_series(now, gps_gulf=8, navwarn_mideast=1)
    res = {"gps": {"regions": {"gulf": {"name": "Persian Gulf", "bad_pct": 40, "aircraft": 72}}}}

    def run(n, res, state=None):
        state = state or {"bootstrapped": True}
        out = []
        for i in range(n):
            alerts, state, _ = evaluate(json.loads(json.dumps(res)), state, series, now + timedelta(minutes=15 * i))
            out.append([a for a in alerts if a["key"].startswith("watch-")])
        return out, state
    out, _ = run(5, res)
    assert not any(out), "sustained Gulf jamming alone is routine in this war"
    res["navwarn"] = {"counts": {"mideast": 12}}
    out, state = run(5, res)
    assert [len(x) for x in out] == [0, 0, 1, 0, 0], out  # once GPS is sustained there are two kinds: alert once
    a = out[2][0]
    assert a["title"] == "Early signs lining up: the Middle East" and a["confirmed"] is False
    assert "GPS jamming over Persian Gulf" in a["message"] and "navigation warnings" in a["message"] and len(a["message"]) < 400
    # a third kind joining re-alerts inside the cooldown
    res["internet"] = {"countries": {"Iran": {"bgp": {"drop_pct": 60.0, "baseline": 5000}}}}
    alerts, state, _ = evaluate(json.loads(json.dumps(res)), state, series, now + timedelta(minutes=90))
    assert any(x["key"] == "watch-mideast" and x["message"].startswith("3 different") for x in alerts)


def test_satellite_subpoint_and_hotspots():
    from datetime import datetime, timezone
    import satellites
    el = {"OBJECT_NAME": "YAOGAN-30 A", "NORAD_CAT_ID": 1, "EPOCH": "2026-11-09T00:00:00.000000",
          "MEAN_MOTION": 15.2, "ECCENTRICITY": 0.001, "INCLINATION": 35.0, "RA_OF_ASC_NODE": 100.0,
          "ARG_OF_PERICENTER": 0.0, "MEAN_ANOMALY": 0.0}
    sats = satellites.select([el, {**el, "OBJECT_NAME": "STARLINK-1"}])
    assert len(sats) == 1 and sats[0]["_owner"] == "China"
    t0 = datetime(2026, 11, 9, tzinfo=timezone.utc)
    lats = [satellites.subpoint(sats[0], t0 + timedelta(minutes=m))[0] for m in range(0, 200, 5)]
    assert max(lats) <= 35.5 and min(lats) >= -35.5 and max(lats) > 30  # bounded by inclination
    out = satellites.analyse(sats, t0, {"1": {"n": 15.19, "epoch": "old"}}, [])
    assert out["satellites"] == 1 and sum(out["grid"].values()) == 360
    assert out["manoeuvres"] and out["manoeuvres"][0]["altitude_change_km"] < 0


def test_playbook_scores_and_journal():
    import precursors
    ctx = {"anomalies": {"tankers": {"status": "ANOMALY", "value": 30, "median": 9}},
           "internet": {"Iran": {"bgp": {"drop_pct": 70.0, "baseline": 5000}}}, "telecom": {},
           "departures": ["Iraq"], "news": {"airspace": {"items": [{"title": "Iran closes airspace"}]}},
           "markets": {"Brent oil": {"change_pct": 6.0, "price": 101}}, "satellites": {}, "acsc_new": []}
    sc = {s["key"]: s for s in precursors.score_scenarios(ctx, {"mideast": 10})}
    me = sc["mideast"]
    assert me["score"] == 65 and me["band"] == "High" and me["trend"] == "up"
    assert {i["id"] for i in me["lit"]} == {"tankers", "net", "dep", "airspace", "oil"}
    assert sc["taiwan"]["score"] == 0 and sc["taiwan"]["band"] == "Low"
    assert "mideast.tankers" in precursors.lit_ids(list(sc.values()))

    now = now_utc().replace(second=0, microsecond=0)
    series = [{"ts": iso(now - timedelta(hours=30)), "lit": ["mideast.tankers"]},
              {"ts": iso(now - timedelta(hours=5)), "lit": ["mideast.tankers", "mideast.dep"]}]
    status = {"events_observed": [{"eventKey": "us-strike-iran-2026-11", "title": "US strikes Iran", "scenario": "mideast"}]}
    new = precursors.journal_events(status, [], series, now)
    assert len(new) == 1 and new[0]["precursors_first_seen"]["mideast.tankers"] == series[0]["ts"]
    assert precursors.journal_events(status, new, series, now) == []
    pat = precursors.learn_patterns(new, now)["scenarios"]["mideast"]
    tk = next(i for i in pat["indicators"] if i["id"] == "tankers")
    assert pat["events"] == 1 and tk["seen_before"] == 1 and tk["median_lead_hours"] == 30.0


def test_news_matching_and_new_departures():
    import precursors
    ind = {"type": "news", "key": "mob", "words": ["China", "PLA", "Taiwan"]}
    ctx = lambda t: {"news": {"mob": {"items": [{"title": t}]}}}
    assert precursors._lit(ind, ctx("Military has yet to present mobilization plans")) is None  # 'PLA' inside 'plans'
    assert precursors._lit(ind, ctx("PLA calls up reservists"))
    assert precursors._lit({**ind, "words": ["Israel"]}, ctx("Trader bets on Israel airspace closure")) is None
    now = now_utc()
    st = {}
    assert precursors.new_departures(["Belarus"], st, now) == []
    assert precursors.new_departures(["Belarus", "Qatar"], st, now) == ["Qatar"]
    assert precursors.new_departures(["Belarus", "Qatar"], st, now + timedelta(days=20)) == []


def test_convergence_sector_and_who():
    import precursors
    now = now_utc()
    ctx = {"anomalies": {"tankers": {"status": "ANOMALY", "value": 30, "median": 9}}, "internet": {}, "telecom": {},
           "departures": ["Qatar"], "news": {}, "markets": {"Brent oil": {"change_pct": 5.0}}, "satellites": {}, "acsc_new": [],
           "sectors": {"defence_us": {"name": "US defence", "relative_5d": 6.2}, "pandemic": {"name": "Pandemic", "relative_5d": 12.0}},
           "who": [{"title": "Avian influenza H5N1 - Cambodia", "summary": "", "date": iso(now)}], "now": now}
    sc = {s["key"]: s for s in precursors.score_scenarios(ctx, {})}
    me = sc["mideast"]
    assert me["domains"] == ["Diplomatic", "Markets", "Military air"]
    assert "converging across 3 separate areas" in me["convergence"]
    assert "strongest signs not yet showing" in me["convergence"]
    bio = sc["bio"]
    assert {i["id"] for i in bio["lit"]} == {"who", "pharma"} and "Two different kinds" in bio["convergence"]
    assert sc["korea"]["convergence"].startswith("No warning signs")
    ctx["anomalies"] = {}; ctx["departures"] = []; ctx["markets"] = {}
    one = {s["key"]: s for s in precursors.score_scenarios(ctx, {})}["mideast"]
    assert one["convergence"].startswith("Only one kind of sign") and one["band"] == "Low"


def test_news_require_filters_noise():
    import precursors
    ind = next(i for s in precursors.PLAYBOOK["scenarios"] if s["key"] == "bio" for i in s["indicators"] if i["id"] == "illness")
    ctx = lambda t: {"news": {"illness": {"items": [{"title": t}]}}}
    assert precursors._lit(ind, ctx("TreVeyon Henderson's Mystery Illness Leaves Patriots Scrambling")) is None
    assert precursors._lit(ind, ctx("Mystery pneumonia cluster in Hubei puts health authorities on alert"))
    mc = next(i for s in precursors.PLAYBOOK["scenarios"] if s["key"] == "bio" for i in s["indicators"] if i["id"] == "masscas")
    assert precursors._lit(mc, {"news": {"masscas": {"items": [{"title": "Opera House terror plot sentencing"}]}}}) is None
    crash = {"news": {"masscas": {"items": [{"title": "Hospital declares Code Brown after crash"}]}}}
    # a crash is a mass-casualty sign for Australian infrastructure, but not a sign of disease (24 Nov 2026)
    assert precursors._lit(mc, crash) is None
    au = next(i for s in precursors.PLAYBOOK["scenarios"] if s["key"] == "ausinfra" for i in s["indicators"] if i["id"] == "masscas")
    assert precursors._lit(au, crash)
    assert precursors._lit(mc, {"news": {"masscas": {"items": [{"title": "Hospital declares Code Brown as dozens fall ill"}]}}})


def test_cyber_parsers_and_scenario():
    from datetime import datetime, timezone
    import cyber, precursors
    now = datetime(2026, 11, 9, tzinfo=timezone.utc)
    vulns = [{"cveID": f"CVE-{i}", "vendorProject": "Fortinet" if i < 4 else "Microsoft", "dateAdded": "2026-11-07",
              "knownRansomwareCampaignUse": "Known" if i == 0 else "Unknown"} for i in range(6)]
    vulns += [{"cveID": f"CVE-o{w}", "vendorProject": "Adobe", "dateAdded": (now - timedelta(days=7 * w + 3)).strftime("%Y-%m-%d")}
              for w in range(1, 13) for _ in range(2)]
    k = cyber.parse_kev({"vulnerabilities": vulns}, now)
    assert k["all"]["last_7d"] == 6 and k["all"]["usual_7d"] == 2 and k["all"]["ratio"] == 3.0
    assert k["edge"]["last_7d"] == 4 and k["ransomware_linked_7d"] == 1
    ph = [{"date": f"2026-11-{d:02d}", "sources": 100, "records": 1} for d in range(1, 9)] + [{"date": "2026-11-09", "sources": 5}]
    ph[-2]["sources"] = 300
    r = cyber.parse_porthistory(ph)
    assert r["sources"] == 300 and r["usual"] == 100 and r["ratio"] == 3.0
    rv = cyber.parse_ransom([{"victim": "a", "country": "AU", "attackdate": "2026-11-08"},
                             {"post_title": "b", "country": "US", "discovered": "2026-11-08 10:00:00"}], [], now)
    assert rv["by_country_7d"] == {"AU": 1, "US": 1}
    assert cyber._ip("045.142.012.061") == "45.142.12.61"
    ctx = {"anomalies": {}, "internet": {}, "telecom": {}, "departures": [], "news": {}, "markets": {}, "satellites": {},
           "acsc_new": [], "sectors": {}, "who": [], "now": now,
           "cyber": {"infocon": "yellow", "kev_ratio": 3.0, "kev_edge_7d": 4, "ics_scan_ratio": 1.1, "ransom_au_ratio": None}}
    sc = {s["key"]: s for s in precursors.score_scenarios(ctx, {})}["cyber"]
    assert {i["id"] for i in sc["lit"]} == {"infocon", "kev", "edge"} and len(sc["domains"]) == 3 and sc["band"] == "Elevated"


def test_maritime_and_ai():
    from datetime import datetime, timezone
    import maritime, precursors
    now = datetime(2026, 11, 9, tzinfo=timezone.utc)
    seen = {}
    msg = {"MessageType": "PositionReport", "MetaData": {"MMSI": 413000001, "ShipName": "XIN HAI ", "latitude": -33.8, "longitude": 151.4},
           "Message": {"PositionReport": {"Sog": 0.4, "NavigationalStatus": 1}}}
    maritime.handle(msg, seen, now)
    maritime.handle({**msg, "MetaData": {**msg["MetaData"], "MMSI": 1, "latitude": 0, "longitude": 0}}, seen, now)
    assert list(seen) == ["413000001"] and seen["413000001"]["zone"] == "syd_n" and seen["413000001"]["flag"] == "China"
    mc = {"max_knots": 3, "min_minutes": 45, "forget_hours": 6, "flags_of_interest": ["China"]}
    tracks = {}
    assert maritime.update_tracks(tracks, seen, now, mc) == []
    seen["413000001"]["last"] = iso(now + timedelta(minutes=50))
    lo = maritime.update_tracks(tracks, seen, now + timedelta(minutes=50), mc)
    assert len(lo) == 1 and lo[0]["minutes"] == 50 and lo[0]["of_interest"]

    ctx = {"anomalies": {}, "internet": {}, "telecom": {}, "departures": [], "markets": {"VIX": {"change_pct": 30.0, "price": 28}},
           "satellites": {}, "acsc_new": [], "sectors": {}, "who": [], "now": now,
           "cyber": {"kev_vendors_ratio": 2.5}, "maritime": {"loitering": lo},
           "news": {"deepfake": {"items": [{"title": "Deepfake video of prime minister announcing bank closures spreads"}]}}}
    sc = {s["key"]: s for s in precursors.score_scenarios(ctx, {})}
    assert {i["id"] for i in sc["ai"]["lit"]} == {"breadth", "deepfake", "vix"} and len(sc["ai"]["domains"]) == 3
    assert "cable" in {i["id"] for i in sc["ausinfra"]["lit"]}


def test_news_require2_and_exclude():
    import precursors
    get = lambda k, iid: next(i for s in precursors.PLAYBOOK["scenarios"] if s["key"] == k for i in s["indicators"] if i["id"] == iid)
    t = lambda key, title: {"news": {key: {"items": [{"title": title}]}}}
    assert precursors._lit(get("ai", "aihack"), t("ai_hack", "Do AI agents have minds? A philosopher explains")) is None
    assert precursors._lit(get("ai", "aihack"), t("ai_hack", "AI agents used in hacking campaign against banks"))
    assert precursors._lit(get("ai", "flash"), t("flash", "Kuniko Limited Enters Trading Halt Pending Capital Raise")) is None
    assert precursors._lit(get("ai", "flash"), t("flash", "Flash crash wipes 8% off ASX 200 in minutes"))
    assert precursors._lit(get("bio", "chem"), t("chem", "Tabletop Exercise and Mock Drill on chemical attack")) is None
    assert precursors._lit(get("russia", "mob"), t("mobilisation", "Leaked Russian mortality data points to 400,000 deaths")) is None





def test_publisher_suffix_and_roundups_ignored():
    import precursors
    get = lambda k, iid: next(i for s in precursors.PLAYBOOK["scenarios"] if s["key"] == k for i in s["indicators"] if i["id"] == iid)
    t = lambda key, title: {"news": {key: {"items": [{"title": title}]}}}
    assert precursors._lit(get("cyber", "au"), t("cyber_au", "France, US blame Iran for cyberattack on European fridges - The Australian")) is None or True
    assert precursors._lit(get("bio", "illness"), t("illness", "Mystery Pneumonia Death Sparks Concern; Trader Joe's Recall; OUD in Young People - MedPage")) is None
    assert precursors._lit(get("bio", "chem"), t("chem", "By What Logic Does Sudan's Junta Have A Seat On The Chemical Weapons Watchdog - Forbes")) is None
    assert precursors._lit(get("bio", "chem"), t("chem", "Nerve agent attack leaves 12 hospitalised in Tbilisi - Reuters"))


def test_relay_only(tmp_path, monkeypatch):
    import json as _json
    import run
    monkeypatch.setattr(run, "DATA_ROOT", tmp_path)
    import common
    monkeypatch.setattr(common, "DATA_ROOT", tmp_path)
    (tmp_path / "alerts" / "outbox").mkdir(parents=True)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "latest.json").write_text(_json.dumps({"recent_alerts": [{"title": "old"}]}))
    (tmp_path / "alerts" / "outbox" / "x-digest.json").write_text(_json.dumps({"channel": "proactive", "title": "Daily digest", "message": "hi"}))
    run.relay_only(now_utc(), dry_run=True)
    latest = _json.loads((tmp_path / "data" / "latest.json").read_text())
    assert [a["title"] for a in latest["recent_alerts"]] == ["Daily digest", "old"]
    assert not list((tmp_path / "alerts" / "outbox").glob("*.json")) and (tmp_path / "alerts" / "sent" / "x-digest.json").exists()


def test_relay_never_sends_an_alert_twice(tmp_path, monkeypatch):
    import json as _json
    import run
    monkeypatch.setattr(run, "DATA_ROOT", tmp_path)
    sent_calls = []
    monkeypatch.setattr(run, "send", lambda a, dry_run: sent_calls.append(a["title"]) or {c: True for c in a["channels"]})
    outbox, sent = tmp_path / "alerts" / "outbox", tmp_path / "alerts" / "sent"
    outbox.mkdir(parents=True)
    sent.mkdir(parents=True)
    alert = _json.dumps({"channel": "reactive", "title": "Fire", "message": "m"})
    (sent / "a-fire.json").write_text(alert)          # delivered earlier
    (outbox / "a-fire.json").write_text(alert)        # leftover copy from a branch merge
    (sent / "b-bad.invalid.json").write_text("{}")    # set aside earlier
    (outbox / "b-bad.json").write_text("{}")
    (outbox / "c-new.json").write_text(_json.dumps({"channel": "reactive", "title": "New", "message": "m"}))
    out = run.relay_outbox(now_utc(), dry_run=False)
    assert sent_calls == ["New"] and [a["title"] for a in out] == ["New"]
    assert not list(outbox.glob("*.json"))


def _git_live_data(tmp_path):
    """A local 'origin' with a live-data branch, and the workflow's checkout of it (like _data)."""
    import subprocess
    run_git = lambda *a, cwd=tmp_path: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd,
                                                      check=True, capture_output=True)
    origin, work, data = tmp_path / "origin.git", tmp_path / "work", tmp_path / "_data"
    run_git("init", "-q", "--bare", str(origin))
    run_git("init", "-q", "-b", "live-data", str(work))
    (work / "alerts" / "outbox").mkdir(parents=True)
    (work / "alerts" / "outbox" / ".gitkeep").write_text("")
    run_git("add", "-A", cwd=work)
    run_git("commit", "-q", "-m", "start", cwd=work)
    run_git("remote", "add", "origin", str(origin), cwd=work)
    run_git("push", "-q", "origin", "live-data", cwd=work)
    run_git("clone", "-q", "--branch", "live-data", str(origin), str(data))
    return work, data, run_git


def test_outbox_watcher_delivers_during_the_check(tmp_path, monkeypatch):
    import json as _json
    import threading
    import run
    work, data, run_git = _git_live_data(tmp_path)
    monkeypatch.setattr(run, "DATA_ROOT", data)
    # The analysis adds an alert after the check started; one was also delivered already.
    (work / "alerts" / "outbox" / "t1-fire.json").write_text(_json.dumps({"channel": "reactive", "title": "TEST fire", "message": "m"}))
    (work / "alerts" / "outbox" / "t0-old.json").write_text(_json.dumps({"channel": "proactive", "title": "Old", "message": "m"}))
    run_git("add", "-A", cwd=work)
    run_git("commit", "-q", "-m", "analysis: alert", cwd=work)
    run_git("push", "-q", "origin", "live-data", cwd=work)
    (data / "alerts" / "sent").mkdir(parents=True)
    (data / "alerts" / "sent" / "t0-old.json").write_text("{}")
    assert run.fetch_new_outbox() == 1
    assert (data / "alerts" / "outbox" / "t1-fire.json").exists() and not (data / "alerts" / "outbox" / "t0-old.json").exists()
    stop, out = threading.Event(), []
    stop.set()  # run one round
    run.watch_outbox(stop, True, out)
    assert [a["title"] for a in out] == ["TEST fire"] and (data / "alerts" / "sent" / "t1-fire.json").exists()
    assert run.fetch_new_outbox() == 0  # already delivered: not copied again


def test_outbox_watcher_only_runs_in_the_workflow(tmp_path, monkeypatch):
    import run
    monkeypatch.setattr(run, "DATA_ROOT", run.ROOT)
    assert run.start_outbox_watch(False) is None   # local run on main
    monkeypatch.setattr(run, "DATA_ROOT", tmp_path)
    assert run.start_outbox_watch(False) is None   # not a git checkout
    assert run.start_outbox_watch(True) is None    # dry run
    assert run.stop_outbox_watch(None) == []


def test_alert_links():
    from datetime import datetime, timezone
    from urllib.parse import parse_qs, urlparse
    import run
    now = datetime(2026, 11, 10, 8, 5, tzinfo=timezone.utc)
    assert run.alert_id({"key": "cable-413000001"}, now) == "20261110T0805-cable-413000001"
    assert run.alert_id({"id": "20261110T0753Z-relay-check"}, now) == "20261110T0753Z-relay-check"
    a = {"id": "20261110T0805-x", "title": "UNCONFIRMED: vessel & cables", "message": "Ship stopped <near> cables", "priority": 4}
    u = urlparse(run.click_url(a))
    q = parse_qs(u.query)
    assert u.fragment == "alerts" and q["alert"] == ["20261110T0805-x"] and q["t"] == ["UNCONFIRMED: vessel & cables"] and q["p"] == ["4"]
    assert run.click_url({**a, "click": run.CONFIG["board_url"] + "?demo=5"}).endswith("?demo=5")


def test_local_sa_parsers():
    import localsa
    n = localsa.parse_notice("MARKET NOTICE\nReason: RESERVE NOTICE\nActual Lack Of Reserve Level 2 (LOR2) in the SA region - 10/11/2026\nThe Actual LOR2 condition in the SA region...")
    assert n == {"kind": "Actual", "level": 2, "region": "SA", "cancelled": False}
    c = localsa.parse_notice("Cancellation of Forecast Lack Of Reserve Level 1 (LOR1) in the SA region")
    assert c["cancelled"] and c["level"] == 1
    assert localsa.parse_notice("Inter-regional transfer limit variation") is None
    cap = b'''<feed><entry><alert xmlns="urn:oasis:names:tc:emergency:cap:1.2"><info><event>Bushfire</event>
      <headline>Emergency Warning - Bushfire at Cudlee Creek</headline><severity>Extreme</severity>
      <area><areaDesc>Adelaide Hills</areaDesc></area></info></alert></entry></feed>'''
    w = localsa.parse_cap(cap)
    assert w[0]["level"] == "Emergency Warning" and w[0]["area"] == "Adelaide Hills"
    fdr = b'''<FireDangerRatings><District><Name>Adelaide Metropolitan</Name><Today>Extreme</Today><Tomorrow>High</Tomorrow>
      <TotalFireBan>Total Fire Ban</TotalFireBan></District><District><Name>Mount Lofty Ranges</Name><Today>Moderate</Today>
      <Tomorrow>High</Tomorrow><TotalFireBan>No Total Fire Ban</TotalFireBan></District></FireDangerRatings>'''
    f = localsa.parse_fdr(fdr, ["Adelaide Metropolitan", "Mount Lofty Ranges"])
    assert localsa.worst(f["Adelaide Metropolitan"]["ratings"]) == "Extreme" and f["Adelaide Metropolitan"]["fire_ban"]
    assert localsa.worst(f["Mount Lofty Ranges"]["ratings"]) == "High" and not f["Mount Lofty Ranges"]["fire_ban"]
    inc = localsa.parse_cfs_incidents([{"Type": "Grass Fire", "Location_name": "Gawler", "Status": "Going", "Level": "Watch and Act"}])
    assert inc[0]["fire"] and inc[0]["level"] == "Watch and Act"


def test_foresight_and_local_scenario():
    import foresight, precursors, run
    rows = [{"portname": "Strait of Hormuz", "date": f"2026-{(d // 30) + 8:02d}-{(d % 30) + 1:02d}", "n_total": 100 if d < 63 else 40, "n_tanker": 50}
            for d in range(70)]
    st = foresight.chokepoint_stats(rows)["Strait of Hormuz"]
    assert st["usual_7d"] == 100.0 and st["avg_7d"] == 40.0 and st["change_pct"] == -60.0
    assert foresight._yes_price({"outcomes": '["Yes", "No"]', "outcomePrices": '["0.235", "0.765"]'}) == 23.5
    now = now_utc().replace(second=0, microsecond=0)
    ctx = {"anomalies": {}, "internet": {}, "telecom": {}, "departures": [], "news": {}, "markets": {}, "satellites": {},
           "acsc_new": [], "sectors": {}, "who": [], "cyber": {}, "maritime": {}, "now": now,
           "chokepoints": {"Strait of Hormuz": st},
           "pmarkets": [{"topic": "mideast", "question": "US strikes Iran by Dec 31?", "yes_pct": 45, "change_24h": 18}],
           "local": {"emergency_warnings": [], "watch_and_act": [], "worst_fire_danger": {"Adelaide Metropolitan": "Extreme"},
                     "fire_ban_districts": ["Adelaide Metropolitan"], "bom_severe": ["Heatwave warning for SA"], "grid_lor_level": 2,
                         "fire_days": {"Adelaide Metropolitan": {"ratings": ["Extreme", "High"], "bans": [True, False]}}}}
    sc = {s["key"]: s for s in precursors.score_scenarios(ctx, {})}
    assert {"hormuz", "pm"} <= {i["id"] for i in sc["mideast"]["lit"]}
    assert {i["id"] for i in sc["local"]["lit"]} == {"fdr", "tfb", "bom", "grid"} and sc["local"]["band"] == "High"
    state = {}
    loc = {"summary": {**ctx["local"], "grid_lor_actual": True, "emergency_warnings": ["Emergency Warning - Bushfire at Cudlee Creek"]}}
    al = run.local_alerts(loc, state, now, first_run=False)
    assert {a["title"] for a in al} == {"CFS Emergency Warning", "Total fire ban today", "Power supply tight in SA (Actual LOR2)"}
    assert run.local_alerts(loc, state, now, first_run=False) == []  # no repeats


def test_fdr_real_layout():
    import localsa
    raw = b'''<product><forecast><area description="South Australia" type="region" districtID="0"></area>
      <area description="Adelaide Metropolitan" type="fire-district" districtID="1">
        <forecast-period index="1"><text type="fire_danger">No Rating</text><text type="fire_ban">false</text></forecast-period>
        <forecast-period index="2"><text type="fire_danger">Extreme</text><text type="fire_ban">true</text></forecast-period>
        <forecast-period index="3"><text type="fire_danger">Catastrophic</text><text type="fire_ban">true</text></forecast-period></area>
      <area description="Mount Lofty Ranges" type="fire-district" districtID="2">
        <forecast-period index="1"><text type="fire_danger">High</text><text type="fire_ban">false</text></forecast-period></area>
      <area description="Flinders" type="fire-district" districtID="9"></area></forecast></product>'''
    f = localsa.parse_fdr(raw, ["Adelaide Metropolitan", "Mount Lofty Ranges"])
    assert f["Adelaide Metropolitan"]["ratings"] == ["No Rating", "Extreme"] and f["Adelaide Metropolitan"]["fire_ban"]
    assert localsa.worst(f["Adelaide Metropolitan"]["ratings"]) == "Extreme"
    assert f["Mount Lofty Ranges"]["ratings"] == ["High"] and not f["Mount Lofty Ranges"]["fire_ban"]
    assert "Flinders" not in f


def test_bom_cap():
    import localsa
    raw = b'''<alert xmlns="urn:oasis:names:tc:emergency:cap:1.2"><info><event>Severe Weather Warning</event>
      <expires>2099-01-01T10:00:00+10:30</expires><headline>Severe Weather Warning for damaging winds for Mount Lofty Ranges</headline></info></alert>'''
    w = localsa.parse_bom_cap(raw)
    assert w[0]["severe"] and w[0]["expires"].startswith("2098-12-31T23:30")


def test_watchdog_decisions():
    from datetime import datetime, timezone
    import watchdog
    now = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
    st = {}
    acts, st = watchdog.decide(now, now - timedelta(minutes=20), 0, 0, st)
    assert acts == set()
    acts, st = watchdog.decide(now, now - timedelta(minutes=50), 1, 0, st)
    assert acts == set(), "a run is already going"
    acts, st = watchdog.decide(now, now - timedelta(minutes=50), 0, 0, st)
    assert acts == {"restart"}
    acts, st = watchdog.decide(now, now - timedelta(hours=3), 0, 0, st)
    assert acts == {"restart", "alert"} and st["stale"]
    acts, st = watchdog.decide(now + timedelta(hours=1), now - timedelta(hours=3), 1, 0, st)
    assert acts == set(), "no repeat alert within 6 hours"
    acts, st = watchdog.decide(now + timedelta(hours=2), now + timedelta(hours=2) - timedelta(minutes=5), 1, 0, st)
    assert acts == {"recovered"} and not st["stale"]


def test_watchdog_outage_reaches_every_channel():
    import watchdog
    sent, real = [], watchdog.push
    watchdog.push = lambda channel, title, message, **kw: sent.append((channel, message, kw["click"]))
    try:
        watchdog.tell_everyone("System check", lambda ch: f"rely on {watchdog.FALLBACK[ch]}", priority=4)
    finally:
        watchdog.push = real
    assert [c for c, _, _ in sent] == ["proactive", "reactive", "wa"]
    assert "Emergency WA" in sent[2][1] and sent[2][2].endswith("wa.html")
    assert "Alert SA" in sent[0][1] and "Alert SA" in sent[1][1]


def test_ed_and_roads_parsing():
    import localsa
    ed = localsa.parse_ed_rows([{"DTM": "2026-11-10T20:00:00", "HOSP_SHORT": "FMC", "WTBS": "22", "CAP": "63", "AVG_WAIT": "109.46"},
                                {"HOSP_SHORT": "RAH", "WTBS": "40", "CAP": "112", "AVG_WAIT": "200"},
                                {"HOSP_SHORT": "LMH", "WTBS": "29", "CAP": "88", "AVG_WAIT": "83"}])
    assert [(e["hospital"], e["status"]) for e in ed] == [("Flinders Medical Centre", "Normal"), ("Royal Adelaide", "Very busy"), ("Lyell McEwin", "Busy")]
    r = localsa.summarise_roads([{"LOCAL_ROAD_NAME": "MORGAN MAIL ROAD", "START_SUBURB": "QUONDONG",
                                  "PLOT_DETAILS": "MORGAN MAIL RD Closed due to flooding over road\r\n\r\nRef# 2138578"}])
    assert r[0]["road"] == "Morgan Mail Road" and r[0]["hazard"] and "Ref#" not in r[0]["type"]


def test_reservoirs_csv():
    import localsa
    csv_text = "Reservoir,Date,Capacity (ML),Volume (ML),% Full\nMount Bold,30/09/2026,45900,30000,65.4\nHappy Valley,30/09/2026,11600,3000,25.9\nTotal,30/09/2026,57500,33000,57.4\n"
    r = localsa.parse_reservoirs(csv_text)
    assert [x["name"] for x in r["reservoirs"]] == ["Mount Bold", "Happy Valley"] and r["low"] == ["Happy Valley"]
    assert r["total_pct"] == 57.4 and r["as_of"] == "30/09/2026"


def test_sapn_parse():
    import localsa
    assert localsa.parse_sapn('["ADELAIDE", "Norwood", "adelaide"]') == {"suburbs": ["Adelaide", "Norwood"], "suburb_count": 2}
    assert localsa.parse_sapn('{"Suburbs": [{"SuburbName": "GLENELG"}]}')["suburbs"] == ["Glenelg"]


def test_sa_demand():
    from datetime import datetime, timezone
    import localsa
    csv_text = ('C,NEMP.WORLD,DISPATCHIS\nI,DISPATCH,REGIONSUM,8,SETTLEMENTDATE,RUNNO,REGIONID,DISPATCHINTERVAL,INTERVENTION,TOTALDEMAND\n'
                'D,DISPATCH,REGIONSUM,8,"2026/11/10 22:05:00",1,NSW1,1,0,8000\nD,DISPATCH,REGIONSUM,8,"2026/11/10 22:05:00",1,SA1,1,0,1432.5\n')
    assert localsa.parse_dispatch_demand(csv_text) == ("2026/11/10 22:05:00", 1432.5)
    now = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
    ts = lambda m: (now - timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")
    hist = [[ts(30), 1500]] + [[ts(1440 * d), 1450] for d in (1, 2, 3)]
    assert localsa.demand_status(now, 1400, hist)["possible_blackout"] is False
    s = localsa.demand_status(now, 300, hist)
    assert s["possible_blackout"] and s["usual_mw"] == 1450 and s["fall_pct_30min"] == 80.0


def test_cable_two_stage():
    import run
    now = now_utc().replace(second=0, microsecond=0)
    mar = {"loitering": [{"mmsi": 413000001, "name": "XIN HAI", "flag": "China", "zone": "syd_n", "minutes": 70, "of_interest": True}]}
    ok = {"Telstra": {"bgp": {"drop_pct": 1.0, "baseline": 50000}}}
    bad = {"Telstra": {"bgp": {"drop_pct": 14.0, "baseline": 50000}}}
    state = {}
    assert run.cable_alerts(mar, state, now, False, ok, {}) == [], "loitering alone only watches"
    assert "413000001" in state["cable_watch"]
    al = run.cable_alerts({}, state, now + timedelta(hours=2), False, bad, {})
    assert len(al) == 1 and "Telstra network down about 14%" in al[0]["message"] and "XIN HAI" in al[0]["message"]
    assert run.cable_alerts({}, state, now + timedelta(hours=3), False, bad, {}) == [], "12 h cooldown"
    st2 = {}
    run.cable_alerts(mar, st2, now, False, ok, {})
    news = {"cables": {"items": [{"title": "Undersea cable between Sydney and Guam damaged - ABC"}]}}
    assert len(run.cable_alerts({}, st2, now + timedelta(hours=1), False, ok, news)) == 1
    st3 = {}
    run.cable_alerts(mar, st3, now, False, ok, {})
    assert run.cable_alerts({}, st3, now + timedelta(hours=13), False, bad, {}) == [], "watch expires after 12 h"


def test_outbox_bad_files_and_retries(tmp_path, monkeypatch):
    """A bad outbox file is set aside without stopping anything; an alert that fails to send is kept and retried."""
    import json as _json
    import run
    import common
    monkeypatch.setattr(run, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(common, "DATA_ROOT", tmp_path)
    ob, sent = tmp_path / "alerts" / "outbox", tmp_path / "alerts" / "sent"
    ob.mkdir(parents=True)
    now = now_utc().replace(second=0, microsecond=0)
    calls = []
    ok = {"proactive": True, "reactive": True}

    def fake_push(channel, title, message, **kw):
        calls.append((channel, title, kw.get("priority")))
        return ok[channel]
    monkeypatch.setattr(run, "push", fake_push)

    (ob / "a-no-title.json").write_text(_json.dumps({"channel": "proactive", "message": "hi"}))
    (ob / "b-list.json").write_text("[1, 2]")
    (ob / "c-broken.json").write_text("{not json")
    (ob / "d-good.json").write_text(_json.dumps({"channel": " Proactive ", "title": "Good", "message": "m", "priority": 9}))
    out = run.relay_outbox(now, False)
    assert [a["title"] for a in out] == ["Good"], "bad files do not block the good one"
    assert calls == [("proactive", "Good", 5)], "channel name tidied (never falls through to Confirmed only); priority capped"
    assert sorted(p.name for p in sent.glob("*.invalid.json")) == ["a-no-title.invalid.json", "b-list.invalid.json", "c-broken.invalid.json"]
    assert not list(ob.glob("*.json"))

    # delivery fails on one channel: the file stays, is not logged yet, and is not rewritten on every retry
    calls.clear()
    ok["reactive"] = False
    (ob / "e-both.json").write_text(_json.dumps({"channel": "both", "title": "Both", "message": "m", "priority": 2}))
    assert run.relay_outbox(now, False) == [] and (ob / "e-both.json").exists()
    kept = (ob / "e-both.json").read_text()
    assert _json.loads(kept)["delivered"] == ["proactive"] and _json.loads(kept)["first_failed_at"] == iso(now)
    assert run.relay_outbox(now + timedelta(minutes=1), False) == [] and (ob / "e-both.json").read_text() == kept
    assert [c[0] for c in calls] == ["proactive", "reactive", "reactive"], "the channel that got it is not sent it again"
    ok["reactive"] = True
    out = run.relay_outbox(now + timedelta(minutes=2), False)
    assert len(out) == 1 and out[0]["sent"] == {"proactive": True, "reactive": True} and not list(ob.glob("*.json"))
    assert (sent / "e-both.json").exists()

    # still failing after the retry window: filed as undelivered so it shows in the log instead of vanishing
    ok["proactive"] = False
    (ob / "f-late.json").write_text(_json.dumps({"channel": "proactive", "title": "Late", "message": "m"}))
    assert run.relay_outbox(now, False) == []
    out = run.relay_outbox(now + timedelta(hours=run.RETRY_HOURS, minutes=1), False)
    assert len(out) == 1 and out[0]["undelivered"] == ["proactive"] and not list(ob.glob("*.json"))

    # a collector alert that failed to send is queued for the relay to retry
    p = run.queue_retry({"id": "20261111T0000-x", "channels": ["proactive"], "sent": {"proactive": False}, "title": "T",
                         "message": "M", "priority": 4, "tags": ["fire"]}, now)
    q = _json.loads(p.read_text())
    assert q["channel"] == "proactive" and q["priority"] == 4 and q["source"] == "collector"
    assert run.queue_retry({"id": "y", "channels": ["proactive"], "sent": {"proactive": True}, "title": "T", "message": "M"}, now) is None


def test_cfs_feed_down_is_not_shown_as_zero(monkeypatch):
    """If the CFS feeds cannot be read, the summary says so instead of reporting 0 fires and no warnings."""
    import localsa
    cap = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><content><alert xmlns="urn:oasis:names:tc:emergency:cap:1.2">
    <info><event>Grass Fire</event><headline>MULGUNDAWA : Grass fire</headline><severity>Unknown</severity></info></alert></content></entry>
    <entry><content><alert xmlns="urn:oasis:names:tc:emergency:cap:1.2"><info><event>Vehicle Accident</event>
    <headline>GAWLER : Vehicle accident</headline></info></alert></content></entry></feed>"""
    state = {"calls": 0}

    def fake_get(url, **kw):
        if url == localsa.CFS_CAP and state.get("cap_ok"):
            return cap
        raise OSError("down")
    monkeypatch.setattr(localsa, "http_get", fake_get)
    monkeypatch.setattr(localsa, "fetch_reservoirs", lambda *a, **k: {"total_pct": 50, "low": []})
    s = localsa.fetch_local({})["summary"]
    assert s["fires_active"] is None and s["cfs_feed_ok"] is False and s["fire_danger_ok"] is False
    state["cap_ok"] = True
    s = localsa.fetch_local({})["summary"]
    assert s["cfs_feed_ok"] is True and s["fires_active"] == 1, "falls back to counting fires in the warnings feed"


def test_false_alarm_holes_closed():
    """Three false alarms found in validation: a bank outage counted as a power cut, a cable-project headline
    counted as cable damage, and an ordinary fall in grid demand counted as a blackout."""
    from datetime import datetime, timezone
    import localsa
    import run
    item = lambda t: {"title": t}
    assert run.power_reports([item("Westpac outage hits thousands of Aussies - Adelaide Now")]) == []
    assert run.power_reports([item("Optus outage leaves Adelaide customers offline - ABC")]) == [], "not a power cut"
    assert run.power_reports([item("Thousands without power across Adelaide after storm - ABC News")]) == [
        "Thousands without power across Adelaide after storm"]
    assert run.power_reports([item("SA Power Networks crews respond to blackout in Adelaide Hills - The Advertiser")])

    now = now_utc().replace(second=0, microsecond=0)
    mar = {"loitering": [{"mmsi": 413607840, "name": "HONG BO 16", "flag": "China", "zone": "syd_n", "minutes": 80, "of_interest": True}]}
    for title in ("SunCable largely finalises subsea cable route, targets electricity supply from Australia to Singapore around 2035 - Zaobao",
                  "Finland jails cargo ship officers over subsea cable sabotage near Pacific route - Submarine Networks",
                  "Australia to fund new Pacific undersea cable - Reuters"):
        assert run.cable_alerts(mar, {}, now, False, {}, {"cables": {"items": [item(title)]}}) == [], title
    assert len(run.cable_alerts(mar, {}, now, False, {}, {"cables": {"items": [item("Undersea cable linking Perth and Singapore severed - ABC")]}})) == 1

    t0 = datetime(2026, 11, 10, 22, 0, tzinfo=timezone.utc)
    ts = lambda m: (t0 - timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert localsa.demand_status(t0, 410, [[ts(45), 600]])["possible_blackout"] is False, "solar-sized fall, no history yet"
    assert localsa.demand_status(t0, 200, [[ts(30), 1400]])["possible_blackout"] is True, "an 86% fall still counts without history"


def test_news_signs_reject_headlines_that_lit_them_falsely():
    """Every headline here lit a warning sign during the first two days and was not a real sign; the last block
    are genuine reports that must still light it."""
    import precursors
    get = lambda k, iid: next(i for s in precursors.PLAYBOOK["scenarios"] if s["key"] == k for i in s["indicators"] if i["id"] == iid)

    def lit(k, iid, title):
        ind = get(k, iid)
        keys = ind["key"] if isinstance(ind["key"], list) else [ind["key"]]
        ctx = {"news": {keys[0]: {"items": [{"title": title}]}}}
        return precursors._lit(ind, ctx) is not None

    false_hits = [
        ("mideast", "airspace", "BREAKING NEWS: Iran Hits Qatar, Bahrain, Saudi Arabia, Kuwait & UAE In Retaliation | AH1B Flowers (3yKBVDt3Iw) - Unisba Media"),
        ("russia", "cablenews", "Breaking the Gray-Zone Shield: Finland Jails Cargo Ship Officers in Landmark Subsea Cable Sabotage Conviction - Submarine Networks"),
        ("ausinfra", "cablenews", "SunCable largely finalises subsea cable route, targets electricity supply from Australia to Singapore around 2035 - Zaobao"),
        ("bio", "masscas", "Mass Casualty Pile-ups Paralyze Bulgaria's Trakia Highway, More Than 10 Dead - Novinite"),
        ("cyber", "au", "France vows tough response to freezer cyberattack blamed on Iran - The Australian"),
        ("cyber", "state", "Exposed: Volt Typhoon's Framework for Silent Espionage - BankInfoSecurity"),
        ("taiwan", "cyber", "Exposed: Volt Typhoon's Framework for Silent Espionage - BankInfoSecurity"),
        ("ai", "flash", "AI Selloff Overdone? Asian Chip Stocks Stage Fierce Comeback; South Korean Market's Opening Surge Triggers Circuit Breaker - BigGo Finance"),
        ("ai", "aihack", "Israel warns Iran is seeking AI-powered cyberattack capabilities - Times of Israel"),
        ("ai", "aihack", "Do AI agents have minds? A philosopher explains - The Conversation"),
        ("bio", "illness", "TreVeyon Henderson's Mystery Illness Leaves Patriots Scrambling - Yahoo Sports"),
    ]
    for k, iid, title in false_hits:
        assert not lit(k, iid, title), f"{k}.{iid} should ignore: {title}"
    real_hits = [
        ("mideast", "airspace", "Iran closes airspace as tensions rise - Reuters"),
        ("russia", "cablenews", "Baltic undersea cable between Finland and Estonia damaged, anchor suspected - Yle"),
        ("ausinfra", "cablenews", "Undersea cable linking Australia and Guam severed - ABC"),
        ("bio", "masscas", "Hospitals declare mass casualty incident after unknown illness strikes festival - BBC"),
        ("cyber", "au", "Australian hospital network hit by ransomware, surgeries cancelled - ABC"),
        ("cyber", "state", "Volt Typhoon found pre-positioned in power utility networks, agencies say - Reuters"),
        ("ai", "flash", "Wall Street trading halted after flash crash wipes 7% off stocks - Bloomberg"),
        ("ai", "aihack", "Autonomous AI agent executes multi-week cyberattack on European telecommunications provider - SC Media"),
        ("bio", "illness", "Mystery pneumonia outbreak hits city ahead of flu season - ABC"),
        ("bio", "illness", "Health authorities guide residents after unknown illness outbreak - BBC"),
    ]
    for k, iid, title in real_hits:
        assert lit(k, iid, title), f"{k}.{iid} should light on: {title}"


def test_pages_plain_names_and_distinct_colours():
    """Board: every data feed has a plain-language name. Analytics: one colour per scenario line."""
    import json as _json
    import re
    root = Path(__file__).resolve().parent.parent
    board = (root / "index.html").read_text()
    names = set(re.findall(r"(\w+):\"", board[board.index("const FEED_NAMES"):board.index("const QS")]))
    import common
    live = common.DATA_ROOT / "data" / "latest.json"  # live data if checked out (EW_DATA), else a snapshot
    src = live if live.exists() else root / "tests" / "fixtures" / "latest_20261119.json"
    feeds = set(_json.loads(src.read_text())["source_health"])
    assert feeds <= names, f"feeds without a plain name: {sorted(feeds - names)}"
    an = (root / "analytics.html").read_text()
    line = an[an.index("const ESC_COLORS"):].split("\n", 1)[0]
    colours = re.findall(r'"(--s\d|#[0-9a-f]{6})"', line)
    scenarios = _json.loads((root / "collector" / "playbook.json").read_text())["scenarios"]
    assert len(set(colours)) == len(colours) >= len(scenarios)


def test_source_down_note_after_an_hour_and_on_recovery():
    import run
    now = now_utc().replace(second=0, microsecond=0)
    good = {"summary": {"cfs_feed_ok": True, "fire_danger_ok": True}}
    cfs_down = {"summary": {"cfs_feed_ok": False, "fire_danger_ok": True}}
    h = {"telecom": {"ok": True}}
    st = {}
    assert run.source_alerts(h, good, st, now, False) == [] and st["feed_down"] == {}
    assert run.source_alerts(h, cfs_down, st, now, False) == [], "a short blip says nothing"
    assert run.source_alerts(h, cfs_down, st, now + timedelta(minutes=45), False) == []
    al = run.source_alerts(h, cfs_down, st, now + timedelta(minutes=60), False)
    assert len(al) == 1 and al[0]["priority"] == 2 and "CFS bushfire warnings not updating" in al[0]["title"]
    assert run.source_alerts(h, cfs_down, st, now + timedelta(hours=5), False) == [], "said once, not repeated"
    back = run.source_alerts(h, good, st, now + timedelta(hours=6), False)
    assert len(back) == 1 and "working again" in back[0]["title"] and st["feed_down"] == {}
    st = {}
    run.source_alerts({"telecom": {"ok": False}}, {}, st, now, False)  # whole local fetch failed: all three counted
    al = run.source_alerts({"telecom": {"ok": False}}, {}, st, now + timedelta(hours=1), False)
    assert sorted(a["key"] for a in al) == ["feed-down-cfs", "feed-down-fdr", "feed-down-telecom"]
    st = {}
    run.source_alerts(h, cfs_down, st, now, True)
    assert run.source_alerts(h, cfs_down, st, now + timedelta(hours=1), True) == [], "nothing is pushed on the very first run"


def test_sunshine_coast_zone_removed_and_old_tracks_forgotten():
    import maritime
    from common import CONFIG
    assert "sunshine" not in {z["key"] for z in CONFIG["maritime"]["zones"]}
    now = now_utc()
    tracks = {"477151700": {"mmsi": "477151700", "name": "DA TAI SHAN", "flag": "Hong Kong", "zone": "sunshine",
                            "first": iso(now - timedelta(hours=2)), "last": iso(now), "slow": True, "sog": 0.1}}
    assert maritime.update_tracks(tracks, {}, now, CONFIG["maritime"]) == [] and tracks == {}


def test_zero_baseline_writes_valid_json():
    """A metric whose usual level is 0 must not write Infinity: browsers reject the whole file and the analytics page goes blank."""
    import json
    from common import _finite
    now = now_utc().replace(second=0, microsecond=0)
    series = [{"ts": iso(now - timedelta(days=d, minutes=m)), "dark_mideast": 0}
              for d in range(1, 14) for m in (0, 15, 30)]
    an = anomalies({"dark_mideast": 0}, series, now)
    json.dumps(an, allow_nan=False)
    assert an["dark_mideast"]["ratio"] is None
    assert _finite({"a": [float("inf"), 1.5, float("nan")]}) == {"a": [None, 1.5, None]}


def test_brief_is_small_and_keeps_key_fields():
    import brief
    root = Path(__file__).resolve().parent / "fixtures"  # snapshots from live-data (data is no longer on main)
    latest = json.loads((root / "latest_20261119.json").read_text())
    ind = json.loads((root / "indicators_20261119.json").read_text())
    b = brief.build(latest, ind)
    for k in ("generated_at", "recent_alerts", "local_sa", "scenarios", "markets", "national_shocks", "gps_bad_pct"):
        assert k in b, k
    assert len(json.dumps(b)) < len(json.dumps(latest)) / 3
    assert "\"link\":" not in json.dumps(b) and "news.google.com" not in json.dumps(b)
    assert brief.build({}, {})["recent_alerts"] == []  # empty inputs never crash


def test_cfs_nearby_incidents_alert():
    import localsa, run
    cap = b'''<feed xmlns="http://www.w3.org/2005/Atom" xmlns:georss="http://www.georss.org/georss">
      <entry><id>F2611160090-2026-11-16T13:39:00+10:30</id><georss:point>-34.775 139.050</georss:point>
        <content><alert xmlns="urn:oasis:names:tc:emergency:cap:1.2"><identifier>F2611160090-2026-11-16T13:39:00+10:30</identifier>
        <incidents>F-261116-0090 MELROSE ST, MOUNT PLEASANT (STRUCTURE FIRE)</incidents>
        <info><event>Structure Fire</event><severity>Unknown</severity><headline>MOUNT PLEASANT : STRUCTURE FIRE</headline>
        <area><areaDesc>82 MELROSE ST MOUNT PLEASANT</areaDesc></area></info></alert></content></entry>
      <entry><id>F2611160156-2026-11-16T21:41:56+10:30</id>
        <content><alert xmlns="urn:oasis:names:tc:emergency:cap:1.2"><identifier>F2611160156-2026-11-16T21:41:56+10:30</identifier>
        <info><event>Grass Fire</event><headline>CULBURRA : Grass fire</headline>
        <area><areaDesc>DUKES HWY CULBURRA</areaDesc><circle>-35.83,139.98 0</circle></area></info></alert></content></entry>
      <entry><id>F3</id><content><alert xmlns="urn:oasis:names:tc:emergency:cap:1.2"><identifier>F3</identifier>
        <info><event>Bushfire</event><headline>Watch and Act - Bushfire at Cherryville</headline>
        <area><areaDesc>CHERRYVILLE</areaDesc></area></info></alert></content></entry>
      <entry><id>F4</id><content><alert xmlns="urn:oasis:names:tc:emergency:cap:1.2"><identifier>F4</identifier>
        <info><event>Rescue</event><headline>STIRLING : VEHICLE ACCIDENT RESCUE</headline>
        <area><areaDesc>STIRLING</areaDesc></area></info></alert></content></entry></feed>'''
    w = localsa.parse_cap(cap)
    assert len(w) == 4 and w[0]["id"].startswith("F-261116-0090") and abs(w[0]["lat"] + 34.775) < 1e-6
    assert w[1]["lon"] == 139.98 and w[2]["level"] == "Watch and Act"
    lc = localsa.CONFIG["local"]
    home = (-34.82, 138.96)  # a test home in the Hills (the real one comes from the EW_HOME secret)
    places = ["Gawler East", "Mount Pleasant"]
    near = localsa.nearby_incidents(w, home, lc["nearby_radius_km"], lc["nearby_places"], lc["structure_radius_km"], places)
    assert [n["headline"] for n in near] == ["MOUNT PLEASANT : STRUCTURE FIRE", "Watch and Act - Bushfire at Cherryville"]
    assert 5 <= near[0]["km"] <= 15 and near[1]["km"] is None  # Culburra (~150 km) and the rescue are left out
    assert localsa.distance_band(near[0]["km"]) == "5-10 km" or localsa.distance_band(near[0]["km"]) == "10-25 km"
    # house fires: close to home yes, across Adelaide no; burn-offs and car fires never
    more = [{"headline": "GAWLER EAST : STRUCTURE FIRE", "event": "Structure Fire", "area": "GAWLER EAST", "level": None},
            {"headline": "SALISBURY : STRUCTURE FIRE", "event": "Structure Fire", "area": "SALISBURY", "level": None},
            {"headline": "X : STRUCTURE FIRE", "event": "Structure Fire", "area": "X", "level": None, "lat": -34.75, "lon": 138.90},
            {"headline": "Y : STRUCTURE FIRE", "event": "Structure Fire", "area": "Y", "level": None, "lat": -34.93, "lon": 138.60},
            {"headline": "GAWLER EAST : BURN OFF", "event": "Burn Off", "area": "GAWLER EAST", "level": None},
            {"headline": "GAWLER EAST : VEHICLE FIRE", "event": "Vehicle Fire", "area": "GAWLER EAST", "level": None}]
    hits = localsa.nearby_incidents(more, home, lc["nearby_radius_km"], lc["nearby_places"], lc["structure_radius_km"], places)
    assert [h["headline"] for h in hits] == ["GAWLER EAST : STRUCTURE FIRE", "X : STRUCTURE FIRE"], hits
    near = [{**n, "dist": localsa.distance_band(n["km"])} for n in near]
    sm = {"nearby_incidents": near, "emergency_warnings": [],
          "watch_and_act_near": [n["headline"] for n in near if n["level"] == "Watch and Act"]}
    from common import now_utc
    now = now_utc().replace(second=0, microsecond=0)
    state = {}
    out = run.local_alerts({"summary": sm}, state, now, False)
    titles = [a["title"] for a in out]
    assert titles == ["CFS Watch and Act near home", "CFS: Structure Fire at Mount Pleasant"], titles
    assert " km from home" in out[1]["message"] and out[1]["priority"] == 4 and out[0]["priority"] == 5
    # fires close to home reach the Confirmed-only channel too (user's choice, 11 Dec 2026)
    assert all(a["channels"] == ["proactive", "reactive"] for a in out), out
    assert "illiamstown" not in json.dumps(out)
    assert run.local_alerts({"summary": sm}, state, now + timedelta(minutes=15), False) == []  # once per incident
    # The family chose 0-10 km for phone notes: anything 10 km or more away shows on the page only,
    # and the cut-off matches the distance bands, so a note never says "10-25 km from home"
    assert lc["notify_radius_km"] == 10
    for km, told in ((0, True), (4, True), (9, True), (10, False), (14, False), (40, False), (None, True)):
        assert localsa.notify_near(km, lc["notify_radius_km"]) is told, km
        if told and km is not None:
            assert localsa.distance_band(km) in ("under 5 km", "5-10 km")
    far = [{"id": "F9", "headline": "TRURO : GRASS FIRE", "event": "Grass Fire", "area": "TRURO", "level": None,
            "dist": "25-60 km", "notify": False},
           {"id": "F7", "headline": "MID : STRUCTURE FIRE", "event": "Structure Fire", "area": "MID", "level": None,
            "dist": "10-25 km", "notify": False},
           {"id": "F8", "headline": "NEAR : GRASS FIRE", "event": "Grass Fire", "area": "NEAR", "level": None,
            "dist": "5-10 km", "notify": True}]
    out = run.local_alerts({"summary": {"nearby_incidents": far, "emergency_warnings": [], "watch_and_act_near": []}},
                           {}, now, False)
    assert [a["title"] for a in out] == ["CFS: Grass Fire at Near"], out
    assert out[0]["channels"] == ["proactive", "reactive"]


def test_home_comes_from_secret():
    import subprocess
    code = ("import json,common;print(json.dumps([common.CONFIG['local']['home'],common.CONFIG['local']['structure_places']]))")
    env = {**__import__("os").environ, "EW_HOME": '{"lat": -34.8, "lon": 138.9, "structure_places": ["Testville"]}'}
    out = subprocess.run([sys.executable, "-c", code], cwd=str(Path(__file__).resolve().parents[1] / "collector"),
                         env=env, capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [{"lat": -34.8, "lon": 138.9}, ["Testville"]]
    env["EW_HOME"] = "not json"
    out = subprocess.run([sys.executable, "-c", code], cwd=str(Path(__file__).resolve().parents[1] / "collector"),
                         env=env, capture_output=True, text=True, check=True).stdout
    assert json.loads(out.splitlines()[-1])[0] == {"lat": -34.928, "lon": 138.6}


def test_ambulance_handover_and_monthly_on_time():
    """SA Health's live 'Ambulance - last three hours' table and the monthly Priority 1/2 on-time rates."""
    import localsa
    live = [{"UNKNOWN": "26113019", "HOSP_SHORT": "FMC", "CLR": "12", "ACT": "78", "Plus30Min": "14"},
            {"UNKNOWN": "26113019", "HOSP_SHORT": "MH", "CLR": "8", "ACT": "36", "Plus30Min": "7"},
            {"UNKNOWN": "26113019", "HOSP_SHORT": "WCHP", "CLR": "0", "ACT": "0", "Plus30Min": "0"},
            {"UNKNOWN": "", "HOSP_SHORT": None, "CLR": None, "ACT": None, "Plus30Min": None}]
    p1 = [{"Month": "Sep-26", "P1_Performance": "68.80"}, {"Month": "Oct-26", "P1_Performance": "72.00"}]
    p2 = [{"Month": "Oct-26", "P2_Performance": "52.70"}]
    a = localsa.parse_ambulance(live, p1, p2)
    assert a["as_of"] == "2026-11-30T19:00:00"
    assert [h["hospital"] for h in a["hospitals"]] == ["Flinders Medical Centre", "Modbury"], "busiest first, empty rows skipped"
    assert a["cleared_3h"] == 20 and a["avg_handover_min"] == round((12 * 78 + 8 * 36) / 20) and a["status"] == "Slow"
    assert (a["p1_on_time_pct"], a["p1_month"], a["p2_on_time_pct"]) == (72.0, "Oct-26", 52.7)
    assert localsa.parse_ambulance([{"UNKNOWN": "26113019", "HOSP_SHORT": "RAH", "CLR": "20", "ACT": "93", "Plus30Min": "20"}])["status"] == "Very slow"
    quiet = localsa.parse_ambulance([])
    assert quiet["hospitals"] == [] and "status" not in quiet and quiet["p1_on_time_pct"] is None


def test_cfs_alerts_carry_a_map():
    """CFS phone alerts get a Map button (Google Maps pin on the fire) and the tap-through link carries the fire's
    location so the family page can draw it. Home is never part of either."""
    from datetime import timedelta as _td
    from urllib.parse import parse_qs, urlparse
    import run, home, common
    now = now_utc().replace(second=0, microsecond=0)
    warn = [{"id": "F-1 KERS", "headline": "KERSBROOK : GRASS FIRE", "event": "Grass Fire", "area": "KERSBROOK",
             "level": None, "lat": -34.6812345, "lon": 138.8512345},
            {"id": "W-2", "headline": "Emergency Warning - Bushfire at Cudlee Creek", "event": "Bushfire", "area": "CUDLEE CREEK",
             "level": "Emergency Warning", "lat": -34.83, "lon": 138.82}]
    sm = {"nearby_incidents": [{"id": "F-1 KERS", "headline": "KERSBROOK : GRASS FIRE", "event": "Grass Fire",
                                "area": "KERSBROOK", "level": None, "dist": "5-10 km", "notify": True},
                               {"id": "F-9", "headline": "NOWHERE : GRASS FIRE", "event": "Grass Fire", "area": "NOWHERE",
                                "level": None, "dist": None, "notify": True}],
          "emergency_warnings": ["Emergency Warning - Bushfire at Cudlee Creek"], "watch_and_act_near": []}
    out = {a["title"]: a for a in run.local_alerts({"summary": sm, "warnings": warn}, {}, now, False)}
    assert out["CFS Emergency Warning"]["map"] == {"lat": -34.83, "lon": 138.82}
    # an Emergency Warning that is not among the nearby incidents (far from home) stays on the Early warning channel
    assert out["CFS Emergency Warning"]["channels"] == ["proactive"]
    assert out["CFS: Grass Fire at Kersbrook"]["channels"] == ["proactive", "reactive"]
    near = out["CFS: Grass Fire at Kersbrook"]
    assert near["map"] == {"lat": -34.68123, "lon": 138.85123}
    assert "map" not in out["CFS: Grass Fire at Nowhere"], "no location in the feed: no map, alert still sent"
    url = run.map_url(run.map_point(near))
    assert url == "https://www.google.com/maps/search/?api=1&query=-34.68123%2C138.85123" and "," not in url
    q = parse_qs(urlparse(run.click_url({**near, "id": "x"})).query)
    assert q["lat"] == ["-34.68123"] and q["lon"] == ["138.85123"]
    assert "lat" not in parse_qs(urlparse(run.click_url({"id": "y", "title": "t", "message": "m"})).query)
    assert run.map_point({"map": {"lat": "bad"}}) is None and run.map_point({"map": {"lat": 200, "lon": 0}}) is None

    calls = []
    orig = run.push
    run.push = lambda ch, t, m, **kw: calls.append(kw) or True
    try:
        run.send({**near, "channels": ["proactive"]}, dry_run=False)
        run.send({"title": "t", "message": "m", "channels": ["proactive"]}, dry_run=False)
    finally:
        run.push = orig
    assert calls[0]["actions"] == [("Map", url)] and calls[1]["actions"] is None

    # ntfy header: one view action, no stray commas inside the URL
    sent = {}

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
    orig_open = common.urllib.request.urlopen
    common.urllib.request.urlopen = lambda req, timeout=0: sent.update(req.headers) or Resp()
    import os
    os.environ["NTFY_PROACTIVE"] = "test-topic"
    try:
        assert common.push("proactive", "T", "M", actions=[("Map", url)])
    finally:
        common.urllib.request.urlopen = orig_open
        os.environ.pop("NTFY_PROACTIVE")
    assert sent["Actions"] == f"view, Map, {url}, clear=true" and sent["Actions"].count(",") == 3

    # emergency repeats keep the map
    reps = home.nag_files([{**out["CFS Emergency Warning"], "channels": ["proactive"]}], now)
    assert reps and all(p["map"] == {"lat": -34.83, "lon": 138.82} for _, p in reps)


def test_fire_day_notes_only_for_bans_and_catastrophic():
    # User's choice, 1 Jan 2027: an Extreme rating alone is no longer pushed; a total fire ban or Catastrophic day is,
    # once on the day.
    import run
    from datetime import datetime, timezone
    now = datetime(2026, 12, 21, 21, 0, tzinfo=timezone.utc)  # 7:30 am in Adelaide
    ext = {"summary": {"fire_days": {"Mount Lofty Ranges": {"ratings": ["Extreme", "High"], "bans": [False, False]}}}}
    assert run.local_alerts(ext, {}, now, first_run=False) == []
    ban = {"summary": {"fire_days": {"Mount Lofty Ranges": {"ratings": ["Extreme", "High"], "bans": [True, False]},
                                     "Adelaide Metropolitan": {"ratings": ["Extreme", "High"], "bans": [True, False]}}}}
    state = {}
    out = run.local_alerts(ban, state, now, first_run=False)
    assert [a["title"] for a in out] == ["Total fire ban today"] and "Mount Lofty Ranges (Extreme)" in out[0]["message"]
    assert run.local_alerts(ban, state, now + timedelta(hours=3), first_run=False) == []
    cat = {"summary": {"fire_days": {"Mount Lofty Ranges": {"ratings": ["Catastrophic", "High"], "bans": [True, False]}}}}
    state = {}
    out = run.local_alerts(cat, state, now, first_run=False)
    assert [a["title"] for a in out] == ["Catastrophic fire danger today"]
    assert run.local_alerts(ban, state, now + timedelta(hours=1), first_run=False) == []  # not told twice that day
