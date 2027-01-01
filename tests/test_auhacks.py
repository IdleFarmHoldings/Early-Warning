import sys
from datetime import timedelta
from email.utils import format_datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "collector"))
import auhacks  # noqa: E402
import incidents  # noqa: E402
from common import iso  # noqa: E402
from datetime import datetime, timezone  # noqa: E402

NOW = datetime(2026, 12, 10, 21, 0, tzinfo=timezone.utc)  # Fri 11 Dec 2026, 7:30 am in Adelaide (notes wait until 7)


def item(title, hours_ago=2, desc=""):
    return {"title": title, "date": format_datetime(NOW - timedelta(hours=hours_ago)), "link": "https://x/" + title[:8],
            "desc": desc}


def news(**topics):
    return {k: {"items": v} for k, v in topics.items()}


BUNNINGS = news(
    breach_au=[item("Bunnings reveals cyber attack to ASX in latest Aussie company targeted: 'Remain alert' - Yahoo Finance"),
               item("Bunnings data breach impacts 70,000 customers and suppliers - Cybersixt"),
               item("Your personal information has been stolen in a cyber-attack. Can you sue? - The Guardian"),
               item("Major Australian grocery chain takes down online platforms following cyber incident - Retail News"),
               item("Woolworths says customer data sample published online after hack - ABC News")],
    cyber_au=[item("Maryland unemployment site offline after AI-powered cyber attack - WTOP")],
    breach_asx=[item("Wesfarmers (WES) Bunnings Cyber Incident Update - StockWireX")])


def test_company_names_from_headlines():
    assert auhacks.company("Bunnings reveals cyber attack to ASX in latest Aussie company targeted") == "Bunnings"
    assert auhacks.company("Bunnings data breach impacts 70,000 customers and suppliers") == "Bunnings"
    assert auhacks.company("Major Australian grocery chain takes down online platforms following cyber incident") is None
    assert auhacks.company("As Australia is hit by a wave of cyber-attacks, how are they doing it?") is None
    assert auhacks.company("Hackers target Adelaide Dental Group patient records") == "Adelaide Dental Group"
    assert auhacks.company("Total Tools confirms customer data accessed in cyber incident") == "Total Tools"
    assert auhacks.company("Australia Post cyber attack reveals shocking government dysfunction") == "Australia Post"
    assert auhacks.company("Hacked personal data of 10m Woolworths customers offered for sale") is None
    assert auhacks.company("Watch 9News Latest Stories - Australian companies hit by cyber attack") is None
    # 11 Dec 2026, first live check: a market column and NAB under its full name went to phones
    assert auhacks.company("Closing Bell: ASX down, down, prices are down as cyber attack tests patience of shoppers") is None


def test_asx_disclosure_is_not_a_banking_incident():
    # 10 Dec 2026: "to ASX" put Bunnings under "Banking & payments", which had already alerted about NAB.
    assert incidents.classify("Bunnings reveals cyber attack to ASX in latest Aussie company targeted") == (1, None)
    assert incidents.classify("Wesfarmers (ASX:WES) says Bunnings hit by cyber attack") == (1, None)
    assert incidents.classify("ASX outage halts share trading across Australia")[0] == 3
    assert incidents.classify("National Australia Bank (ASX:NAB) online banking outage")[1] == "Banking & payments"


def test_confirmed_australian_hack_alerts_once():
    state = {}
    out, board = auhacks.assess({}, BUNNINGS, state, NOW, False)
    assert [a["title"] for a in out] == ["Hack at Bunnings (Australia)"]
    a = out[0]
    assert a["channels"] == ["proactive"] and a["priority"] == 3 and len(a["message"]) < 390
    assert "Bunnings reveals cyber attack" in a["message"] and "ignore texts" in a["message"]
    names = {b["name"] for b in board}
    assert "Bunnings" in names and "Maryland" not in names and "Woolworths" in names  # Woolworths listed, not pushed
    assert auhacks.assess({}, BUNNINGS, state, NOW + timedelta(hours=1), False)[0] == []  # once per company


