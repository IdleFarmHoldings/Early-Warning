"""The stock exchange's own announcements: listed companies telling the market about a cyber incident.

Why (16 Dec 2026, user's choice: "this is an early warning system after all"): a listed company must tell the ASX
straight away, and it usually does so hours before the news. Origin's 1Bill told the ASX at 8:28 am on 14 Dec; our
alert went out about 8 hours later. Wesfarmers' cyber update about Bunnings: about 8.5 hours earlier than our alert. Monash IVF halted
trading a full day before it announced its data breach. Alliance Aviation told the ASX on 16 Dec and was never
alerted at all.

Two signals, both the company's own words, so they count as confirmed:
- An announcement whose headline is about a cyber incident ("Origin investigating cyber security incident").
- A trading halt whose reason, in the halt document, is a cyber incident. The headline only says "Trading Halt";
  the reason is inside the PDF, so each new halt's document is read once (about 8-10 halts a day).

Source: the ASX's public announcements list (asx.api.markitdigital.com, what asx.com.au itself loads; no key), checked
from GitHub's servers on 16 Dec 2026. 1000 announcements cover about two days, so one call of 300 every 15 minutes
misses nothing. Halt documents come from the same public service's /file/ address.

Pure functions apart from fetch(), so they can be tested offline. Alerts are made by incidents.py (big brands) and
auhacks.py (everyone else), not here.
"""
import io
import json
import re
from datetime import datetime, timedelta, timezone

from common import CONFIG, http_get, iso

CFG = CONFIG.get("asx", {})
BASE = "https://asx.api.markitdigital.com/asx-research/1.0"
LIST = BASE + "/markets/announcements?itemsPerPage={n}"
FILE = BASE + "/file/{key}"
COMPANY = BASE + "/companies/{sym}/announcements"
PAGE = "https://www.asx.com.au/markets/company/{sym}"
FRESH_H = 24  # announcements older than this never alert (the list reaches back about two days)

# Headlines that disclose an incident. Tested against real ones (tests/test_asx.py): "Further update on criminal cyber
# incidents" (WOW), "Wesfarmers cyber security update", "Material unauthorised data access" (Monash IVF), "FLT
# Investigating Cyber Security Incident", "Third Party Service Provider Cyber Incident" (Endeavour).
CYBER = re.compile(
    r"\b(cyber[- ]?(security[- ]?)?(incidents?|attacks?|events?|matters?|breach(es)?|intrusions?|update)|criminal cyber|"
    r"unauthori[sz]ed (data |system |network |third[- ]party )?access|data (security )?(breach|incident|theft|leak)|"
    r"ransomware|security (incident|breach)|privacy (incident|breach)|"
    r"(IT|system|systems|network|technology) (outage|incident|disruption|intrusion))\b", re.I)
# Cyber security companies announce business news with the same words ("Cyber security contract win").
NOT_INCIDENT = re.compile(
    r"\b(contracts?|partnerships?|agreements?|acquisitions?|acquires?|awards?|launch\w*|products?|platforms?|placement|"
    r"capital raising|raising|investors?|presentations?|webinar|conference|appoint\w*|wins?|won|selected|orders?|"
    r"revenue|customers? (win|growth)|growth|quarterly|annual report|results|insurance cover)\b", re.I)
HALT = re.compile(r"\b(trading halt|pause in trading|suspension (from|of) (official )?quotation|voluntary suspension)\b", re.I)
# In a halt document, the sentence that gives the reason.
REASON = re.compile(r"\b(pending|in relation to|relating to|regarding|in connection with|reason|while|until)\b", re.I)
SUFFIX = re.compile(r"[\s,]+(limited|ltd\.?|plc|inc\.?|corp\.?|corporation|n\.?v\.?|nl)$", re.I)
KEEP_LOWER = {"of", "and", "the", "for", "&"}
# Listed groups whose brands the family knows better than the company name.
BRANDS = {"WES": "Bunnings, Kmart, Officeworks, Target, Priceline", "WOW": "Woolworths, BIG W",
          "EDV": "Dan Murphy's, BWS", "COL": "Coles", "QAN": "Qantas, Jetstar", "TPG": "TPG, Vodafone, iiNet",
          "MPL": "Medibank, ahm", "JBH": "JB Hi-Fi, The Good Guys", "HVN": "Harvey Norman",
          "SUL": "Supercheap Auto, Rebel, BCF", "AQZ": "Alliance Airlines", "ORG": "Origin Energy",
          "AGL": "AGL energy", "TLS": "Telstra", "FLT": "Flight Centre", "NHF": "nib health insurance",
          "MVF": "Monash IVF", "SHL": "Sonic Healthcare (pathology)", "HLS": "Healius (pathology)",
          "AMP": "AMP super and banking", "IAG": "NRMA Insurance, SGIO", "SUN": "Suncorp, AAMI",
          "SGR": "The Star casinos", "VEA": "Viva Energy, Shell and Coles Express service stations",
          "ALD": "Ampol service stations"}


