"""The stock exchange's own cyber disclosures (collector/asx.py). Headlines are real ones from the ASX list, read from
GitHub's servers on 16 Dec 2026."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "collector"))
import asx  # noqa: E402
import auhacks  # noqa: E402
import incidents  # noqa: E402
from common import iso  # noqa: E402

NOW = datetime(2026, 12, 16, 6, 30, tzinfo=timezone.utc)  # 5 pm in Adelaide

REAL_CYBER = [
    "Further update on criminal cyber incidents",          # Woolworths, 16 Dec
    "Wesfarmers cyber security update",                     # Wesfarmers (Bunnings), 14 Dec
    "Cyber security update", "Cyber Security Update",       # Monash IVF
    "Material unauthorised data access",                    # Monash IVF, 4 Dec
    "FLT Investigating Cyber Security Incident",            # Flight Centre, 26 Nov
    "Origin investigating cyber security incident",         # Origin, 16 Dec
    "1Bill investigating cyber security incident",          # Origin's 1Bill, 14 Dec
    "Third Party Service Provider Cyber Incident",          # Endeavour (Dan Murphy's), 10 Dec
    "Alliance investigating cyber security incident",       # Alliance Aviation, 16 Dec: never alerted
]
REAL_ORDINARY = [
    "Change of Director's Interest Notice*3", "Further Summer Program Results at the Adina Lithium Project",
    "Change in substantial holding", "Update - Notification of buy-back - TLS", "Withdrawal of FY27 earnings guidance",
    "Trading Halt", "Pause in Trading", "Endeavour Group Board Update", "2026 AGM - Chair and CEO Address and Proxy Summary",
    "Application for quotation of securities - NAB", "End of Day", "Estimated Weekly NTA as at 14.12.2026",
]
# Cyber security companies' business news uses the same words.
CYBER_BUSINESS = [
    "Cyber security contract win with federal agency", "Strategic partnership to deliver cyber security incident response",
    "Placement to fund cyber security platform expansion", "Investor presentation - cyber security growth",
    "Quarterly activities report - cyber security incident response revenue up 40%",
]


def test_real_cyber_headlines_match():
    for h in REAL_CYBER:
        assert asx.is_cyber(h), h


def test_ordinary_and_cyber_business_headlines_do_not_match():
    for h in REAL_ORDINARY + CYBER_BUSINESS:
        assert not asx.is_cyber(h), h


def test_halt_reason_from_document_text():
    doc = ("ASX Limited. Monash IVF Group Limited (ASX: MVF) requests a trading halt. The trading halt is requested "
           "pending an announcement in relation to a cyber security incident. The Company expects the halt to end on "
           "the earlier of the announcement or the start of trading on Friday.")
    assert "cyber security incident" in asx.halt_reason(doc)
    assert asx.halt_reason("The trading halt is requested pending an announcement regarding a capital raising.") is None
    assert asx.halt_reason("Halt pending an announcement in relation to a proposed acquisition of a cyber security "
                           "business.") is None
    assert asx.halt_reason("") is None


def test_company_names():
    assert asx.clean_name("ALLIANCE AVIATION SERVICES LIMITED") == "Alliance Aviation Services"
    assert asx.clean_name("WOOLWORTHS GROUP LIMITED") == "Woolworths Group"
    assert asx.clean_name("AGL ENERGY LIMITED") == "AGL Energy"
    assert asx.clean_name("MONASH IVF GROUP LIMITED") == "Monash IVF Group"
    assert asx.clean_name("FLIGHT CENTRE TRAVEL GROUP LIMITED") == "Flight Centre Travel Group"
    assert asx.clean_name("", "aqz") == "AQZ"


def row(sym, company, headline, hours_ago=1, key=None):
    return {"documentKey": key or f"2924-{sym}-{headline[:6]}", "date": iso(NOW - timedelta(hours=hours_ago)),
            "symbol": sym, "companyInfo": [{"displayName": company, "industry": "x"}] if company else [],
            "headline": headline, "isPriceSensitive": True}


def listing(*rows):
    return {"data": {"items": list(rows), "count": len(rows)}}


def test_disclosures_fresh_cyber_and_halts_only():
    rows = asx.parse_list(listing(
        row("AQZ", "ALLIANCE AVIATION SERVICES LIMITED", "Alliance investigating cyber security incident"),
        row("FLT", "FLIGHT CENTRE TRAVEL GROUP LIMITED", "FLT Investigating Cyber Security Incident", hours_ago=30),
        row("MVF", "MONASH IVF GROUP LIMITED", "Trading Halt", key="halt-mvf"),
        row("EMN", "", "Trading Halt", key="halt-emn"),
        row("TLS", "TELSTRA GROUP LIMITED", "Update - Notification of buy-back - TLS")))
    found = asx.disclosures(rows, {"halt-mvf": "pending an announcement in relation to a cyber security incident"}, NOW)
    assert [(d["symbol"], d["kind"]) for d in found] == [("AQZ", "announcement"), ("MVF", "halt")]
    assert found[0]["brands"] == "Alliance Airlines"
    assert "halts trading over a cyber incident" in asx.title(found[1])


def test_big_brand_on_the_asx_alerts_both_channels_before_the_news():
    found = asx.disclosures(asx.parse_list(listing(
        row("WOW", "WOOLWORTHS GROUP LIMITED", "Further update on criminal cyber incidents"))), {}, NOW)
    state = {}
    scored = incidents.triage({}, NOW, state, asx=found)
    s = next(s for s in scored if s["target"] == "Supermarkets & food")
    assert s["severity"] == "Warning" and s["attack"] and s["confirmed"]
    alerts = incidents.incident_alerts(scored, state, NOW, first_run=False)
    assert len(alerts) == 1
    a = alerts[0]
    assert a["channels"] == ["proactive", "reactive"] and a["priority"] == 4
    assert "told the stock exchange" in a["message"] and "Woolworths, BIG W" in a["message"]
    # The next check sees the same notice: not told again
    assert incidents.incident_alerts(incidents.triage({}, NOW + timedelta(minutes=15), state, asx=found), state,
                                     NOW + timedelta(minutes=15), first_run=False) == []


def test_smaller_company_on_the_asx_gets_one_early_warning_note():
    found = asx.disclosures(asx.parse_list(listing(
        row("AQZ", "ALLIANCE AVIATION SERVICES LIMITED", "Alliance investigating cyber security incident"))), {}, NOW)
    state = {}
    alerts, board = auhacks.assess({}, {}, state, NOW, False, asx_found=found)
    assert len(alerts) == 1
    a = alerts[0]
    assert a["channels"] == ["proactive"] and a["priority"] == 3
    assert a["title"] == "Hack at Alliance Aviation Services (Australia)"
    assert "Alliance Airlines" in a["message"] and "own notice" in a["message"]
    assert board[0]["kind"] == "asx" and board[0]["confirmed"]
    again, _ = auhacks.assess({}, {}, state, NOW + timedelta(minutes=15), False, asx_found=found)
    assert again == []


def test_asx_notice_not_repeated_when_already_told():
    found = asx.disclosures(asx.parse_list(listing(
        row("ORG", "ORIGIN ENERGY LIMITED", "Origin investigating cyber security incident"))), {}, NOW)
    recent = [{"title": "Hack at Origin Energy's 1Bill", "message": "Origin Energy is investigating a cyber attack at 1Bill",
               "at": iso(NOW - timedelta(days=2))}]
    alerts, _ = auhacks.assess({}, {}, {}, NOW, False, recent=recent, asx_found=found)
    assert alerts == []


def test_asx_notice_for_a_family_company_is_private():
    found = asx.disclosures(asx.parse_list(listing(
        row("WES", "WESFARMERS LIMITED", "Wesfarmers cyber security update"))), {}, NOW)
    alerts, _ = auhacks.assess({}, {}, {}, NOW, False, services=["Kmart"], asx_found=found)
    assert len(alerts) == 1 and alerts[0]["private"] and "Kmart" in alerts[0]["title"]


def test_big_brand_without_a_triage_target_is_not_dropped():
    # Before 16 Dec 2026 a Qantas hack was skipped here as a "big brand", but the triage has no airline target, so it
    # was never pushed by anyone.
    news = {"breach_au": {"items": [
        {"title": "Qantas confirms customer data accessed in cyber incident - ABC News",
         "date": NOW.strftime("%a, %d %b %Y %H:%M:%S GMT"), "link": "https://x/q"}]}}
    alerts, _ = auhacks.assess({}, news, {}, NOW, False)
    assert [a["title"] for a in alerts] == ["Hack at Qantas (Australia)"]


def test_pdf_text_reads_a_real_pdf():
    pypdf = __import__("pytest").importorskip("pypdf")
    from io import BytesIO
    w = pypdf.PdfWriter()
    w.add_blank_page(200, 200)
    buf = BytesIO()
    w.write(buf)
    assert asx.pdf_text(buf.getvalue()).strip() == ""


def test_small_asx_note_waits_for_the_morning():
    found = asx.disclosures(asx.parse_list(listing(
        row("UNI", "UNIVERSAL STORE HOLDINGS LIMITED", "UNI provides update on data breach"))), {}, NOW)
    midnight = datetime(2026, 12, 16, 13, 45, tzinfo=timezone.utc)  # 00:15 in Adelaide
    state = {}
    alerts, board = auhacks.assess({}, {}, state, midnight, False, asx_found=found)
    assert alerts == [] and board[0]["kind"] == "asx"  # on the board straight away, phones wait
    morning = datetime(2026, 12, 16, 20, 45, tzinfo=timezone.utc)  # 07:15 in Adelaide, still within 24 h
    alerts, _ = auhacks.assess({}, {}, state, morning, False, asx_found=found)
    assert [a["title"] for a in alerts] == ["Hack at Universal Store Holdings (Australia)"]