def test_first_live_check_false_alerts():
    n = news(breach_au=[
        item("Closing Bell: ASX down, down, prices are down as cyber attack tests patience of shoppers - The Market Online"),
        item("Why National Australia Bank (ASX:NAB) meets shareholders straight after a cyber attack knocked out online banking - Simply Wall St"),
        item("NAB hit by cyberattack as Australian banks face heightened cyber threats - Cyber Daily")])
    out, board = auhacks.assess({}, n, {}, NOW, False)
    assert out == [] and "Closing Bell" not in {b["name"] for b in board}


def test_not_told_twice_when_the_analysis_already_sent_it():
    recent = [{"title": "Bunnings hacked: 70,000 records", "message": "Bunnings says hackers accessed...",
               "sent_at": iso(NOW - timedelta(hours=14))}]
    assert auhacks.assess({}, BUNNINGS, {}, NOW, False, recent=recent)[0] == []


def test_family_company_and_big_brands_are_left_to_their_own_checks():
    assert auhacks.assess({}, BUNNINGS, {}, NOW, False, services=["Bunnings"])[0] == []
    woolies = news(breach_au=[item("Woolworths confirms second cyber incident - ABC News")])
    assert auhacks.assess({}, woolies, {}, NOW, False)[0] == []


def test_single_unconfirmed_report_is_board_only():
    n = news(au_hack_feeds=[item("Pipeworks Plumbing hit by ransomware, Adelaide customers affected - Cyber Daily")])
    out, board = auhacks.assess({}, n, {}, NOW, False)
    assert out == [] and board[0]["name"] == "Pipeworks Plumbing" and board[0]["confirmed"] is False


def test_australia_from_the_story_summary():
    n = news(au_hack_feeds=[item("Total Tools confirms customer data accessed in cyber incident - Cyber Daily",
                                 desc="The Australian tool retailer says names and emails were taken.")])
    out, _ = auhacks.assess({}, n, {}, NOW, False)
    assert [a["title"] for a in out] == ["Hack at Total Tools (Australia)"]


def test_overseas_story_in_an_australian_outlet_is_not_australian():
    n = news(au_hack_feeds=[item("DoorDash confirms data breach caused by AI-powered cyberattack - iTnews",
                                 desc="The US delivery giant says 274 million emails were taken.")])
    out, board = auhacks.assess({}, n, {}, NOW, False)
    assert out == [] and board == []


def test_daily_cap_and_end_date():
    shops = ["Total Tools", "Pet Circle", "Adore Beauty", "Koala Furniture", "Linen House"]
    n = news(breach_au=[item(f"{s} confirms Australian customer data stolen in cyber attack - ABC News") for s in shops])
    state = {}
    out, board = auhacks.assess({}, n, state, NOW, False)
    assert len(out) == 3 and len(board) == 5
    later = NOW + timedelta(hours=1)
    assert auhacks.assess({}, n, state, later, False)[0] == []  # cap reached today; the rest stay on the board
    feb = datetime(2027, 2, 1, 2, 0, tzinfo=timezone.utc)
    n2 = news(breach_au=[dict(item("Pet Circle confirms Australian customer data stolen in cyber attack - ABC News"),
                              date=format_datetime(feb - timedelta(hours=1)))])
    out, board = auhacks.assess({}, n2, {}, feb, False)
    assert out == [] and board[0]["name"] == "Pet Circle"  # after 31 Jan 2027: board only


