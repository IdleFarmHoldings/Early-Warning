"""First-hand sources: the providers' own status pages, and the UK maritime agency (UKMTO).

These report an outage or a ship attack before the news does (often 30-60 minutes for an outage, hours for
an attack at sea), and they are the people who actually know.

Status pages: Cloudflare (and any other Atlassian Statuspage in config), Google Cloud, AWS, Azure and Apple (Australia). Active
incidents are listed for the analysis, and a BIG one (the provider's own top severity) joins incident triage
as an official report, so it can push the usual one-off "outage worldwide" Warning without waiting for three
news outlets. Small incidents (one product, one region, degraded performance) stay on the board.

UKMTO: its site format has not been seen from here yet, so for now this only probes the pages and keeps a
short sample in data/probe/ for writing a proper parser. It never alerts.
"""
import json
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from common import CONFIG, DATA_ROOT, get_json, http_get, iso, now_utc

CFG = CONFIG.get("firsthand", {})

GCP = "https://status.cloud.google.com/incidents.json"
AWS = "https://status.aws.amazon.com/rss/all.rss"
AZURE = "https://azure.status.microsoft/en-us/status/feed/"
STATUSPAGES = CFG.get("statuspages", [{"name": "Cloudflare", "url": "https://www.cloudflarestatus.com"}])
# Apple's own system status for Australia (checked from GitHub's servers 9 Dec 2026: plain JSON, ~6 KB).
APPLE = CFG.get("apple_status", "https://www.apple.com/support/systemstatus/data/system_status_en_AU.js")
APPLE_PAGE = "https://www.apple.com/au/support/systemstatus/"
# Apple services the family leans on: an outage of any of these is BIG (Apple Pay = paying with the phone or watch).
APPLE_KEY = re.compile(r"Apple Pay|Wallet|Apple Account|Apple ID|iCloud|iMessage|FaceTime|App Store|Find My|Apple Card|"
                       r"Apple Cash|Sign In", re.I)
AU_REGIONS = re.compile(r"\b(ap-southeast-[24]|australia\w*|sydney|melbourne)\b", re.I)


def _dt(s):
    """ISO 8601 or RFC 822 date -> aware datetime, or None."""
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try:
            d = parsedate_to_datetime(s)
        except (TypeError, ValueError):
            return None
    return d if d and d.tzinfo else (d.replace(tzinfo=timezone.utc) if d else None)


def _inc(provider, title, big, started, url, where="", au=False):
    return {"provider": provider, "title": (title or "").strip()[:160], "big": bool(big),
            "started": iso(started) if started else None, "url": url or "", "where": where[:120], "au": bool(au)}


def parse_statuspage(data, name, base):
    """Atlassian Statuspage /api/v2/incidents/unresolved.json. BIG = impact 'critical'."""
    out = []
    for i in (data or {}).get("incidents") or []:
        if i.get("status") in ("resolved", "postmortem"):
            continue
        where = ", ".join(c.get("name", "") for c in (i.get("components") or [])[:4])
        text = f"{i.get('name', '')} {where}"
        out.append(_inc(name, i.get("name"), i.get("impact") == "critical", _dt(i.get("created_at")),
                        i.get("shortlink") or base, where, bool(AU_REGIONS.search(text))))
    return out


def parse_gcp(data, now):
    """Google Cloud incidents.json (newest first). Active = no 'end'. BIG = severity 'high' and wide
    (3+ products or 3+ locations, or a global location)."""
    out = []
    for i in data or []:
        begin = _dt(i.get("begin"))
        if begin and now - begin > timedelta(days=7):
            break
        if i.get("end"):
            continue
        prods = [p.get("title", "") for p in i.get("affected_products") or []]
        locs = [l.get("title") or l.get("id") or "" for l in i.get("currently_affected_locations") or []]
        wide = len(prods) >= 3 or len(locs) >= 3 or any("global" in l.lower() or "multi-region" in l.lower() for l in locs)
        uri = i.get("uri") or ""
        out.append(_inc("Google Cloud", f"Google Cloud: {i.get('external_desc', '')}", i.get("severity") == "high" and wide,
                        begin, uri if uri.startswith("http") else f"https://status.cloud.google.com/{uri.lstrip('/')}",
                        ", ".join(locs[:4]), any(AU_REGIONS.search(l) for l in locs)))
    return out