def clean_name(display, symbol=""):
    """'ALLIANCE AVIATION SERVICES LIMITED' -> 'Alliance Aviation Services'. Short all-letter words that are not
    ordinary words stay in capitals ('AGL ENERGY LIMITED' -> 'AGL Energy')."""
    name = (display or "").strip()
    if not name:
        return symbol.upper()
    for _ in range(2):
        name = SUFFIX.sub("", name).strip()
    words = []
    for w in name.split():
        low = w.lower()
        if low in KEEP_LOWER and words:
            words.append(low)
        elif len(w) <= 3 and w.isalpha() and not re.search(r"[aeiou]", low) or w.upper() in {"AGL", "IVF", "IAG", "AMP", "JB", "BWS", "NAB", "ANZ", "CBA", "TPG"}:
            words.append(w.upper())
        else:
            words.append(w[:1].upper() + w[1:].lower() if w.isupper() or w.islower() else w)
    return " ".join(words)


def is_cyber(headline):
    h = headline or ""
    return bool(CYBER.search(h)) and not NOT_INCIDENT.search(h)


def is_halt(headline):
    return bool(HALT.search(headline or ""))


def halt_reason(text):
    """The reason sentence of a halt document if it is a cyber incident, else None. Capital raisings by cyber
    security companies are not incidents."""
    flat = re.sub(r"\s+", " ", text or "")
    for sent in re.split(r"(?<=[.;])\s+", flat[:6000]):
        if CYBER.search(sent) and REASON.search(sent) and not re.search(
                r"\b(capital raising|placement|acquisition|financing|entitlement offer|contract|takeover)\b", sent, re.I):
            return sent.strip()[:240]
    return None


def _when(s):
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def parse_list(data):
    """Announcement rows: {key, at, symbol, company, industry, headline, sensitive}."""
    d = (data or {}).get("data") or {}
    out = []
    for i in (d.get("items") if isinstance(d, dict) else d) or []:
        if not isinstance(i, dict) or not i.get("headline"):
            continue
        info = (i.get("companyInfo") or [{}])
        info = info[0] if isinstance(info, list) and info and isinstance(info[0], dict) else {}
        sym = (i.get("symbol") or ((i.get("companies") or [{}])[0] or {}).get("symbolDisplay") or "").upper()
        out.append({"key": i.get("documentKey") or f"{sym}-{i.get('date')}", "at": i.get("date"), "symbol": sym,
                    "company": info.get("displayName") or "", "industry": info.get("industry") or "",
                    "headline": " ".join(str(i["headline"]).split())[:200], "sensitive": bool(i.get("isPriceSensitive"))})
    return out


def disclosures(rows, halt_reasons, now, names=None):
    """Cyber disclosures in the list: cyber headlines, and halts whose document gives a cyber reason.
    halt_reasons: {document key: reason sentence or None}. names: {symbol: display name} looked up separately for
    rows the list gave no company name. Newest first."""
    out, seen = [], set()
    for r in rows:
        dt = _when(r["at"])
        if not dt or now - dt > timedelta(hours=FRESH_H) or dt - now > timedelta(hours=1):
            continue
        kind, reason = None, None
        if is_cyber(r["headline"]):
            kind = "announcement"
        elif is_halt(r["headline"]) and halt_reasons.get(r["key"]):
            kind, reason = "halt", halt_reasons[r["key"]]
        if not kind or (r["symbol"], kind) in seen:
            continue
        seen.add((r["symbol"], kind))
        display = r["company"] or (names or {}).get(r["symbol"], "")
        name = clean_name(display, r["symbol"])
        out.append({"symbol": r["symbol"], "name": name, "named": bool(display), "brands": BRANDS.get(r["symbol"], ""),
                    "kind": kind, "headline": r["headline"], "reason": reason, "at": iso(dt),
                    "sensitive": r["sensitive"], "industry": r["industry"],
                    "link": PAGE.format(sym=r["symbol"].lower()) if r["symbol"] else ""})
    return sorted(out, key=lambda d: d["at"], reverse=True)


