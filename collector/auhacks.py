"""Hacks at Australian businesses, big and small (user's choice, 11 Dec 2026, during the wave of Australian hacks).

The main incident triage (incidents.py) only pushes hacks at big, essential services. This module catches the rest:
a confirmed hack of any named Australian business gets ONE phone note on the Early warning channel (priority 3), at
most `per_day` a day, until `until` (config small_hacks). After that date it keeps listing them for the board only.

Sources (all public, checked from GitHub's servers on 11 Dec 2026):
- Cyber Daily's security feed and iTnews: Australian outlets that report small breaches the main news misses.
- Google News search for stock exchange (ASX) disclosures of cyber incidents (news_watch "breach_asx"), plus the
  existing breach_au / cyber_au searches.
- ransomware.live: victims that ransomware gangs list on their leak sites, filtered to Australia. These are the
  criminals' own claims, so they never push on their own: board only, unless the family uses that business.
- Have I Been Pwned's latest added breach (verified leaked data; CC BY 4.0, credited in the message).
- The stock exchange's own announcements (asx.py, 16 Dec 2026): a listed company telling the ASX about a cyber
  incident, or halting trading because of one. The company's own words, usually hours before the news.

"Confirmed" means 2+ outlets, or a headline where the company itself speaks (says, confirms, reveals, tells the ASX).
Big brands the incident triage pushes (an essential-service target, tier 3+: banks, supermarkets, telcos, fuel, health,
government) and companies on the family's private list (handled by family.breach_alerts, phones only) are left to those
checks, so nothing is told twice. Other big brands (Qantas, Australia Post...) are told here: the triage has no target
for them, so it would never push them (found 16 Dec 2026).
Pure functions apart from fetch(), so they can be tested offline.
"""
import json
import re
from pathlib import Path
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from common import CONFIG, http_get, iso
from home import ADL, Alerts
import family
import incidents

CFG = CONFIG.get("small_hacks", {})
FEEDS = [("Cyber Daily", "https://www.cyberdaily.au/security?format=feed&type=rss"),
         ("iTnews", "https://www.itnews.com.au/rss/rss.ashx")]
RANSOMWARE = "https://api.ransomware.live/v2/countryvictims/AU"
HIBP = "https://haveibeenpwned.com/api/v3/latestbreach"
NEWS_KEYS = ["au_hack_feeds", "breach_asx", "breach_public", "breach_au", "cyber_au"]
FRESH_H = 72

# The company itself speaks, or it went to the stock exchange: confirmed even from one outlet.
SPEAKS = re.compile(r"\b(confirms?|confirmed|says|said|reveals?|discloses?|disclosed|notif\w+|statement|admits?|"
                    r"acknowledg\w+|warns? (customers|members|patients)|investigating|told (the )?ASX|ASX)\b", re.I)
# Words that start a headline but are not a company ("Major Australian grocery chain...", "As Australia is hit...").
GENERIC = {"a", "an", "the", "as", "after", "your", "how", "what", "why", "when", "who", "is", "are", "was", "major",
           "australians", "aussies", "hackers", "hacker", "hacked", "cyber", "cyberattack",
           "data", "report", "reports", "exclusive", "breaking", "another", "latest", "new", "foreign", "global", "ai",
           "ai-powered", "massive", "second", "third", "inside", "experts", "government", "police", "state", "federal",
           "former", "top", "big", "small", "popular", "leading", "ransomware", "breach", "update", "live", "watch",
           "explainer", "opinion", "analysis", "scam", "scams", "scammers", "this", "these", "more", "over", "millions",
           "thousands", "christmas", "weekend", "supermarket", "supermarkets", "giant", "retail", "retailer", "retailers", "company", "banks",
           "shoppers", "farmers", "stolen", "signs", "real", "full", "customers", "victims", "us", "uk", "nz", "asx", "oaic", "acsc", "asd", "fbi", "cisa"}
# A place on its own is not a business, but it can start one's name ("Adelaide Dental Group").
PLACES = {"australia", "australian", "aussie", "south", "sa", "nsw", "victoria", "queensland", "sydney", "melbourne", "brisbane", "perth", "adelaide",
          "canberra", "tasmania", "darwin", "hobart"}
LEAD = re.compile(r"^\W*((?:[A-Z0-9][\w&'.’-]*)(?:\s+(?:[A-Z0-9][\w&'.’-]*|&|of|and)){0,3})")
AFTER_WORD = re.compile(r"\b(?i:hackers?|attackers?|ransomware gang|cyber ?attack|cyber incident|data breach|breach|hack)"
                        r"\s+(?i:at|on|of|hits?|targets?|strikes?)\s+((?:[A-Z][\w&'.’-]*)(?:\s+[A-Z][\w&'.’-]*){0,3})")