def test_ransomware_claims_are_board_only_unless_the_family_uses_it():
    fetched = {"ransomware": [{"victim": "Hills Vet Clinic", "domain": "hillsvet.com.au", "group": "akira",
                               "discovered": iso(NOW - timedelta(hours=3))},
                              {"victim": "Old Victim", "discovered": iso(NOW - timedelta(days=5))}]}
    out, board = auhacks.assess(fetched, {}, {}, NOW, False)
    assert out == [] and [b["name"] for b in board] == ["Hills Vet Clinic"] and board[0]["confirmed"] is False
    out, _ = auhacks.assess(fetched, {}, {}, NOW, False, services=["Hills Vet Clinic"])
    assert len(out) == 1 and out[0]["private"] is True and "not confirmed" in out[0]["message"]


def test_new_australian_breach_on_have_i_been_pwned():
    h = {"Title": "Koala Furniture", "Domain": "koala.com.au", "AddedDate": iso(NOW - timedelta(hours=5)),
         "PwnCount": 210000, "IsFabricated": False, "IsSpamList": False}
    out, board = auhacks.assess({"hibp": h}, {}, {}, NOW, False)
    assert [a["title"] for a in out] == ["Hack at Koala Furniture (Australia)"] and "210,000 accounts" in out[0]["message"]
    overseas = dict(h, Title="DoorDash", Domain="doordash.com")
    assert auhacks.assess({"hibp": overseas}, {}, {}, NOW, False)[0] == []


def test_parse_items_keeps_the_summary():
    raw = (b'<?xml version="1.0"?><rss><channel><item><title>Bunnings breach</title><link>https://x</link>'
           b'<pubDate>Thu, 10 Dec 2026 08:00:00 +1100</pubDate><description>&lt;p&gt;The Australian hardware chain'
           b'&lt;/p&gt;</description></item></channel></rss>')
    it = auhacks.parse_items(raw)[0]
    assert it["title"] == "Bunnings breach" and "Australian hardware chain" in it["desc"]


def test_december_misses_are_australian_without_saying_so():
    # Dec 2026: these hacks were in the news but never reached phones. The headlines don't say "Australia",
    # and only the triage's few big brands used to count as Australian.
    for head, name in [("David Jones reports cyber incident affecting customer information", "David Jones"),
                       ("Monash IVF reports material data breach, halts shares", "Monash IVF"),
                       ("Dan Murphy's says some member account details were accessed", "Dan Murphy"),
                       ("Maggie Beer warns customers after supplier data breach", "Maggie Beer")]:
        assert auhacks.company(head) == name and auhacks._is_au(head), head
    # Names also used abroad still need Australia in the story
    assert not auhacks._is_au("Vodafone says hackers reached customers' bank details")
    assert not auhacks._is_au("Target data breach hits millions of shoppers")
    out, _ = auhacks.assess({}, news(breach_au=[item("David Jones confirms cyber incident, customer data accessed - ABC News")]),
                            {}, NOW, False)
    assert [a["title"] for a in out] == ["Hack at David Jones (Australia)"]


def test_household_names_do_not_count_toward_the_cap():
    # 11 Dec 2026: three notes by 11 am (two of them junk) used up the day, so David Jones never reached phones.
    shops = ["Total Tools", "Pet Circle", "Adore Beauty"]
    n = news(breach_au=[item(f"{s} confirms Australian customer data stolen in cyber attack - ABC News", hours_ago=5)
                        for s in shops]
             + [item("David Jones confirms cyber incident, customer data accessed - ABC News", hours_ago=1),
                item("Koala Furniture confirms Australian customer data stolen in cyber attack - ABC News", hours_ago=1)])
    state = {}
    out, board = auhacks.assess({}, n, state, NOW, False)
    assert [a["title"] for a in out] == ["Hack at Total Tools (Australia)", "Hack at Pet Circle (Australia)",
                                         "Hack at Adore Beauty (Australia)", "Hack at David Jones (Australia)"]
    assert state["au_hacks_day"].endswith("|3")  # Koala Furniture waits on the board
    assert auhacks.household("David Jones") and auhacks.household("Dan Murphy") and not auhacks.household("Koala Furniture")
