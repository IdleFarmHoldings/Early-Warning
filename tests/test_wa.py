"""The WA family's channel (user's choice, 11 Dec 2026): national alerts plus their own local emergencies, never the
SA-only ones, and their own page (wa.html, fed by data/wa.json)."""
import base64
import gzip
import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "collector"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

from common import channel_list, channel_value, now_utc  # noqa: E402

HOME = (-31.0, 120.0)  # a made-up test home in inland WA (the real one comes from the EW_WA_HOME secret)


def square(lat, lon, d=0.3):
    """A GeoJSON polygon (lon, lat order) of about +-d degrees around a point."""
    return {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [[
        [lon - d, lat - d], [lon + d, lat - d], [lon + d, lat + d], [lon - d, lat + d], [lon - d, lat - d]]]}}


def warning(wid, wtype, lat, lon, headline, poly=False, suburbs=()):
    w = {"id": wid, "warning-type": wtype, "headline": headline, "action-statement": "Monitor conditions",
         "suburbs": list(suburbs), "lga": [], "location": {"latitude": lat, "longitude": lon, "value": headline.title()}}
    if poly:
        w["geo-source"] = {"type": "FeatureCollection", "features": [square(lat, lon)]}
    return w


def incident(iid, itype, lat, lon, suburb, **kw):
    return {"id": iid, "incident-type": itype, "incident-status": "On scene", "suburbs": [suburb],
            "location": {"latitude": lat, "longitude": lon, "value": suburb}, **kw}


RAW = {
    "warnings": {"warnings": [
        warning("w1", "Bushfire Emergency Warning", -31.2, 120.1, "TESTVALE AND NORTH TESTVALE"),       # ~24 km
        warning("w2", "Bushfire Watch and Act", -31.9, 120.3, "FARAWAY ROCK"),                         # ~100 km
        warning("w3", "Bushfire Advice", -33.5, 121.0, "COAST TOWN"),                                  # ~290 km: not ours
        warning("w4", "Heatwave Advice", -31.4, 120.5, "INLAND REGION", poly=True),                    # home inside? no
        warning("w5", "Heatwave Watch and Act", -31.0, 120.0, "OUR REGION", poly=True),                # covers home
        warning("w6", "Bushfire Advice", -31.05, 120.05, "NEXT DOOR"),                                 # ~7 km
    ]},
    "incidents": {"incidents": [
        incident("i1", "Bushfire", -31.03, 120.02, "NEARBYVILLE"),                  # ~4 km: alert
        incident("i2", "Burn Off", -31.01, 120.01, "NEARBYVILLE"),                  # never
        incident("i3", "Bushfire", -31.2, 120.0, "MIDWAY"),                         # ~22 km: page only
        incident("i4", "Earthquake", -31.4, 120.2, "QUAKE FLATS", **{"earthquake-magnitude": "4.1"}),  # ~48 km
        incident("i5", "Road Crash", -31.0, 120.01, "HIGHWAY"),                     # never
    ]},
    "fire_danger": {"fireDangerRatings": [
        {"description": "North Goldfields", "area": "WA_FW060", "forecasts": {"0": {"fireDanger": "High"}, "1": {"fireDanger": "Extreme"}}},
        {"description": "South Goldfields", "area": "WA_FW061", "forecasts": {"0": {"fireDanger": "Moderate"}, "1": {"fireDanger": "High"}}},
        {"description": "Perth Inner", "area": "WA_FW091", "forecasts": {"0": {"fireDanger": "Catastrophic"}, "1": {"fireDanger": "High"}}},
    ]},
    "fire_bans": {"totalFireBans": [{"title": "Total Fire Ban - North Goldfields", "date": "2026-12-12"},
                                    {"title": "Total Fire Ban - Perth Inner", "date": "2026-12-12"}]},
    "bom": [{"title": "Heatwave Warning for Goldfields forecast district", "severe": True},
            {"title": "Severe Thunderstorm Warning for Perth Metropolitan", "severe": True},
            {"title": "Cancellation of Heatwave Warning for Goldfields", "severe": True}],
    "outlook": [{"date": "2026-12-12", "tmax": 41, "tmin": 24, "gust": 50, "rain": 0}],
}