TAIL = re.compile(r"\s+(Confirms?|Says|Reveals?|Hit|Hacked|Data|Breach|Cyber\w*|Customers?|Investigat\w+|Suffers|"
                  r"Warns|Hack|Attack|Incident|Update|Outage|Down)\b.*$")
FOREIGN = re.compile(r"\b(US|U\.S\.|American|UK|British|Britain|NHS|Canada|Canadian|Europe\w*|India\w*|Japan\w*|"
                     r"Singapore\w*|Maryland|Texas|California|New York|Florida|states)\b")


def _split(item):
    t = item.get("title", "")
    head, pub = (t.rsplit(" - ", 1) + [""])[:2] if " - " in t else (t, item.get("pub", ""))
    return head.strip(), (pub or item.get("pub", "")).strip()


def _when(s):
    if not s:
        return None
    try:
        dt = parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# Share-market commentary and aftermath: about an old hack, not news of a new one (24-25 Dec 2026: "Origin Energy Shares
# May Be A Bargain On Cyberattack Concerns" and "Universal Store Balances Store Expansion..." went to phones as new hacks).
INVESTOR = re.compile(r"\b(shares? (may|might|could|price|look|are|is)|shareholders?|bargain|valuation|earnings|trading update|"
                      r"store expansion|dividends?|price target|buy or sell|undervalued|investors? (should|need)|closing bell)\b", re.I)
UNTOUCHED = re.compile(r"\bnot (been )?(affected|impacted|hacked|compromised)\b|\bunaffected\b|\brul(es?|ed) out\b", re.I)
FURTHER = re.compile(r"\b(second|third|another|new|more|further|again|fresh|widens?|wider|worse)\b", re.I)


def not_a_new_hack(title):
    return bool(INVESTOR.search(title) or UNTOUCHED.search(title))


MEDIA = re.compile(r"^\W*(Watch|Video|Live|Listen|Podcast|Photos?|Opinion)\b|Latest Stories", re.I)


def company(head):
    """The business a hack headline is about ("Bunnings reveals cyber attack..." -> "Bunnings"), or None."""
    if MEDIA.search(head):
        return None
    for m in (AFTER_WORD.search(head), LEAD.match(head)):
        if not m:
            continue
        name = TAIL.sub("", m.group(1)).strip(" .,:;'’")
        name = re.sub(r"[’']s$", "", name)
        words = name.split()
        while words and words[0].lower() in GENERIC:
            words.pop(0)
        if not words or len(" ".join(words)) < 3 or all(w.lower() in GENERIC | PLACES for w in words):
            continue
        name = " ".join(words)
        if incidents.AU.fullmatch(name) or name.isdigit():
            continue
        # The hack must be about this name: a column label ("Closing Bell: ASX down ... as cyber attack tests
        # shoppers", 11 Dec 2026) or a name far from the hack words is not a business that was hacked.
        rest = head[head.find(name) + len(name):]
        if m.re is LEAD and (re.match(r"\s*[:|]", rest) or not family.HACK.search(rest[:70])):
            continue
        return name[:40]
    return None


# Organisations on our list (au_orgs.json) whose name is not also used abroad: a headline naming them is about
# Australia even when it does not say so. Until 1 Jan 2027 only the incident triage's few big brands counted, so
# "David Jones reports cyber incident" and "Monash IVF reports material data breach" (Dec 2026) were dropped as foreign.
_REG = json.loads((Path(__file__).resolve().parent / "au_orgs.json").read_text())
SHARED_ABROAD = {"Aldi", "Bupa", "TPG / Vodafone", "Rolex Australia", "Electrolux", "Speedo", "Services Australia",
                 "Home Affairs"}
AU_ORG = re.compile("|".join(f"(?:{v[2]})" for n, v in _REG["orgs"].items() if n not in SHARED_ABROAD))
AU_ORG = re.compile(r"(?<![\w-])(?:" + AU_ORG.pattern + r")(?!\w)", re.I)


def household(name):
    """An organisation on our list that most households deal with (supermarkets, banks, big retailers...)."""
    for n, v in _REG["orgs"].items():
        if v[1] and re.search(r"(?<![\w-])(?:" + v[2] + r")(?!\w)", name or "", re.I):
            return True
    return False


