"""What could be hacked next (forecast.py), and the analysis's own predictions (save_analysis.keep_predictions)."""
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "collector"))
sys.path.insert(0, str(ROOT / "tools"))
import auhacks  # noqa: E402
import campaigns  # noqa: E402
import forecast as F  # noqa: E402
from common import iso  # noqa: E402
from save_analysis import keep_predictions, prediction_record  # noqa: E402

NOW = datetime(2026, 12, 25, 22, 0, tzinfo=timezone.utc)
SINCE = NOW - timedelta(days=40)


def rep(title, days):
    return {"title": title, "at": iso(NOW - timedelta(days=days)), "kind": "attack", "link": "https://x/1"}


def v(name, sector, days, big=False):
    return {"name": name, "sector": sector, "big": big, "at": iso(NOW - timedelta(days=days)), "last_at": iso(NOW - timedelta(days=days)), "via": None}


def test_victims_are_the_hacked_not_the_mentioned():
    led = [rep("Kmart Yotpo data breach exposes customer details", 6), rep("Cyberattack hits Kmart Australia, exposing customer names", 6),
           rep("Coles pockets $360 million boost from Woolworths cyber attack", 2), rep("$360m sales bonanza for Coles after Woolworths cyber attack", 2),
           rep("Westpac says glitch not a cyberattack as customers report missing money", 3), rep("Westpac: not a cyberattack, bank says", 3),
           rep("Boost Juice hit by hackers", 9)]  # one report only
    out = F.victims([], led, [], [], NOW)
    assert [(x["name"], x["sector"], x["via"]) for x in out] == [("Kmart", "retail", "Yotpo")]
    assert F.victims(out, led, [], [], NOW) == out  # the same reports again change nothing


def test_one_name_per_organisation():
    for a in ("Australia’s Home Affairs", "Home Affairs", "Australian Home Affairs Department"):
        assert F.canonical(a) == "Home Affairs"
    assert F.canonical("Universal Store Holdings Limited") == "Universal Store" and F.canonical("Dicker") == "Dicker Data"
    assert F.canonical("Koala Furniture") == "Koala Furniture" and F.sector_of("Koala Furniture") == "retail"


def test_a_wave_lifts_every_sector_and_old_hacks_fade():
    calm = F.predict([v("A", "food", 38)], NOW, SINCE)
    wave = F.predict([v(f"S{i}", "retail", i % 8) for i in range(16)], NOW, SINCE)
    assert wave["retail"] > 0.8 and wave["health"] > calm["health"] * 1.5
    assert F.predict([v("A", "food", 1)], NOW, SINCE)["food"] > calm["food"]
    assert all(0.02 <= p <= 0.95 for p in wave.values())


def test_forecasts_use_only_what_was_known_and_are_marked_later():
    vs = [v("Shop1", "retail", 12), v("Shop2", "retail", 7)]
    start = NOW - timedelta(days=9)
    assert F.predict(vs, start, SINCE) == F.predict(vs[:1], start, SINCE)  # the later hack is invisible then
    track = []
    F.build(vs, track, start, SINCE)
    F.build(vs, track, start + timedelta(hours=2), SINCE)
    assert len(track) == 1 and "hit" not in track[0]  # one a day
    before = dict(track[0]["p"])
    out = F.build(vs, track, NOW, SINCE)
    assert track[0]["p"] == before and track[0]["hit"]["retail"] == ["Shop2"] and track[0]["hit"]["health"] == []
    assert out["record"]["days"] == 1 and out["record"]["marked"] == len(F.SECTORS) + 1
    assert "all-clear" in out["note"]


def test_two_named_attackers_never_share_a_campaign():
    """26 Dec 2026: a chain of look-alikes had joined China, Russia, Iran and criminals into one campaign of 170."""
    heads = ["Chinese hackers use ransomware on US hospitals", "Hospitals and power grid hit by ransomware in Canada",
             "Russian hackers use ransomware on Polish power grid", "Russian hackers deploy ransomware at Danish electricity company",
             "Chinese hackers steal data from US hospitals with ransomware"]
    led = [{**campaigns.classify(h), "title": h, "pub": "", "link": "", "at": iso(NOW - timedelta(days=9 - i * 2)), "topic": "cyber_state",
            "id": str(i)} for i, h in enumerate(heads)]
    for g in campaigns.link(campaigns.incidents(led, NOW)):
        assert len({i["actor"] for i in g if i["actor"]}) <= 1