def title(d):
    """One line in the style of a news headline, so the existing triage can read it."""
    if d["kind"] == "halt":
        return f"{d['name']} halts trading over a cyber incident: {d['reason']}"[:200]
    return f"{d['name']} tells the ASX: {d['headline']}"[:200]


def message(d):
    """What the family reads. Says it is the company's own notice, and what to do."""
    b = d.get("brands") or ""
    who = f"{d['name']} ({b})" if b and b.lower() not in d["name"].lower() else d["name"]
    if d["kind"] == "halt":
        lead = (f"{who} stopped trading its shares on the stock exchange because of a cyber incident. "
                "Details usually follow within a day.")
    else:
        lead = f"{who} told the stock exchange: \"{d['headline']}\". This is the company's own notice, usually hours before the news."
    return lead


def pdf_text(raw):
    """Text of a PDF (halt documents are 1-2 pages; some are encrypted with an empty password)."""
    from pypdf import PdfReader  # installed by the collector workflow; imported here so tests do not need it
    reader = PdfReader(io.BytesIO(raw))
    if reader.is_encrypted:
        reader.decrypt("")
    return " ".join((p.extract_text() or "") for p in reader.pages[:3])


def _company_name(sym):
    data = json.loads(http_get(COMPANY.format(sym=sym.lower()), timeout=15, accept="application/json"))
    return ((data or {}).get("data") or {}).get("displayName") or ""


def fetch(state, now):
    """The latest announcements, plus the reason of each new trading halt (read once, kept 3 days in state).
    Returns {"disclosures", "checked", "halts_read", "errors"}."""
    errors = []
    rows = parse_list(json.loads(http_get(LIST.format(n=int(CFG.get("per_call", 300))), timeout=30,
                                          accept="application/json")))
    if not rows:
        raise RuntimeError("ASX announcements list came back empty (layout changed?)")
    # document key -> {"r": reason ("" = not cyber, "?" = could not read), "at": when read}; kept 3 days
    seen = state.setdefault("asx_halts", {})
    read = 0
    for r in rows:
        if not is_halt(r["headline"]) or r["key"] in seen:
            continue
        dt = _when(r["at"])
        if not dt or now - dt > timedelta(hours=FRESH_H) or read >= int(CFG.get("halts_per_check", 8)):
            continue
        read += 1
        try:
            reason = halt_reason(pdf_text(http_get(FILE.format(key=r["key"]), timeout=30))) or ""
        except ImportError:
            errors.append("PDF reader (pypdf) not installed: trading halts not read this check")
            break  # try again next check, once the workflow has installed it
        except Exception as e:  # noqa: BLE001 - one unreadable document must not stop the rest
            reason = "?"
            errors.append(f"halt {r['symbol']}: {type(e).__name__}: {e}"[:160])
        seen[r["key"]] = {"r": reason, "at": iso(now)}
    cutoff = iso(now - timedelta(days=3))
    for k in [k for k, v in seen.items() if not isinstance(v, dict) or v.get("at", "") < cutoff]:
        seen.pop(k)
    reasons = {k: v["r"] for k, v in seen.items() if v["r"] and v["r"] != "?"}
    names = {}
    for r in rows:
        hit = is_cyber(r["headline"]) or (is_halt(r["headline"]) and reasons.get(r["key"]))
        if hit and not r["company"] and r["symbol"] and r["symbol"] not in names and len(names) < 5:
            try:
                names[r["symbol"]] = _company_name(r["symbol"])
            except Exception as e:  # noqa: BLE001
                errors.append(f"name {r['symbol']}: {type(e).__name__}: {e}"[:160])
    return {"disclosures": disclosures(rows, reasons, now, names), "checked": len(rows), "halts_read": read,
            "newest": rows[0]["at"], "errors": errors}