def _is_au(text):
    """The headline or summary says it is Australian: a place, an Australian brand, an organisation on our list or the
    stock exchange. An Australian outlet alone is not enough: they also run overseas stories (see CLAUDE.md)."""
    return bool(incidents.AU.search(text) or incidents.SA.search(text) or incidents.AU_BRANDS.search(text)
                or incidents.ORGS.search(text) or AU_ORG.search(text) or re.search(r"\bASX\b", text))


def _family_match(name, domain, services):
    for s in services or []:
        low = s.lower()
        if low == (name or "").lower() or (domain and low.replace(" ", "") == domain.split(".")[0].lower()):
            return s
    return None


def parse_items(raw, limit=30):
    """RSS items with their summary (parse_rss drops it, and Cyber Daily's headlines often leave out "Australia")."""
    import xml.etree.ElementTree as ET
    out = []
    for item in list(ET.fromstring(raw).iter("item"))[:limit]:
        def t(tag):
            return (item.findtext(tag) or "").strip()
        desc = re.sub(r"<[^>]+>|&\w+;", " ", t("description"))
        out.append({"title": t("title"), "date": t("pubDate"), "link": t("link"), "desc": re.sub(r"\s+", " ", desc)[:400]})
    return out


class _Skip(Exception):
    pass


def now_minute():
    return datetime.now(timezone.utc).minute


def fetch():
    """Fetch the extra sources. Each one is optional: a failure is reported in errors, never raised."""
    out, errors = {"news": [], "ransomware": [], "hibp": None}, []
    for pub, url in FEEDS:
        try:
            for i in parse_items(http_get(url, timeout=20)):
                out["news"].append({"title": f"{i['title']} - {pub}", "date": i["date"], "link": i["link"],
                                    "pub": pub, "desc": i["desc"]})
        except Exception as e:  # noqa: BLE001
            errors.append(f"{pub}: {type(e).__name__}: {e}"[:160])
    try:
        if now_minute() >= 15:
            raise _Skip
        rows = json.loads(http_get(RANSOMWARE, timeout=25))
        out["ransomware"] = [{"victim": r.get("victim") or r.get("post_title") or r.get("domain"), "domain": r.get("domain"),
                              "group": r.get("group") or r.get("group_name"), "discovered": r.get("discovered"),
                              "sector": r.get("activity")} for r in (rows or [])[:60] if isinstance(r, dict)]
    except _Skip:
        out["ransomware"] = None  # not this check: polled once an hour (it rate-limits; 429 on 11 Dec 2026)
    except Exception as e:  # noqa: BLE001
        errors.append(f"ransomware.live: {type(e).__name__}: {e}"[:160])
    try:
        out["hibp"] = json.loads(http_get(HIBP, timeout=20))
    except Exception as e:  # noqa: BLE001
        errors.append(f"Have I Been Pwned: {type(e).__name__}: {e}"[:160])
    if not out["news"] and not out["ransomware"] and out["hibp"] is None:
        raise RuntimeError("; ".join(errors[:3]) or "no sources")
    out["errors"] = errors
    return out


def news_hacks(news, now):
    """Group fresh hack headlines by business. Returns {name: {name, heads, pubs, au, speaks, at}}."""
    rows, seen = [], set()
    for key in NEWS_KEYS:
        for it in (news or {}).get(key, {}).get("items", []):
            head, pub = _split(it)
            dt = _when(it.get("date"))
            if (not dt or now - dt > timedelta(hours=FRESH_H) or dt - now > timedelta(hours=1)
                    or not family.HACK.search(head) or family.OLD.search(head) or head.rstrip().endswith("?")):
                continue
            norm = re.sub(r"\W+", " ", head.lower()).strip()
            if norm in seen:
                continue
            seen.add(norm)
            rows.append({"head": head, "pub": pub, "at": dt, "link": it.get("link", ""), "desc": it.get("desc", ""),
                         "name": company(head)})
    names = {}
    for r in rows:
        if r["name"]:
            names[r["name"]] = names.get(r["name"], 0) + 1
    groups = {}
    for r in rows:
        # A headline naming a business already seen elsewhere joins it ("Wesfarmers (WES) Bunnings Cyber Incident
        # Update" belongs with "Bunnings").
        known = sorted((n for n in names if re.search(r"(?<!\w)" + re.escape(n) + r"(?!\w)", r["head"])),
                       key=lambda n: -names[n])
        name = known[0] if known else r["name"]
        if not name:
            continue
        g = groups.setdefault(name, {"name": name, "heads": [], "pubs": set(), "au": False, "foreign": False,
                                     "speaks": False, "at": r["at"]})
        g["heads"].append(r)
        g["pubs"].add(r["pub"].lower())
        g["au"] |= _is_au(r["head"]) or _is_au(r["desc"])
        g["foreign"] |= bool(FOREIGN.search(r["head"]))
        g["speaks"] |= bool(SPEAKS.search(r["head"]))
        g["live"] = g.get("live", False) or not incidents.AFTERMATH.search(r["head"])
        g["at"] = max(g["at"], r["at"])
    for g in groups.values():
        g["confirmed"] = len(g["pubs"]) >= 2 or g["speaks"]
        g["heads"].sort(key=lambda r: (not SPEAKS.search(r["head"]), -r["at"].timestamp()))
    return groups