@pytest.fixture
def wa(monkeypatch):
    import walocal
    monkeypatch.setitem(walocal.WC, "home", {"lat": HOME[0], "lon": HOME[1]})
    monkeypatch.setitem(walocal.WC, "town", "Testvale")
    return walocal


def test_channel_lists():
    assert channel_list("both") == ["proactive", "reactive"] and channel_list("wa") == ["wa"]
    assert channel_list(["reactive", "wa", "both"]) == ["reactive", "wa", "proactive"]
    assert channel_list("nonsense") == ["proactive"] and channel_list(None) == ["proactive"]
    assert channel_value(["reactive", "proactive"]) == "both" and channel_value(["wa"]) == "wa"
    assert channel_value(["proactive", "reactive", "wa"]) == ["proactive", "reactive", "wa"]


def test_national_alerts_reach_wa_but_sa_ones_never(monkeypatch):
    import run
    monkeypatch.delenv("NTFY_WA", raising=False)
    assert not run.wa_wanted({"key": "inc-x", "category": "cyber", "channels": ["proactive"]}), "no WA topic yet: nothing"
    monkeypatch.setenv("NTFY_WA", "test-topic-wa")
    assert run.wa_wanted({"key": "inc-x", "category": "cyber", "channels": ["proactive"]})
    assert not run.wa_wanted({"key": "cfs-near-x", "category": "nature", "sa_only": True})
    assert not run.wa_wanted({"key": "breach-x", "category": "cyber", "private": True})
    assert not run.wa_wanted({"key": "feed-down-cfs", "category": "system"})
    assert run.wa_wanted({"key": "weekly-ok", "category": "system"}) and run.wa_wanted({"key": "drill", "category": "system"})
    # SA's local alerts are all marked SA-only
    loc = {"summary": {"emergency_warnings": ["Emergency Warning - Bushfire at Cudlee Creek"], "watch_and_act_near": [],
                       "nearby_incidents": []}}
    out = run.sa_only(run.local_alerts(loc, {}, now_utc(), False))
    assert out and all(a["sa_only"] for a in out)


def test_analysis_alerts_mirror_confirmed_ones_to_wa(monkeypatch):
    import run
    monkeypatch.setenv("NTFY_WA", "test-topic-wa")
    assert run.with_wa(["proactive", "reactive"], {}) == ["proactive", "reactive", "wa"]
    assert run.with_wa(["reactive"], {}) == ["reactive", "wa"]
    assert run.with_wa(["proactive"], {}) == ["proactive"], "the SA digest and SA heads-ups stay off the WA channel"
    assert run.with_wa(["proactive"], {"wa": True}) == ["proactive", "wa"]
    assert run.with_wa(["reactive"], {"sa_only": True}) == ["reactive"]
    assert run.with_wa(["reactive"], {"wa": False}) == ["reactive"]
    monkeypatch.delenv("NTFY_WA")
    assert run.with_wa(["reactive"], {}) == ["reactive"]