AWS_PREFIX = re.compile(r"^\s*(Service disruption|Service impact|Informational message|Service is operating normally|"
                        r"Performance issues?)\s*:\s*", re.I)
RESOLVED = re.compile(r"\[RESOLVED\]|operating normally", re.I)


def parse_aws(raw, now, hours=6):
    """AWS public RSS: one item per update. An event is active if its newest update in the last few hours is not
    '[RESOLVED]'. BIG = 'Service disruption' / 'Service impact'."""
    root = ET.fromstring(raw)
    latest = {}
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        d = _dt(it.findtext("pubDate"))
        if not d or now - d > timedelta(hours=hours):
            continue
        guid = it.findtext("guid") or it.findtext("link") or title
        m = re.search(r"#([a-z0-9-]+?)_\d+", guid)  # e.g. ...#ec2-us-east-1_1700000000
        body = AWS_PREFIX.sub("", RESOLVED.sub("", title)).strip(" :")
        key = m.group(1) if m else body.lower()
        if key not in latest or d > latest[key][0]:
            latest[key] = (d, title, guid, m.group(1) if m else "")
    out = []
    for d, title, guid, where in latest.values():
        if RESOLVED.search(title):
            continue
        big = bool(re.match(r"\s*Service (disruption|impact)", title, re.I))
        out.append(_inc("AWS", f"AWS: {AWS_PREFIX.sub('', title)}", big, d, guid if guid.startswith("http") else
                        "https://health.aws.amazon.com/health/status", where, bool(AU_REGIONS.search(f"{where} {title}"))))
    return out


def parse_azure(raw, now, hours=6):
    """Azure status RSS lists only broad-impact incidents, so a recent unresolved one is BIG."""
    out = []
    root = ET.fromstring(raw)
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        d = _dt(it.findtext("pubDate"))
        if not title or not d or now - d > timedelta(hours=hours):
            continue
        done = bool(re.search(r"\b(mitigated|resolved)\b", title, re.I))
        desc = it.findtext("description") or ""
        out.append(_inc("Azure", f"Microsoft Azure: {title}", not done, d, it.findtext("link") or AZURE, "",
                        bool(AU_REGIONS.search(f"{title} {desc[:500]}"))))
    return out


def parse_apple(raw):
    """Apple system status (one region). Events are listed under every service they touch and share a messageId.
    Active = eventStatus 'ongoing'. BIG = an 'Outage' touching a key service (Apple Pay, Apple Account, iCloud,
    iMessage, App Store...) or 3+ services. Issues, slow performance and maintenance stay small. The page is the
    Australian one, so every incident counts as reaching Australia."""
    txt = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    txt = txt.replace("\u00a0", " ")
    start, end = txt.find("{"), txt.rfind("}")  # older pages wrapped the JSON in jsonCallback(...)
    data = json.loads(txt[start:end + 1]) if start >= 0 else None
    if not isinstance(data, dict) or not isinstance(data.get("services"), list):
        raise ValueError("Apple status data has no services list")  # a format change must show up as an error
    events = {}
    for svc in data["services"]:
        for ev in svc.get("events") or []:
            if str(ev.get("eventStatus", "")).lower() != "ongoing":
                continue
            e = events.setdefault(ev.get("messageId") or ev.get("message") or svc.get("serviceName"),
                                  {"type": ev.get("statusType") or "", "message": ev.get("message") or "",
                                   "start": ev.get("epochStartDate"), "services": []})
            names = [svc.get("serviceName") or ""] + list(ev.get("affectedServices") or [])
            names = [" ".join(str(n).replace("\u00a0", " ").split()) for n in names if n]
            e["services"] += [n for n in names if n and n not in e["services"]]
    out = []
    for e in events.values():
        svcs = list(dict.fromkeys(e["services"]))
        outage = e["type"].lower() == "outage"
        big = outage and (any(APPLE_KEY.search(n) for n in svcs) or len(svcs) >= 3)
        names = ", ".join(svcs[:3]) + (f" and {len(svcs) - 3} more" if len(svcs) > 3 else "")
        try:
            started = datetime.fromtimestamp(int(e["start"]) / 1000, tz=timezone.utc)
        except (TypeError, ValueError, OverflowError, OSError):
            started = None
        kind = "outage" if outage else (e["type"] or "issue").lower()
        out.append(_inc("Apple", f"Apple {kind}: {names}. {e['message']}", big, started, APPLE_PAGE, names, True))
    return out