def _triaged(text):
    """The incident triage pushes this company itself: a big brand under an essential-service target (tier 3+)."""
    return bool(incidents._orgs(text)) and incidents.classify(text)[0] >= 3


def active(now):
    until = CFG.get("until")
    return bool(CFG.get("enabled", True)) and (not until or now.astimezone(ADL).strftime("%Y-%m-%d") <= until)


def assess(fetched, news, state, now, first_run, services=None, scored=None, recent=None, asx_found=None):
    """Alerts for hacks at Australian businesses, and the public list for the board. Returns (alerts, board_list).
    recent: alerts already sent (latest.json recent_alerts), including the analysis's own, so a company the family
    was told about in the last 3 days is not told again.
    asx_found: cyber disclosures to the stock exchange (asx.fetch()["disclosures"])."""
    fetched = fetched or {}
    a = Alerts(state, now, first_run)
    private = Alerts(state, now, first_run)
    board = state.setdefault("au_hacks", {})
    day = now.astimezone(ADL).strftime("%Y-%m-%d")
    used = state.get("au_hacks_day", "").split("|")
    sent_today = int(used[1]) if len(used) == 2 and used[0] == day else 0
    cap, on = int(CFG.get("per_day", 3)), active(now)
    # Incidents the triage already pushed (Warning or Critical) cover their own companies.
    pushed_inc = " ".join(" ".join(h["title"] for h in s.get("headlines", [])) + " " + s.get("target", "")
                          for s in (scored or []) if s.get("severity") != "Info").lower()
    cutoff = iso(now - timedelta(days=3))
    _recent_orgs = incidents._orgs(" ".join(f"{r.get('title', '')} {r.get('message', '')}" for r in (recent or [])
                                            if (r.get("sent_at") or r.get("at") or "") >= cutoff))
    pushed_inc += " " + " ".join(f"{r.get('title', '')} {r.get('message', '')}" for r in (recent or [])
                                 if (r.get("sent_at") or r.get("at") or "") >= cutoff).lower()

    def note(name, kind, title, link, confirmed):
        k = name.lower()
        row = board.setdefault(k, {"name": name, "kind": kind, "first_seen": iso(now)})
        row.update({"title": title[:160], "link": link, "last_seen": iso(now),
                    "confirmed": bool(confirmed or row.get("confirmed"))})

    hour = now.astimezone(ADL).hour
    quiet = hour >= 22 or hour < 7  # a priority 3 note can wait for the morning (it is still fresh then)
    import forecast  # here, not at the top: forecast imports this module

    def push(name, title, message, again=False):
        """again: news of a further attack, so the 30 days in which the same organisation is not told twice is 7.
        Household names do not count toward the daily cap (user's choice, 1 Jan 2027): on 11 and 24 Dec 2026 the
        cap was used up early and later real hacks (David Jones) never reached phones."""
        nonlocal sent_today
        big = household(name)
        if not on or quiet or (sent_today >= cap and not big):
            return False
        name = forecast.canonical(name)
        if a.add(f"auhack-{re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')}", 24 * (7 if again else 30), title, message,
                 int(CFG.get("priority", 3)), "lock", category="cyber", confirmed=True):
            sent_today += 0 if first_run or big else 1
            return True
        return False

    # 0. The stock exchange: a listed company's own notice of a cyber incident (usually hours before the news)
    import asx
    for d in sorted(asx_found or [], key=lambda d: d["at"]):
        name = d["name"]
        note(name, "asx", asx.title(d), d.get("link", ""), True)
        k = name.lower()
        if quiet:
            continue
        if (_triaged(name) or not d.get("named") or incidents._orgs(name) & _recent_orgs
                or re.search(r"(?<!\w)" + re.escape(k) + r"(?!\w)", pushed_inc)
                or any(re.search(r"(?<!\w)" + re.escape(b.strip().lower()) + r"(?!\w)", pushed_inc)
                       for b in (d.get("brands") or "").split(",") if len(b.strip()) > 3)):
            continue  # the triage pushes it, no company name to show, or already told
        s = _family_match(name, None, services) or next(
            (m for b in (d.get("brands") or "").split(",") if (m := _family_match(b.strip(), None, services))), None)
        msg = (f"{asx.message(d)} If you have an account or shop there, ignore texts, emails or calls about it or about "
               "a refund, and log in only through its own app or website.")
        if s:
            private.add(f"breach-{family._hid(s)}", 24 * 7, f"Hack at {s}, which you use"[:90], msg[:400], 3, "lock",
                        category="cyber", confirmed=True)
            continue
        push(name, f"Hack at {name} (Australia)", msg[:400], again=True)

    # 1. News: confirmed hacks of named Australian businesses
    for g in sorted(news_hacks(news, now).values(), key=lambda g: g["at"]):
        top = g["heads"][0]
        if not g["au"] or g["foreign"]:
            continue
        note(g["name"], "news", top["head"], top["link"], g["confirmed"])
        if (not g["confirmed"] or not g.get("live", True) or not_a_new_hack(top["head"]) or _triaged(g["name"]) or _triaged(top["head"])
                or incidents._orgs(top["head"]) & _recent_orgs
                or re.search(r"(?<!\w)" + re.escape(g["name"].lower()) + r"(?!\w)", pushed_inc)
                or _family_match(g["name"], None, services)):
            continue  # unconfirmed, a big brand the triage pushes, already pushed, or the family's own list
        push(g["name"], f"Hack at {g['name']} (Australia)",
             f"{top['head'][:180]}. If you have an account or shop there, ignore texts, emails or calls about it or "
             "about a refund, and log in only through its own app or website.",
             again=bool(FURTHER.search(top["head"])))

    # 2. Ransomware gangs' own claims (Australia): board only, unless the family uses that business
    for r in fetched.get("ransomware") or []:
        dt = _when(r.get("discovered"))
        name = (r.get("victim") or "").strip()
        if not name or not dt or now - dt > timedelta(hours=FRESH_H):
            continue
        note(name, "ransomware claim", f"Ransomware gang {r.get('group') or '?'} claims it hacked {name}"
             + (f" ({r['sector']})" if r.get("sector") else ""), "", False)
        s = _family_match(name, r.get("domain"), services)
        if s:
            private.add(f"breach-{family._hid(s)}", 24 * 7, f"Hack claimed at {s}, which you use"[:90],
                        f"A ransomware gang says it stole data from {s}. The company has not confirmed it yet. Do not "
                        "click links in emails or texts about it, log in only through its own app or website, and "
                        "change that password if you use it anywhere else.", 3, "lock", category="cyber", confirmed=False)

    # 3. Have I Been Pwned: a newly added, verified breach of an Australian site
    h = fetched.get("hibp") or {}
    added = _when(h.get("AddedDate"))
    if h.get("Title") and added and now - added <= timedelta(hours=FRESH_H) and not h.get("IsFabricated") \
            and not h.get("IsSpamList"):
        domain = (h.get("Domain") or "").lower()
        au = domain.endswith(".au") or "Australia" in (h.get("Description") or "")
        count = f"{int(h.get('PwnCount') or 0):,} accounts" if h.get("PwnCount") else "accounts"
        msg = (f"Data from {count} at {h['Title']} is now circulating among criminals (listed by Have I Been Pwned). "
               "If you have an account there, change that password and be wary of messages about it.")
        s = _family_match(h["Title"], domain, services)
        if s:
            private.add(f"breach-{family._hid(s)}", 24 * 7, f"Hack reported at {s}, which you use"[:90], msg, 3, "lock",
                        category="cyber")
        if au:
            note(h["Title"], "breach list", f"{h['Title']}: {count} in leaked data (Have I Been Pwned)",
                 "https://haveibeenpwned.com/", True)
            if not s and not _triaged(h["Title"]) and h["Title"].lower() not in pushed_inc:
                push(h["Title"], f"Hack at {h['Title']} (Australia)", msg)

    for al in private.out:  # names a business the family uses: phones only, never the public log
        al["private"] = True
    state["au_hacks_day"] = f"{day}|{sent_today}"
    for k in [k for k, v in board.items() if v.get("last_seen", "") < iso(now - timedelta(days=7))]:
        board.pop(k)
    listing = sorted(board.values(), key=lambda v: v.get("last_seen", ""), reverse=True)[:25]
    return a.out + private.out, listing
