"""The WA family's local checks: emergencies, fire danger, weather, fuel and local news near their home in WA.

Everything here goes to the WA family's own phone channel ("wa", NTFY_WA secret) and page (wa.html), never to the
SA channels. Home comes from the EW_WA_HOME secret (see common.py); without it these checks are off.

Sources (all public, no key):
  - Emergency WA (DFES) JSON feeds: warnings, incidents, fire danger ratings, total fire bans (api.emergency.wa.gov.au)
  - Bureau of Meteorology WA warnings (CAP files on BoM's public FTP, IDW*.cap.xml)
  - Open-Meteo forecast for the next few days (rounded to ~10 km before it is sent)
  - FuelWatch WA prices for the family's suburb
  - Google News searches for local hospital, power, water, road and emergency news (page and board only, never pushed)

fetch() does the network work; everything else is pure so it can be tested offline.
"""
import json
import re
import urllib.parse
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

from common import CONFIG, get_json, http_get, iso, load_json
from localsa import distance_band, km_between, parse_bom_cap, worst

WC = CONFIG["wa"]
PERTH = ZoneInfo("Australia/Perth")
API = "https://api.emergency.wa.gov.au/v1/"
FEEDS = {"warnings": API + "warnings", "incidents": API + "incidents", "fire_danger": API + "fire-danger-ratings",
         "fire_bans": API + "total-fire-bans"}
FUELWATCH = "https://www.fuelwatch.wa.gov.au/fuelwatch/fuelWatchRSS?Product=1&Suburb={suburb}"
GNEWS = "https://news.google.com/rss/search?q={q}+when:2d&hl=en-AU&gl=AU&ceid=AU:en"
LEVELS = ("Emergency Warning", "Watch and Act", "Advice")
FIRE = r"fire|burn|smoke"
VEGETATION = r"bush|grass|scrub|vegetation|crop|stubble|tree"
SKIP_INCIDENT = r"burn ?off|prescribed|planned|road crash|vehicle|traffic|false alarm|alarm"
STRUCTURE = r"structure|building|house|residential|hazmat|hazardous|chemical|gas leak|radioactive|explosion"


def home():
    h = WC.get("home")
    return (h["lat"], h["lon"]) if h else None


def ready():
    return home() is not None


# ---------- Geometry ----------
def _points(item):
    """(lat, lon) points of a DFES warning or incident: its location plus its map shapes."""
    pts = []
    loc = item.get("location") or {}
    try:
        pts.append((float(loc["latitude"]), float(loc["longitude"])))
    except (KeyError, TypeError, ValueError):
        pass
    polys = []
    for f in ((item.get("geo-source") or {}).get("features") or []):
        g = f.get("geometry") or {}
        c = g.get("coordinates")
        try:
            if g.get("type") == "Point":
                pts.append((float(c[1]), float(c[0])))
            elif g.get("type") == "Polygon":
                ring = [(float(p[1]), float(p[0])) for p in c[0]]
                polys.append(ring)
                pts += ring
            elif g.get("type") == "MultiPolygon":
                for poly in c:
                    ring = [(float(p[1]), float(p[0])) for p in poly[0]]
                    polys.append(ring)
                    pts += ring
        except (TypeError, ValueError, IndexError):
            continue
    return pts, polys