def fetch_status():
    """Active incidents on the providers' own status pages. Each page fails on its own."""
    now = now_utc()
    plan = {
        "Google Cloud": lambda: parse_gcp(get_json(GCP, timeout=30), now),
        "AWS": lambda: parse_aws(http_get(AWS, timeout=30), now),
        "Azure": lambda: parse_azure(http_get(AZURE, timeout=30), now),
        "Apple": lambda: parse_apple(http_get(APPLE, timeout=30)),
        **{p["name"]: (lambda p=p: parse_statuspage(get_json(p["url"].rstrip("/") + "/api/v2/incidents/unresolved.json",
                                                              timeout=20), p["name"], p["url"]))
           for p in STATUSPAGES},
    }
    active, ok, errors = [], [], []
    for name, fn in plan.items():
        try:
            active += fn()
            ok.append(name)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name}: {type(e).__name__}: {e}"[:160])
    if not ok:
        raise RuntimeError("; ".join(errors[:3]))
    active.sort(key=lambda i: (not i["big"], not i["au"], i["provider"]))
    return {"checked": ok, "active": active, "errors": errors}


# ---------- UKMTO (probe only, until its format is known) ----------

UKMTO_PAGES = CFG.get("ukmto_probe", ["https://www.ukmto.org/recent-incidents", "https://www.ukmto.org/"])
PROBE_DIR = DATA_ROOT / "data" / "probe"


def fetch_ukmto():
    """Fetch the UKMTO pages and keep a sample (first 200 KB, refreshed every 6 h) so a parser can be written.
    Also lists any feed or API links the HTML mentions. Never alerts."""
    pages, errors = [], []
    for i, url in enumerate(UKMTO_PAGES):
        if i:
            time.sleep(1)
        try:
            raw = http_get(url, timeout=25, accept="text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8")
        except Exception as e:  # noqa: BLE001
            errors.append(f"{url}: {type(e).__name__}: {e}"[:160])
            continue
        text = raw.decode("utf-8", "replace")
        hints = sorted(set(re.findall(r"""["'(]((?:https?://[^"' )]*ukmto[^"' )]*|/)[^"' )]*(?:api|rss|feed|json|incident)[^"' )]*)""",
                                      text, re.I)))[:30]
        slug = re.sub(r"\W+", "_", url.split("//", 1)[-1]).strip("_")[:60]
        path = PROBE_DIR / f"ukmto_{slug}.html"
        try:
            if not path.exists() or time.time() - path.stat().st_mtime > 6 * 3600:
                PROBE_DIR.mkdir(parents=True, exist_ok=True)
                path.write_text(text[:200_000])
        except OSError as e:
            errors.append(f"save {path.name}: {e}"[:160])
        pages.append({"url": url, "bytes": len(raw), "has_next_data": "__NEXT_DATA__" in text,
                      "incident_words": len(re.findall(r"\b(incident|attack|vessel|master reports)\b", text, re.I)),
                      "links": hints, "sample": f"data/probe/{path.name}"})
    if not pages:
        raise RuntimeError("; ".join(errors[:3]))
    return {"probe": True, "pages": pages, "errors": errors}