def test_australia_says_criminals_keeps_our_attacks_out_of_a_state_campaign():
    def r(h, d):
        return {**campaigns.classify(h), "title": h, "pub": "", "link": "", "at": iso(NOW - timedelta(days=d)), "topic": "cyber_au", "id": h}
    led = [r("Chinese hackers use ransomware on US hospitals", 6), r("Australian hospital hit by ransomware attack", 4)]
    assert campaigns.official_view(led, NOW) is None
    joined = campaigns.link(campaigns.incidents(led, NOW))
    assert max(len(g) for g in joined) == 2
    led += [r("Australia Blames Criminal Syndicates for Cyberattack Wave", 3), r("Australia says 'offshore', 'opportunistic' criminals behind cyberattacks", 3)]
    view = campaigns.official_view(led, NOW)
    assert view["who"] == "criminals"
    china = next(g for g in campaigns.link(campaigns.incidents(led, NOW), view) if g[0]["actor"] == "China")
    assert len(china) == 1


def test_share_market_pieces_and_untouched_companies_are_not_new_hacks():
    for t in ("Origin Energy (ASX:ORG) Shares May Be A Bargain On Cyberattack Concerns", "Virgin Australia says customers not affected by recent data breach",
              "Wesfarmers (ASX:WES): FY26 Earnings, Trading Update and Cyber Incident", "Dicker Data's (ASX:DDR) Cyber Incident Touched 57 Microsoft Tenancies: What Partners and Shareholders Know So Far"):
        assert auhacks.not_a_new_hack(t), t
    for t in ("Australian Shares Close Higher; AMP Bank Discloses Data Breach", "MatchWorks cyberattack exposes personal data of 25K Australian job seekers", "Rolex Australia Confirms Data Breach, Warns Customers of Potential Phishing Attacks",
              "TAFE NSW says student and staff data breached in cyber security incident"):
        assert not auhacks.not_a_new_hack(t), t
    assert auhacks.company("Christmas chaos in Australia as cyberattack hits supermarket giant") is None


TODAY = date(2026, 12, 26)
P = {"id": "yotpo-more", "text": "Another Australian retailer says it was caught by the Yotpo hack", "why": "Over 90 businesses", "chance_pct": 80, "by": "2027-01-09"}


def test_predictions_cannot_be_changed_or_dropped():
    store, notes = keep_predictions([P], [], TODAY)
    assert store[0]["made"] == "2026-12-26" and not notes
    again, _ = keep_predictions([{**P, "chance_pct": 95, "by": "2027-02-01", "text": "x"}], store, TODAY + timedelta(days=1))
    assert again == store
    assert keep_predictions([], store, TODAY)[0] == store  # left out: still on the record
    early, notes = keep_predictions([{**P, "outcome": "no"}], store, TODAY)
    assert "outcome" not in early[0] and notes
    done, _ = keep_predictions([{**P, "outcome": "yes", "outcome_note": "n"}], store, TODAY + timedelta(days=2))
    assert done[0]["outcome"] == "yes" and "outcome" not in store[0]
    assert keep_predictions([{**P, "outcome": "no"}], done, date(2027, 2, 1))[0] == done  # marked once
    rec = prediction_record(done)
    assert {k: rec[k] for k in ("marked", "came_true", "expected_true", "brier")} == \
        {"marked": 1, "came_true": 1, "expected_true": 0.8, "brier": 0.04}
    assert rec["hacks"]["marked"] == 1 and rec["world"] == {"marked": 0}


def test_bad_predictions_are_skipped_not_fatal():
    bad = [{**P, "id": "a", "chance_pct": 100}, {**P, "id": "b", "by": "2026-12-26"}, {**P, "id": "c", "by": "2027-12-01"}, {**P, "id": "d", "why": ""}, "nonsense"]
    store, notes = keep_predictions(bad, [], TODAY)
    assert store == [] and len(notes) == 5
    many, _ = keep_predictions([{**P, "id": f"p{i}"} for i in range(9)], [], TODAY)
    assert len(many) == 6


def test_hacks_verified_by_the_analysis_are_added_and_cleared_ones_stay_out():
    status = {"hacked_orgs": [{"name": "Canberra Health Services", "sector": "health", "date": "2026-12-24", "via": "Everlight Radiology", "url": "https://x"},
                              {"name": "Bad Sector", "sector": "nope", "date": "2026-12-24"}, {"name": "Bad Date", "sector": "health", "date": "soon"}, "junk"],
              "not_hacked": ["Australian Finance Group"]}
    led = [rep("Australian Finance Group contains BrokerEngine cyber incident", 12), rep("Australian Finance Group cyber incident", 12)]
    store, out = F.update({}, led, [], [], NOW, status)
    assert [(x["name"], x["via"]) for x in store["victims"]] == [("Canberra Health Services", "Everlight Radiology")]
    health = next(x for x in out["sectors"] if x["key"] == "health")
    assert any("Everlight Radiology" in w for w in health["why"])
    again, _ = F.update(store, led, [], [], NOW + timedelta(minutes=15), {})  # sent once is enough
    assert again["victims"] == store["victims"] and again["cleared"] == ["Australian Finance Group"]