def _inside(pt, ring):
    """Ray casting: is (lat, lon) inside the polygon ring?"""
    y, x = pt
    hit = False
    for (y1, x1), (y2, x2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / ((y2 - y1) or 1e-12) + x1:
            hit = not hit
    return hit


def distance_km(item, h):
    """How far home is from a warning or incident: 0 if home is inside its warning area, else the nearest point."""
    pts, polys = _points(item)
    if any(_inside(h, r) for r in polys):
        return 0.0
    return min((km_between(h, p) for p in pts), default=None)


def map_point(item):
    loc = item.get("location") or {}
    try:
        return {"lat": round(float(loc["latitude"]), 5), "lon": round(float(loc["longitude"]), 5)}
    except (KeyError, TypeError, ValueError):
        pts, _ = _points(item)
        return {"lat": round(pts[0][0], 5), "lon": round(pts[0][1], 5)} if pts else None


def _names_home(item):
    """Does a warning name the family's town or one of their places (from the secret) among its suburbs?
    Council areas are NOT used: outback councils are huge (a fire 400 km away can be in the family's council area,
    which sent a wrong "near home" note on 11 Dec 2026). Council areas only match total fire bans."""
    names = {s.upper() for s in (item.get("suburbs") or []) if isinstance(s, str)}
    mine = {s.upper() for s in [WC.get("town") or ""] + (WC.get("places") or []) if s}
    return bool(names & mine)


# ---------- DFES warnings and incidents ----------
def level_of(warning_type):
    t = warning_type or ""
    return next((lv for lv in LEVELS if lv.lower() in t.lower()), "Other")


def hazard_of(warning_type):
    """'Bushfire Watch and Act' -> 'Bushfire'; 'Heatwave Advice' -> 'Heatwave'."""
    t = warning_type or ""
    for lv in LEVELS:
        t = re.sub(re.escape(lv), "", t, flags=re.I)
    return t.strip() or "Emergency"


def summarise_warnings(raw, h):
    out = []
    for w in (raw or {}).get("warnings") or []:
        km = distance_km(w, h)
        out.append({"id": str(w.get("id") or ""), "type": w.get("warning-type") or w.get("name") or "",
                    "level": level_of(w.get("warning-type") or w.get("name")),
                    "hazard": hazard_of(w.get("warning-type") or w.get("name")),
                    "headline": (w.get("headline") or "").strip()[:200],
                    "action": (w.get("action-statement") or "").strip(),
                    "named": _names_home(w), "km": None if km is None else round(km, 1), "map": map_point(w),
                    "updated": w.get("updatedAt") or w.get("published-date-time") or ""})
    return out


def summarise_incidents(raw, h):
    out = []
    for i in (raw or {}).get("incidents") or []:
        km = distance_km(i, h)
        loc = i.get("location") or {}
        sub = ", ".join(s.title() for s in (i.get("suburbs") or [])[:2] if isinstance(s, str))
        mag = i.get("earthquake-magnitude")
        out.append({"id": str(i.get("id") or i.get("cad-id") or ""), "type": i.get("incident-type") or i.get("name") or "",
                    "status": i.get("incident-status") or "", "where": sub or (loc.get("value") or "").title(),
                    "km": None if km is None else round(km, 1), "map": map_point(i),
                    "magnitude": round(float(mag), 1) if isinstance(mag, (int, float, str)) and re.match(r"^\d+(\.\d+)?$", str(mag)) else None,
                    "updated": i.get("updatedAt") or i.get("updated-date-time") or ""})
    return out


# ---------- Fire danger and total fire bans ----------
def parse_fire_danger(raw, districts):
    """{district: {"today": rating, "tomorrow": rating}} for the family's fire weather districts."""
    out = {}
    for d in (raw or {}).get("fireDangerRatings") or []:
        name = d.get("description") or ""
        if name not in districts:
            continue
        fc = d.get("forecasts") or {}
        day = lambda k: ((fc.get(k) or {}).get("fireDanger") or "No Rating").strip()
        out[name] = {"today": day("0"), "tomorrow": day("1")}
    return out


def parse_fire_bans(raw, districts, lgas):
    """Total fire bans that cover the family: DFES lists bans by council area or district; the exact layout is not
    documented, so match the family's districts and council areas anywhere in each ban's text."""
    want = [w.upper() for w in list(districts) + list(lgas) if w]
    out = []
    for b in (raw or {}).get("totalFireBans") or []:
        text = json.dumps(b).upper()
        if any(w in text for w in want):
            out.append({"title": str(b.get("title") or b.get("headline") or b.get("name") or "Total fire ban")[:160],
                        "date": str(b.get("date") or b.get("banDate") or b.get("startDate") or b.get("published-date-time") or "")})
    return out


# ---------- Bureau, fuel, outlook, news ----------
def bom_for_home(warnings, districts):
    """Severe Bureau WA warnings that name the family's forecast district, or statewide ones with no district named."""
    mine = re.compile("|".join(re.escape(d) for d in districts), re.I) if districts else None
    other = re.compile(r"Kimberley|Pilbara|Gascoyne|Kununurra|Broome|Exmouth|Carnarvon|Perth|Metropolitan|South West|"
                       r"Great Southern|Lower West|Central West|Central Wheat Belt|South Coastal|South East Coastal|"
                       r"Eucla|coastal waters|\bwaters\b|Coast\b|Islands?", re.I)
    out = []
    for w in warnings or []:
        t = w.get("title") or ""
        if re.search(r"^cancellation|sheep graziers|marine|surf", t, re.I):
            continue
        if mine and mine.search(t) or not other.search(t):
            out.append(w)
    return out


def parse_fuel(raw):
    """FuelWatch RSS -> {"cheapest": cents, "average": cents, "stations": n, "where": "brand, suburb"}."""
    import xml.etree.ElementTree as ET
    rows = []
    for it in ET.fromstring(raw).iter("item"):
        try:
            rows.append((float(it.findtext("price")), f"{it.findtext('brand') or ''}, {(it.findtext('location') or '').title()}"))
        except (TypeError, ValueError):
            continue
    if not rows:
        return None
    rows.sort()
    return {"cheapest": rows[0][0], "average": round(sum(p for p, _ in rows) / len(rows), 1), "stations": len(rows),
            "where": rows[0][1].strip(", ")}


def news_terms():
    """Search term for local news: the family's town only. Nearby place names can be common words or towns elsewhere
    ("Boulder" brought in Colorado crime stories on 11 Dec 2026)."""
    t = WC.get("town")
    return f'"{t}"' if t else ""


def local_story(title):
    """Keep a news item only if its headline or outlet names the family's town or region."""
    t = WC.get("town")
    words = [re.escape(w) for w in ([t] if t else []) + WC.get("news_region", [])]
    return bool(words) and bool(re.search(r"\b(" + "|".join(words) + r")\b", title or "", re.I))


def fresh_news(items, now, hours):
    out = []
    for it in items or []:
        if not local_story(it.get("title")):
            continue
        try:
            if now - parsedate_to_datetime(it.get("date") or "") > timedelta(hours=hours):
                continue
        except (TypeError, ValueError):
            pass
        out.append({"title": (it.get("title") or "")[:160], "link": it.get("link") or "", "date": it.get("date") or ""})
    return out[:5]


def fetch_outlook(h):
    lat, lon = round(h[0], 1), round(h[1], 1)
    d = get_json("https://api.open-meteo.com/v1/forecast?"
                 f"latitude={lat}&longitude={lon}&daily=temperature_2m_max,temperature_2m_min,wind_gusts_10m_max,precipitation_sum"
                 "&forecast_days=4&timezone=Australia%2FPerth", timeout=20)
    from home import parse_daily
    return parse_daily(d)


def fetch_bom():
    """Active Bureau warnings for WA: the CAP files (IDW*.cap.xml) on BoM's public FTP, skipping expired ones."""
    import ftplib
    import io
    out = []
    with ftplib.FTP("ftp.bom.gov.au", timeout=30) as f:
        f.login()
        f.cwd("/anon/gen/fwo")
        for n in sorted(n for n in f.nlst() if re.match(r"^IDW\d+\.cap\.xml$", n))[:25]:
            buf = io.BytesIO()
            f.retrbinary(f"RETR {n}", buf.write)
            for w in parse_bom_cap(buf.getvalue()):
                if not w["expires"] or w["expires"] > datetime.now(timezone.utc).isoformat():
                    out.append(w)
    return out


def fetch(now):
    """Read every WA source. Returns (raw parts, {source: error}); one failing source never stops the others."""
    raw, errors = {}, {}

    def part(name, fn):
        try:
            raw[name] = fn()
        except Exception as e:  # noqa: BLE001
            errors[name] = f"{type(e).__name__}: {e}"[:200]

    for name, url in FEEDS.items():
        part(name, lambda url=url: get_json(url, timeout=25))
    part("bom", fetch_bom)
    part("outlook", lambda: fetch_outlook(home()))
    if WC.get("fuel_suburb"):
        part("fuel", lambda: parse_fuel(http_get(FUELWATCH.format(suburb=urllib.parse.quote(WC["fuel_suburb"])), timeout=25)))
    terms = news_terms()
    if terms:
        from sources import parse_rss
        news = {}
        for topic, q in (WC.get("news") or {}).items():
            try:
                news[topic] = parse_rss(http_get(GNEWS.format(q=urllib.parse.quote(q.format(terms=terms))), timeout=20), limit=10)
            except Exception as e:  # noqa: BLE001
                errors[f"news_{topic}"] = f"{type(e).__name__}: {e}"[:200]
        raw["news"] = news
    return raw, errors


# ---------- Summary for wa.json and the alerts ----------
def summarise(raw, errors, now):
    """The public summary written to data/wa.json. Distances are rough bands only, never exact km (they could reveal
    where home is), and the family's town is never written here."""
    h = home()
    warns = summarise_warnings(raw.get("warnings"), h) if "warnings" in raw else []
    incs = summarise_incidents(raw.get("incidents"), h) if "incidents" in raw else []
    near_w = sorted([w for w in warns if w["named"] or (w["km"] is not None and w["km"] < WC["watch_act_radius_km"])],
                    key=lambda w: (LEVELS.index(w["level"]) if w["level"] in LEVELS else 9, w["km"] or 0))
    quake = lambda i: re.search(r"earthquake", i["type"], re.I)
    near_i = sorted([i for i in incs if i["km"] is not None and not re.search(SKIP_INCIDENT, i["type"], re.I)
                     and i["km"] < (WC["quake_radius_km"] if quake(i) else WC["nearby_radius_km"])], key=lambda i: i["km"])
    fd = parse_fire_danger(raw.get("fire_danger"), WC["fire_districts"]) if "fire_danger" in raw else {}
    news = {t: fresh_news(items, now, WC.get("news_hours", 48)) for t, items in (raw.get("news") or {}).items()}
    pub = lambda d: {k: v for k, v in d.items() if k != "km"}
    return {
        "generated_at": iso(now),
        "feeds_ok": {k: k in raw for k in list(FEEDS) + ["bom", "outlook"]},
        "errors": errors,
        "warnings_near": [{**pub(w), "dist": "home area" if w["km"] == 0 else distance_band(w["km"])} for w in near_w][:10],
        "warnings_state": len(warns),
        "incidents_near": [{**pub(i), "dist": distance_band(i["km"])} for i in near_i][:10],
        "fire_danger": fd,
        "worst_fire_danger": {d: worst([v["today"], v["tomorrow"]]) for d, v in fd.items()},
        "fire_bans": parse_fire_bans(raw.get("fire_bans"), WC["fire_districts"], WC.get("lgas") or []) if "fire_bans" in raw else [],
        "bom": [w["title"] for w in bom_for_home(raw.get("bom"), WC["bom_districts"])][:6],
        "outlook": (raw.get("outlook") or [])[:3],
        "fuel": raw.get("fuel"),
        "news": news,
        # kept in memory only for the alerts (exact distances), dropped before saving
        "_warnings": near_w, "_incidents": near_i,
    }


def alerts(sm, state, now, first_run):
    """Phone alerts for the WA channel only."""
    cd = state.setdefault("cooldown", {})
    out = []
    today = now.astimezone(PERTH).strftime("%Y-%m-%d")

    def add(key, hours, title, message, priority, tag, place=None, category="nature"):
        key = "wa-" + key
        last = cd.get(key)
        if last and now - datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) < timedelta(hours=hours):
            return
        cd[key] = iso(now)
        if not first_run:
            out.append({"key": key, "channels": ["wa"], "category": category, "title": title[:90], "message": message[:390],
                        "priority": priority, "confirmed": True, "tags": [tag], "region": "wa",
                        **({"map": place} if place else {})})

    slug = lambda s: "".join(ch for ch in (s or "").lower() if ch.isalnum())[:50]
    where = lambda km: " in your area" if km == 0 else f", {distance_band(km)} from home" if km is not None else " near home"
    for w in sm.get("_warnings") or []:
        km, lv, hz = w["km"], w["level"], w["hazard"]
        close = w["named"] or (km is not None and km < WC["nearby_radius_km"])
        heat = re.search(r"heat", hz, re.I)
        if lv == "Emergency Warning":
            add(f"ew-{w['id'] or slug(w['headline'])}", 12, f"DFES Emergency Warning: {hz}"[:90],
                f"{hz} Emergency Warning for {w['headline'].title()}{where(km)}. {w['action'] or 'Act now'}. "
                "Check emergency.wa.gov.au and ABC Radio Goldfields now, and follow DFES advice.", 5, "fire" if re.search(FIRE + "|bush", hz, re.I) else "rotating_light", w["map"])
        elif lv == "Watch and Act":  # every Watch and Act in the list is within watch_act_radius_km or names home
            add(f"wa-{w['id'] or slug(w['headline'])}", 12, f"DFES Watch and Act: {hz}" + (" near home" if close and not heat else ""),
                f"{hz} Watch and Act for {w['headline'].title()}{where(km)}. {w['action'] or 'Prepare to act'}. "
                "Check emergency.wa.gov.au and be ready to act on your plan.", 5 if close and not heat else 4, "warning", w["map"])
        elif lv == "Advice" and heat and (w["named"] or (km is not None and km < WC["heat_radius_km"])):
            add(f"heat-{w['id'] or slug(w['headline'])}", 24, "Heatwave advice for your area",
                f"DFES heatwave advice{where(km)}. Drink plenty of water, stay cool in the hottest part of the day, and check "
                "on older relatives and neighbours.", 3, "sunny", w["map"])
        elif lv == "Advice" and (w["named"] or (km is not None and km < WC["advice_radius_km"])):
            add(f"adv-{w['id'] or slug(w['headline'])}", 24, f"DFES advice: {hz}{' near home' if close else ''}"[:90],
                f"{hz} advice for {w['headline'].title()}{where(km)}. There is no threat to lives or homes right now. "
                "Stay informed at emergency.wa.gov.au.", 3, "information_source", w["map"])
    for i in sm.get("_incidents") or []:
        km, t = i["km"], i["type"]
        if re.search(r"earthquake", t, re.I):
            if (i.get("magnitude") or 0) >= WC["quake_min_mag"] and km < WC["quake_radius_km"]:
                add(f"quake-{i['id'] or slug(i['where'])}", 24, f"Earthquake near home (magnitude {i['magnitude']})",
                    f"A magnitude {i['magnitude']} earthquake was recorded{where(km)}. Check your home for cracks, gas smells "
                    "or damage, and expect aftershocks.", 4, "house", i["map"])
            continue
        if km >= WC["notify_radius_km"] or not (re.search(FIRE, t, re.I) or re.search(STRUCTURE, t, re.I)):
            continue
        add(f"inc-{i['id'] or slug(i['where'] + t)}", 24, f"DFES: {t} at {i['where'] or 'near home'}"[:90],
            f"DFES is responding to a {t.lower()} at {i['where'] or 'a place near home'}{where(km)}. No warning has been issued. "
            "If you're nearby, check emergency.wa.gov.au and watch for smoke.",
            4 if re.search(STRUCTURE, t, re.I) else 3, "fire_engine", i["map"])
    for d, days in (sm.get("fire_danger") or {}).items():
        for when, r in (("today", days["today"]), ("tomorrow", days["tomorrow"])):
            if r in WC["fdr_alert"]:
                add(f"fdr-{slug(d)}-{today}-{when}-{r}", 20, f"{r} fire danger {when}: {d}",
                    f"{r} fire danger {when} in the {d} district. Review your bushfire plan, avoid travel through bush, and "
                    "keep phones charged. Check emergency.wa.gov.au for total fire bans.", 4, "fire")
    for b in sm.get("fire_bans") or []:
        add(f"tfb-{slug(b['title'] + b['date'])}", 20, "Total fire ban in your area",
            f"{b['title']}. No fires in the open and no hot work outdoors. Check emergency.wa.gov.au for the details.", 3, "fire")
    for t in sm.get("bom") or []:
        if re.search(r"severe|heatwave|extreme heat|flood warning|damaging winds|fire weather|destructive|cyclone", t, re.I):
            add(f"bom-{slug(t)}", 18, "Bureau warning for your area",
                f"{t}. Check bom.gov.au/wa/warnings for the detail and timing, and secure anything loose outside.", 4,
                "cloud_with_lightning")
    return out