def test_relay_sends_confirmed_analysis_alert_to_wa(tmp_path, monkeypatch):
    import common
    import run
    monkeypatch.setattr(run, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(common, "DATA_ROOT", tmp_path)
    monkeypatch.setenv("NTFY_WA", "test-topic-wa")
    got = []
    monkeypatch.setattr(run, "send", lambda a, dry_run: got.append(list(a["channels"])) or {c: True for c in a["channels"]})
    ob = tmp_path / "alerts" / "outbox"
    ob.mkdir(parents=True)
    (ob / "x-big.json").write_text(json.dumps({"channel": "both", "title": "Big hack", "message": "m", "priority": 4}))
    (ob / "x-digest.json").write_text(json.dumps({"channel": "proactive", "title": "Daily digest", "message": "m"}))
    (ob / "x-wa.json").write_text(json.dumps({"channel": "wa", "title": "For WA", "message": "m"}))
    (ob / "y-repeat.json").write_text(json.dumps({"channel": ["proactive", "wa"], "title": "REPEAT 2", "message": "m",
                                                  "source": "collector"}))
    out = {a["title"]: a for a in run.relay_outbox(now_utc(), False)}
    assert got == [["proactive", "reactive", "wa"], ["proactive"], ["wa"], ["proactive", "wa"]]
    assert out["Big hack"]["channels"] == ["proactive", "reactive", "wa"]
    run.save_wa(list(out.values()))
    wa_json = json.loads((tmp_path / "data" / "wa.json").read_text())
    assert [a["title"] for a in wa_json["recent_alerts"]] == ["Big hack", "For WA", "REPEAT 2"]


def test_wa_click_opens_wa_page():
    import run
    a = {"id": "x", "title": "t", "message": "m"}
    assert run.click_url(a, "wa").startswith(run.CONFIG["wa"]["board_url"] + "?")
    assert run.click_url(a, "proactive").startswith(run.CONFIG["board_url"] + "?")


def test_emergency_repeats_keep_the_wa_channel():
    import home
    files = home.nag_files([{"key": "wa-ew-1", "channels": ["wa"], "priority": 5, "title": "t", "message": "m"},
                            {"key": "x", "channels": ["proactive", "reactive", "wa"], "priority": 5, "title": "t", "message": "m"}],
                           now_utc())
    chans = {p["channel"] if isinstance(p["channel"], str) else tuple(p["channel"]) for _, p in files}
    assert chans == {"wa", ("proactive", "reactive", "wa")}


def test_wa_summary_is_public_safe(wa):
    sm = wa.summarise(RAW, {}, now_utc())
    pub = {k: v for k, v in sm.items() if not k.startswith("_")}
    text = json.dumps(pub)
    assert "Testvale" not in json.dumps(pub["fire_danger"]) and '"km"' not in text, "no exact distances in the public file"
    assert [w["id"] for w in pub["warnings_near"]] == ["w1", "w5", "w2", "w6", "w4"]  # most serious, then nearest, first
    assert next(w for w in pub["warnings_near"] if w["id"] == "w5")["dist"] == "home area"
    assert [i["id"] for i in pub["incidents_near"]] == ["i1", "i3", "i4"]
    assert pub["fire_danger"] == {"North Goldfields": {"today": "High", "tomorrow": "Extreme"},
                                  "South Goldfields": {"today": "Moderate", "tomorrow": "High"}}
    assert pub["fire_bans"] == [{"title": "Total Fire Ban - North Goldfields", "date": "2026-12-12"}]
    assert pub["bom"] == ["Heatwave Warning for Goldfields forecast district"]
    assert pub["feeds_ok"]["warnings"] and not pub["feeds_ok"].get("fuel")


def test_wa_alerts(wa):
    now = now_utc().replace(second=0, microsecond=0)
    sm = wa.summarise(RAW, {}, now)
    state = {}
    out = wa.alerts(sm, state, now, False)
    by = {a["key"]: a for a in out}
    assert all(a["channels"] == ["wa"] for a in out), "WA local alerts never reach the SA channels"
    assert by["wa-ew-w1"]["priority"] == 5 and "km from home" in by["wa-ew-w1"]["message"]
    assert by["wa-wa-w5"]["priority"] == 4 and "in your area" in by["wa-wa-w5"]["message"], "heat Watch and Act: no alarm"
    assert by["wa-wa-w2"]["priority"] == 4 and by["wa-wa-w2"]["title"] == "DFES Watch and Act: Bushfire"
    assert by["wa-heat-w4"]["priority"] == 3
    assert by["wa-adv-w6"]["priority"] == 3
    assert by["wa-inc-i1"]["title"] == "DFES: Bushfire at Nearbyville" and by["wa-inc-i1"]["map"] == {"lat": -31.03, "lon": 120.02}
    assert "wa-inc-i3" not in by and "wa-inc-i2" not in by and "wa-inc-i5" not in by
    assert by["wa-quake-i4"]["priority"] == 4
    fdr = [k for k in by if k.startswith("wa-fdr-")]
    assert len(fdr) == 1 and "northgoldfields" in fdr[0] and "tomorrow" in fdr[0]
    assert any(k.startswith("wa-tfb-") for k in by) and any(k.startswith("wa-bom-") for k in by)
    assert "wa-adv-w3" not in by
    assert wa.alerts(sm, state, now + timedelta(minutes=15), False) == [], "once per warning"


def test_wa_feed_down_note(wa):
    now = now_utc().replace(second=0, microsecond=0)
    state = {}
    down = {"feeds_ok": {"warnings": False}}
    assert wa.feed_notes(down, state, now, False) == []
    out = wa.feed_notes(down, state, now + timedelta(minutes=61), False)
    assert out[0]["channels"] == ["wa"] and "not readable" in out[0]["title"]
    assert wa.feed_notes(down, state, now + timedelta(minutes=90), False) == []
    back = wa.feed_notes({"feeds_ok": {"warnings": True}}, state, now + timedelta(minutes=120), False)
    assert "working again" in back[0]["title"]


def test_wa_off_without_home(monkeypatch):
    import walocal
    monkeypatch.setitem(walocal.WC, "home", None)
    health = {}
    assert walocal.run({}, now_utc(), False, health) == ([], None) and "off" in health["wa_local"]["note"]


def test_fuelwatch_parse():
    import walocal
    raw = b"""<rss version="2.0"><channel><title>FuelWatch</title>
      <item><title>171.7: A</title><brand>Ampol</brand><price>171.7</price><location>TESTVALE</location></item>
      <item><title>165.9: B</title><brand>Puma</brand><price>165.9</price><location>NORTH TESTVALE</location></item>
    </channel></rss>"""
    assert walocal.parse_fuel(raw) == {"cheapest": 165.9, "average": 168.8, "stations": 2, "where": "Puma, North Testvale"}
    assert walocal.parse_fuel(b"<rss><channel></channel></rss>") is None


def test_save_analysis_accepts_wa():
    from save_analysis import Invalid, check_alerts
    ok = check_alerts([{"slug": "a", "channel": "wa", "title": "t", "message": "m", "priority": 3},
                       {"slug": "b", "channel": "proactive", "title": "t", "message": "m", "priority": 4, "wa": True},
                       {"slug": "c", "channel": "both", "title": "t", "message": "m", "priority": 4, "sa_only": True}])
    assert ok[0][1]["channel"] == "wa" and ok[1][1]["wa"] is True and ok[2][1]["sa_only"] is True
    with pytest.raises(Invalid):
        check_alerts([{"slug": "a", "channel": "proactive", "title": "t", "message": "m", "priority": 3, "wa": "yes"}])


def test_council_area_alone_is_not_near_home(wa, monkeypatch):
    """11 Dec 2026: a bushfire about 400 km away was called 'near home' because it lay in the family's (huge, outback)
    council area. Council areas match fire bans only."""
    monkeypatch.setitem(wa.WC, "lgas", ["SHIRE OF TESTVALE"])
    far = warning("far", "Bushfire Advice", -29.5, 125.2, "DISTANT LAKES")
    far["lga"] = ["SHIRE OF TESTVALE"]
    raw = {"warnings": {"warnings": [far]}}
    sm = wa.summarise(raw, {}, now_utc())
    assert sm["warnings_near"] == [] and wa.alerts(sm, {}, now_utc(), False) == []
    named = warning("town", "Bushfire Advice", -29.5, 125.2, "TESTVALE", suburbs=["TESTVALE"])
    sm = wa.summarise({"warnings": {"warnings": [named]}}, {}, now_utc())
    assert [w["id"] for w in sm["warnings_near"]] == ["town"], "a warning naming the town itself still counts"


def test_local_news_must_name_the_town(wa):
    items = [{"title": "JonBenet case: Boulder police speak - People.com", "date": ""},
             {"title": "Engineers blow up 300-tonne boulder - BBC", "date": ""},
             {"title": "Testvale hospital emergency department busy - Local Paper", "date": ""},
             {"title": "Goldfields roads closed after storm - ABC", "date": ""}]
    assert [n["title"][:8] for n in wa.fresh_news(items, now_utc(), 48)] == ["Testvale", "Goldfiel"]
    assert wa.news_terms() == '"Testvale"'


def test_news_refused_keeps_last_headlines(wa, monkeypatch, tmp_path):
    import common
    monkeypatch.setattr(common, "DATA_ROOT", tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "wa.json").write_text(json.dumps({"news": {"power": [{"title": "Testvale power cut - Paper", "date": ""}]}}))
    monkeypatch.setattr(wa, "fetch", lambda now: ({"warnings": {"warnings": []}, "news": {"power": []}},
                                                  {"news_power": "HTTPError: HTTP Error 429"}))
    _, sm = wa.run({}, now_utc(), False, {})
    assert [n["title"] for n in sm["news"]["power"]] == ["Testvale power cut - Paper"]