FEED_DOWN_AFTER = timedelta(minutes=60)


def feed_notes(sm, state, now, first_run):
    """Tell the WA family (once) when the DFES warnings feed has been unreadable for an hour, and when it is back,
    so silence is never mistaken for safety."""
    ok = bool((sm.get("feeds_ok") or {}).get("warnings"))
    rec = state.setdefault("feed_down", {}).get("wa-dfes")
    out = []
    note = lambda title, msg, tag: out.append({"key": "wa-feed", "channels": ["wa"], "category": "wa-system", "title": title,
                                                "message": msg, "priority": 2, "confirmed": True, "tags": [tag]}) if not first_run else None
    if ok:
        if rec and rec.get("alerted"):
            note("System check: DFES warnings working again", "Early Warning can read DFES warnings again. "
                 "Fire and emergency alerts are back to normal.", "white_check_mark")
        state["feed_down"].pop("wa-dfes", None)
    else:
        rec = state["feed_down"].setdefault("wa-dfes", {"since": iso(now)})
        since = datetime.strptime(rec["since"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if not rec.get("alerted") and now - since >= FEED_DOWN_AFTER:
            rec["alerted"] = True
            note("System check: DFES warnings not readable", "Early Warning cannot read DFES warnings right now, so fire "
                 "and emergency alerts may not arrive. Check emergency.wa.gov.au or the Emergency WA app until it is back.",
                 "warning")
    return out


def run(state, now, first_run, health):
    """Fetch, summarise and alert. Returns (alerts, public summary or None when the WA home is not set)."""
    if not ready():
        health["wa_local"] = {"ok": True, "note": "off: EW_WA_HOME secret not set"}
        return [], None
    raw, errors = fetch(now)
    sm = summarise(raw, errors, now)
    # Google News sometimes refuses a search (HTTP 429): keep that topic's last good headlines rather than show "nothing"
    prev = load_json("data/wa.json", {}).get("news") or {}
    for topic in WC.get("news") or {}:
        if f"news_{topic}" in errors and prev.get(topic):
            sm["news"][topic] = fresh_news(prev[topic], now, WC.get("news_hours", 48))
    health["wa_local"] = {"ok": "warnings" in raw, **({"partial_errors": list(errors.items())[:5]} if errors else {})}
    out = alerts(sm, state, now, first_run) + feed_notes(sm, state, now, first_run)
    return out, {k: v for k, v in sm.items() if not k.startswith("_")}
