"""Local South Australian hazards: CFS bushfire incidents and warnings, fire danger ratings and total fire bans,
Bureau of Meteorology warnings, and AEMO 'lack of reserve' (grid supply) notices for the SA region.
Feed layouts are not all documented, so parsing is defensive and a raw sample is kept for checking."""
import json
import re
import xml.etree.ElementTree as ET

from common import CONFIG, http_get

# The old JSON file has answered "File currently unavailable" since at least 25 Nov 2026. The CFS map service
# (ArcGIS, fed from the same CRIIMSON system) answers but was empty on 29 Nov while the CAP feed listed 5 incidents,
# so an empty map is not trusted: if neither gives incidents, the fire count falls back to the CAP warnings feed.
CFS_INCIDENTS_MAP = ("https://cfs.geohub.sa.gov.au/server/rest/services/CFS_Incident_Read/CFS_Incidents/MapServer/0/query"
                     "?where=1%3D1&outFields=*&returnGeometry=false&f=json")
CFS_INCIDENTS = "https://data.eso.sa.gov.au/prod/cfs/criimson/cfs_current_incidents.json"
CFS_CAP = "https://data.eso.sa.gov.au/feeds/prod/cap-au.xml"
CFS_FDR = "https://data.eso.sa.gov.au/prod/cfs/criimson/fireDangerRating.xml"
BOM_SA = "ftp://ftp.bom.gov.au/anon/gen/fwo/IDZ00057.warnings_sa.xml"  # BoM's public FTP is meant for automated access
NEMWEB_NOTICES = "https://nemweb.com.au/Reports/Current/Market_Notice/"

LEVELS = ["Emergency Warning", "Watch and Act", "Advice"]
RATINGS = ["Catastrophic", "Extreme", "High", "Moderate", "No Rating"]


def _local(tag):
    return tag.rsplit("}", 1)[-1].lower()


def _texts(el):
    return {_local(c.tag): (c.text or "").strip() for c in el.iter() if (c.text or "").strip()}


def _level(text):
    t = (text or "").lower()
    for lv in LEVELS:
        if lv.lower() in t:
            return lv
    return None


# ---------- CFS incidents (JSON) ----------
def parse_cfs_incidents(data):
    if isinstance(data, dict) and isinstance(data.get("features"), list):  # ArcGIS map service
        rows = [f.get("attributes") or {} for f in data["features"] if isinstance(f, dict)]
    else:
        rows = data if isinstance(data, list) else next((v for v in (data or {}).values() if isinstance(v, list)), [])
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        flat = " ".join(str(v) for v in r.values() if isinstance(v, (str, int, float)))
        kind = next((str(r[k]) for k in r if k.lower() in ("type", "incident_type", "incidenttype", "incident_name", "event")), "")
        name = next((str(r[k]) for k in r if k.lower() in ("location_name", "location", "name", "title", "suburb")), "")
        status = next((str(r[k]) for k in r if k.lower() in ("status", "incident_status")), "")
        out.append({"type": kind, "where": name, "status": status, "level": _level(flat),
                    "fire": bool(re.search(r"fire|burn|smoke", kind + " " + flat, re.I))})
    return out


def read_cfs_incidents(samples):
    """CFS current incidents: the map service first, the old JSON file as a fallback."""
    errs = []
    for url in (CFS_INCIDENTS_MAP, CFS_INCIDENTS):
        try:
            raw = http_get(url, timeout=30)
            samples["cfs_incidents"] = raw[:1500].decode("utf-8", "replace")
            if raw.lstrip()[:1] not in (b"{", b"["):
                said = re.sub(r"<[^>]+>|\s+", " ", raw[:400].decode("utf-8", "replace")).strip()
                raise ValueError(f"not JSON (feed says: {said[:80]})")
            data = json.loads(raw)
            if isinstance(data, dict) and data.get("error"):
                raise ValueError(f"map service error: {str(data['error'])[:80]}")
            rows = parse_cfs_incidents(data)
            if not rows and url == CFS_INCIDENTS_MAP:
                raise ValueError("map service is empty (not trusted, see note above)")
            return rows
        except Exception as e:  # noqa: BLE001
            errs.append(f"{url.split('/')[2]}: {type(e).__name__}: {e}"[:150])
    raise RuntimeError("; ".join(errs))


# ---------- CFS warnings (CAP-AU) ----------
def _point(el):
    """(lat, lon) from a CAP <circle> "lat,lon radius", <polygon> "lat,lon lat,lon ..." or GeoRSS <point> "lat lon"."""
    for c in el.iter():
        name, txt = _local(c.tag), (c.text or "").strip()
        if not txt:
            continue
        try:
            if name == "circle":
                lat, lon = txt.split()[0].split(",")[:2]
                return float(lat), float(lon)
            if name == "polygon":
                pts = [tuple(map(float, p.split(",")[:2])) for p in txt.split() if "," in p]
                if pts:
                    return sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
            if name == "point":
                lat, lon = txt.replace(",", " ").split()[:2]
                return float(lat), float(lon)
        except ValueError:
            continue
    return None


def km_between(a, b):
    """Great-circle distance in km between two (lat, lon) points."""
    import math
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def parse_cap(raw):
    """CFS CAP-AU feed -> one row per incident/warning, with its incident id and location when given."""
    root = ET.fromstring(raw)
    out = []
    holders = [e for e in root.iter() if _local(e.tag) in ("entry", "alert")]
    # Prefer Atom <entry> (holds the GeoRSS point and the CAP alert); fall back to bare <alert> documents.
    entries = [e for e in holders if _local(e.tag) == "entry"] or [e for e in holders if _local(e.tag) == "alert"] or [root]
    for ent in entries:
        top = {_local(c.tag): (c.text or "").strip() for c in ent.iter() if _local(c.tag) in ("identifier", "incidents", "id")}
        ident = top.get("incidents") or (top.get("identifier") or top.get("id") or "").split("-20")[0]
        where = _point(ent)
        for info in [e for e in ent.iter() if _local(e.tag) == "info"]:
            t = _texts(info)
            headline = t.get("headline") or t.get("event") or ""
            level = _level(" ".join([headline, t.get("event", ""), t.get("description", "")[:300],
                                     " ".join(v for k, v in t.items() if k == "value")]))
            out.append({"id": ident[:60], "headline": headline[:160], "event": t.get("event", ""),
                        "severity": t.get("severity", ""), "area": t.get("areadesc", "")[:120], "level": level,
                        "lat": where[0] if where else None, "lon": where[1] if where else None})
    return out


VEGETATION = r"grass|bush|scrub|tree|crop|forest|vegetation|stubble"
SKIP = r"burn ?off|rubbish|waste|vehicle|incident update|false alarm|alarm"


def distance_band(km):
    """Rough distance from home for public files and alerts (exact km could reveal where home is)."""
    if km is None:
        return None
    return "under 5 km" if km < 5 else "5-10 km" if km < 10 else "10-25 km" if km < 25 else "25-60 km" if km < 60 else "60+ km"


def notify_near(km, radius_km):
    """Push a phone note for a CFS incident under radius_km from home. Strictly under, so a note never says
    "10-25 km from home" when the family chose 0-10 km. A fire with no location (matched by town name) still
    notifies: it can't be ruled out."""
    return km is None or km < radius_km


def nearby_incidents(warnings, home, radius_km, places, structure_radius_km=None, structure_places=()):
    """CFS/MFS incidents worth a phone note near home.

    Grass, bush and scrub fires count within radius_km (or in a named Hills/fringe town when the feed gives no
    location). House and building fires and hazardous materials count within structure_radius_km of home (or in a
    named nearby town). Planned burn-offs, rubbish and vehicle fires are skipped. Watch and Act and Emergency
    Warnings always count within radius_km.
    """
    def named_in(lst, text):
        return any(re.search(r"\b" + re.escape(p.upper()) + r"\b", text) for p in lst)

    out = []
    for w in warnings or []:
        kind = (w.get("event", "") + " " + w.get("headline", "")).lower()
        warning = w.get("level") in ("Watch and Act", "Emergency Warning")
        if not warning and (re.search(SKIP, kind) or not re.search(r"fire|smoke|hazard|chemical|explosion", kind)):
            continue
        km = km_between(home, (w["lat"], w["lon"])) if w.get("lat") is not None else None
        text = (w.get("area", "") + " " + w.get("headline", "")).upper()
        if warning or re.search(VEGETATION, kind):
            inside = km <= radius_km if km is not None else named_in(places, text)
        elif structure_radius_km is not None:
            inside = km <= structure_radius_km if km is not None else named_in(structure_places, text)
        else:
            inside = False
        if inside:
            out.append({**w, "km": round(km) if km is not None else None})
    return out


# ---------- Fire danger ratings & total fire bans ----------
def parse_fdr(raw, districts):
    """Return {district: {"ratings": [today, tomorrow, ...], "fire_ban": bool}} for the districts we care about.
    CFS layout: <area type="fire-district" description="Adelaide Metropolitan"><forecast-period index="1">
    <text type="fire_danger">High</text><text type="fire_ban">false</text>..."""
    root = ET.fromstring(raw)
    out = {}
    for area in [e for e in root.iter() if _local(e.tag) == "area" and e.get("type") == "fire-district"]:
        name = area.get("description", "")
        if not any(name.lower() == d.lower() for d in districts):
            continue
        periods = sorted([p for p in area if _local(p.tag) == "forecast-period"], key=lambda p: int(p.get("index", "99")))
        ratings, bans = [], []
        for p in periods[:2]:  # today and tomorrow
            vals = {t.get("type"): (t.text or "").strip() for t in p if _local(t.tag) == "text"}
            if vals.get("fire_danger"):
                ratings.append(vals["fire_danger"])
            bans.append(vals.get("fire_ban", "").lower() == "true")
        out[name] = {"ratings": ratings, "fire_ban": any(bans), "fire_ban_today": bool(bans and bans[0]),
                     "bans": bans, "text": " / ".join(ratings)}
    if out:
        return out
    for el in root.iter():
        texts = [(c.text or "").strip() for c in el.iter() if (c.text or "").strip()]
        joined = " | ".join(texts)
        present = [d for d in districts if d.lower() in joined.lower()]
        if len(present) != 1:  # only elements describing a single district
            continue
        for d in present:
            if len(texts) < 40:
                ratings = [r for r in RATINGS for x in texts if x.lower() == r.lower() or x.lower().startswith(r.lower())]
                ban = bool(re.search(r"total fire ban|\bTFB\b|fire ban.*(yes|declared|true)", joined, re.I)) and \
                    not re.search(r"no total fire ban|fire ban.*(no|false)", joined, re.I)
                cur = out.get(d)
                if cur is None or len(ratings) > len(cur["ratings"]):  # keep the element with the most ratings
                    # This layout does not say which day a ban is for: treat it as today's.
                    out[d] = {"ratings": ratings[:4], "fire_ban": ban, "bans": [ban], "text": joined[:200]}
    return out


def worst(ratings):
    for r in RATINGS:
        if r in ratings:
            return r
    return None


# ---------- Bureau of Meteorology warnings for SA ----------
def parse_bom(raw):
    root = ET.fromstring(raw)
    out = []
    for item in [e for e in root.iter() if _local(e.tag) == "item"]:
        t = _texts(item)
        title = t.get("title", "")
        if title:
            out.append({"title": title[:160], "link": t.get("link", ""),
                        "severe": bool(re.search(r"severe|heatwave|extreme heat|flood warning|damaging winds|fire weather", title, re.I))})
    return out


def parse_bom_cap(raw):
    """Bureau CAP warning -> [{"title", "severe", "expires"}] (expires as UTC ISO string, or "")."""
    from datetime import datetime, timezone
    root = ET.fromstring(raw)
    out = []
    for info in [e for e in root.iter() if _local(e.tag) == "info"]:
        t = _texts(info)
        title = t.get("headline") or t.get("event") or ""
        exp = t.get("expires", "")
        try:
            exp = datetime.fromisoformat(exp).astimezone(timezone.utc).isoformat() if exp else ""
        except ValueError:
            exp = ""
        if title:
            out.append({"title": title[:160], "expires": exp, "link": "",
                        "severe": bool(re.search(r"severe|heatwave|extreme heat|flood warning|damaging winds|fire weather|destructive", title, re.I))})
    return out


# ---------- AEMO lack-of-reserve notices ----------
LOR_RE = re.compile(r"(Actual|Forecast)\s+(?:Lack Of Reserve|LOR)\s*(?:Level\s*)?(\d)?.*?(?:\(LOR(\d)\))?.*?in the\s+(\w+)\s+region", re.I | re.S)


def parse_notice(text):
    """One AEMO market notice -> {"kind", "level", "region", "cancelled"} or None if not a reserve notice."""
    if not re.search(r"lack of reserve|\bLOR[123]\b", text, re.I):
        return None
    m = LOR_RE.search(text)
    if not m:
        return None
    level = m.group(2) or m.group(3)
    region = m.group(4).upper()
    region = {"SOUTH": "SA", "SA1": "SA"}.get(region, region)
    return {"kind": m.group(1).title(), "level": int(level) if level else None, "region": region,
            "cancelled": bool(re.search(r"cancellation|cancelled", text[:600], re.I))}


def fetch_aemo(state, max_new=40):
    listing = http_get(NEMWEB_NOTICES, timeout=30).decode("utf-8", "replace")
    files = sorted(set(re.findall(r'href="([^"]*MKTNOTICE[^"]*)"', listing, re.I)))
    seen = state.setdefault("aemo_seen", [])
    new = [f for f in files if f not in seen][-max_new:]
    found = state.setdefault("aemo_lor", [])
    for f in new:
        url = f if f.startswith("http") else "https://nemweb.com.au" + (f if f.startswith("/") else "/Reports/Current/Market_Notice/" + f)
        try:
            n = parse_notice(http_get(url, timeout=20).decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001
            continue
        if n:
            n["file"] = f.rsplit("/", 1)[-1]
            found.append(n)
    state["aemo_seen"] = (seen + new)[-400:]
    state["aemo_lor"] = found[-60:]
    sa = [n for n in found[-60:] if n["region"] == "SA"]
    active = [n for n in sa if not n["cancelled"]][-10:]
    return {"sa_notices": active, "sa_max_level": max((n["level"] or 0 for n in active), default=0),
            "sa_actual": any(n["kind"] == "Actual" for n in active), "checked_files": len(new)}


# ---------- Traffic SA road closures and incidents (ArcGIS) ----------
ROAD_LAYERS = {
    "closures": ["https://maps.sa.gov.au/arcgis/rest/services/DPTIExtTransport/TrafficSAOpenData/MapServer/1",
                 "https://dit-cms-prod.geohub.sa.gov.au/arcgis/rest/services/TrafficSATime_OpenData/TrafficSATime_OpenData/MapServer/2"],
    "incidents": ["https://maps.sa.gov.au/arcgis/rest/services/DPTIExtTransport/TrafficSAOpenData/MapServer/2",
                  "https://dit-cms-prod.geohub.sa.gov.au/arcgis/rest/services/TrafficSATime_OpenData/TrafficSATime_OpenData/MapServer/0"],
}


def _arcgis_rows(url):
    data = json.loads(http_get(url + "/query?where=1%3D1&outFields=*&returnGeometry=false&f=json", timeout=30))
    if data.get("error"):
        raise RuntimeError(str(data["error"])[:150])
    return [f.get("attributes", {}) for f in data.get("features", [])]


def summarise_roads(rows):
    out = []
    for r in rows:
        if "LOCAL_ROAD_NAME" in r or "PLOT_DETAILS" in r:
            det = (r.get("PLOT_DETAILS") or "").replace("\r", " ").replace("\n", " ")
            det = re.sub(r"\s+", " ", re.sub(r"Ref#\s*\d+", "", det)).strip()
            out.append({"road": (r.get("LOCAL_ROAD_NAME") or "").title()[:80],
                        "suburb": (r.get("START_SUBURB") or "").title()[:40], "type": det[:120],
                        "hazard": bool(re.search(r"fire|flood|storm|tree|power|emergency|hazard|smoke|washout", det, re.I))})
            continue
        txt = " ".join(str(v) for v in r.values() if isinstance(v, str))
        road = next((str(r[k]) for k in r if re.search(r"road|street|location|name", k, re.I) and isinstance(r[k], str)), "")
        kind = next((str(r[k]) for k in r if re.search(r"type|category|description", k, re.I) and isinstance(r[k], str)), "")
        out.append({"road": road[:80], "type": kind[:80],
                    "hazard": bool(re.search(r"fire|flood|storm|tree|power|emergency|hazard|smoke", txt, re.I))})
    return out


def fetch_roads(samples):
    res = {}
    for name, urls in ROAD_LAYERS.items():
        for u in urls:
            try:
                rows = _arcgis_rows(u)
                samples[f"roads_{name}"] = json.dumps(rows[:2])[:800]
                res[name] = summarise_roads(rows)
                break
            except Exception as e:  # noqa: BLE001
                samples[f"roads_{name}_err"] = f"{u}: {type(e).__name__}: {e}"[:200]
    if not res:
        raise RuntimeError("no road layers reachable")
    return res


# ---------- SA Health emergency departments ----------
ED_SHELL = "https://www.sahealth.sa.gov.au/wps/themes/html/Portal/js/OBI_DATA/EDDashboard_rwd.html"
ED_DATA = "https://www.sahealth.sa.gov.au/wps/themes/html/Portal/js/OBI_DATA/json/ED001.json"
ED_NAMES = {"FMC": "Flinders Medical Centre", "LMH": "Lyell McEwin", "RAH": "Royal Adelaide", "TQEH": "Queen Elizabeth",
            "MOD": "Modbury", "MH": "Modbury", "NHS": "Noarlunga", "NOA": "Noarlunga", "WCH": "Women's and Children's"}
ED_VERY_BUSY = {"cap_pct": 100, "wait_min": 240}


def parse_ed_rows(rows):
    """SA Health ED001.json rows: HOSP_SHORT, CAP (% of ED capacity in use), AVG_WAIT (minutes), WTBS (waiting to be seen)."""
    out = []
    for r in rows:
        try:
            cap, wait = float(r.get("CAP") or 0), float(r.get("AVG_WAIT") or 0)
            wtbs = int(float(r.get("WTBS") or 0))
        except ValueError:
            continue
        code = (r.get("HOSP_SHORT") or "").strip()
        if not code:
            continue
        very = cap >= ED_VERY_BUSY["cap_pct"] or wait >= ED_VERY_BUSY["wait_min"]
        out.append({"hospital": ED_NAMES.get(code, code), "code": code, "capacity_pct": cap, "avg_wait_min": round(wait),
                    "waiting": wtbs, "status": "Very busy" if very else ("Busy" if cap >= 85 or wait >= 120 else "Normal"),
                    "as_of": r.get("DTM", "")})
    return out


# ---------- SA Ambulance: hand-over delays at hospitals (live) and on-time call-outs (monthly) ----------
# Live: the "Ambulance - last three hours" table on SA Health's Ambulance Service Dashboard (MHSDashboard_rwd.html):
#   CLR = ambulances cleared from the ED, ACT = average clearance (hand-over) time in minutes, Plus30Min = took over 30 min.
#   UNKNOWN is the hour it covers, as YYMMDDHH (Adelaide time).
# Monthly: the % of Priority 1 (life-threatening) and Priority 2 (emergency) call-outs reached on time,
#   from SA Health's "Ambulance waiting times" charts.
OBI = "https://www.sahealth.sa.gov.au/wps/themes/html/Portal/js/OBI_DATA/"
AMB_LIVE = OBI + "json/MHS005.json"
AMB_P1 = OBI + "json/ramping_p1_response_times.json"
AMB_P2 = OBI + "json/ramping_p2_response_times.json"
AMB_TARGET_MIN = 30          # SA Health's hand-over target: ambulance cleared within 30 minutes
AMB_SLOW, AMB_VERY_SLOW = 45, 90


def parse_ambulance(live_rows, p1_rows=None, p2_rows=None):
    """Average hand-over time across Adelaide EDs (weighted by ambulances cleared), per hospital, plus the latest month's
    on-time call-out rates. Status: Normal under 45 min, Slow 45-89, Very slow 90+."""
    hosp, as_of = [], None
    for r in live_rows or []:
        code = (r.get("HOSP_SHORT") or "").strip()
        try:
            clr, act = int(float(r.get("CLR") or 0)), float(r.get("ACT") or 0)
            over = int(float(r.get("Plus30Min") or 0))
        except (TypeError, ValueError):
            continue
        if not code or clr <= 0:
            continue
        stamp = str(r.get("UNKNOWN") or "")
        if re.fullmatch(r"\d{8}", stamp):
            as_of = f"20{stamp[:2]}-{stamp[2:4]}-{stamp[4:6]}T{stamp[6:8]}:00:00"
        name = {"WCHP": "Women's and Children's"}.get(code, ED_NAMES.get(code, code))
        hosp.append({"hospital": name, "cleared": clr, "avg_handover_min": round(act), "over_30": over})
    out = {"hospitals": sorted(hosp, key=lambda h: -h["avg_handover_min"]), "as_of": as_of, "target_min": AMB_TARGET_MIN}
    n = sum(h["cleared"] for h in hosp)
    if n:
        avg = round(sum(h["cleared"] * h["avg_handover_min"] for h in hosp) / n)
        out.update(avg_handover_min=avg, cleared_3h=n,
                   status="Very slow" if avg >= AMB_VERY_SLOW else "Slow" if avg >= AMB_SLOW else "Normal")

    def last(rows, key):
        rows = [x for x in (rows or []) if x.get(key) not in (None, "")]
        if not rows:
            return None, None
        try:
            return round(float(rows[-1][key]), 1), rows[-1].get("Month")
        except (TypeError, ValueError):
            return None, None
    out["p1_on_time_pct"], out["p1_month"] = last(p1_rows, "P1_Performance")
    out["p2_on_time_pct"], out["p2_month"] = last(p2_rows, "P2_Performance")
    return out


def fetch_ambulance(samples):
    live = json.loads(http_get(AMB_LIVE, timeout=30))
    p1 = p2 = None
    try:
        p1 = json.loads(http_get(AMB_P1, timeout=30))
        p2 = json.loads(http_get(AMB_P2, timeout=30))
    except Exception as e:  # noqa: BLE001  (monthly figures are a nice-to-have)
        samples["ambulance_monthly_err"] = f"{type(e).__name__}: {e}"[:200]
    res = parse_ambulance(live if isinstance(live, list) else [], p1, p2)
    if not res["hospitals"]:
        samples["ambulance_live"] = json.dumps(live)[:1500]
    return res


def _abs(base, ref):
    from urllib.parse import urljoin
    return urljoin(base, ref)


def discover_ed(samples):
    """SA Health ED data: the known data file first, then discovery from the dashboard page as a fallback."""
    try:
        rows = json.loads(http_get(ED_DATA, timeout=30))
        recs = parse_ed_rows(rows if isinstance(rows, list) else [])
        if recs:
            return recs
    except Exception as e:  # noqa: BLE001
        samples["ed_direct_err"] = f"{type(e).__name__}: {e}"[:200]
    return _discover_ed(samples)


def _discover_ed(samples):
    """The dashboard loads its data with JavaScript; find and fetch the data file it uses."""
    html = http_get(ED_SHELL, timeout=30).decode("utf-8", "replace")
    refs = re.findall(r"""(?:src|href)=["']([^"']+\.(?:js|json|csv|xml)[^"']*)["']""", html, re.I)
    refs += re.findall(r"""["']([^"'\s]+\.(?:json|csv|xml)(?:\?[^"']*)?)["']""", html, re.I)
    found = []
    for r in refs[:12]:
        u = _abs(ED_SHELL, r)
        if any(x in u for x in ("jquery", "bootstrap", "analytics", "google")):
            continue
        try:
            body = http_get(u, timeout=20).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            continue
        if u.endswith(".js") or ".js?" in u:
            for d in re.findall(r"""["']([^"'\s]+\.(?:json|csv|xml)(?:\?[^"']*)?)["']""", body, re.I)[:8]:
                found.append(_abs(u, d))
        else:
            found.append(u)
    samples["ed_candidates"] = " ".join(dict.fromkeys(found))[:1200]
    for u in dict.fromkeys(found):
        try:
            body = http_get(u, timeout=20).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            continue
        samples["ed_data_url"] = u
        samples["ed_data"] = body[:2000]
        try:
            return parse_ed_rows(json.loads(body)) or parse_ed(body)
        except ValueError:
            return parse_ed(body)
    raise RuntimeError("ED data file not found yet (see debug sample)")


def parse_ed(body):
    """Hospitals with their busy status. Accepts JSON or XML; keeps any record that names a hospital and a status."""
    recs = []
    try:
        data = json.loads(body)
        stack = [data]
        while stack:
            x = stack.pop()
            if isinstance(x, dict):
                name = next((str(v) for k, v in x.items() if re.search(r"hosp|site|name", k, re.I) and isinstance(v, str)), None)
                status = next((str(v) for k, v in x.items() if re.search(r"status|capacity|state", k, re.I) and isinstance(v, str)), None)
                if name and status:
                    recs.append({"hospital": name[:60], "status": status[:30]})
                stack.extend(x.values())
            elif isinstance(x, list):
                stack.extend(x)
    except ValueError:
        root = ET.fromstring(body)
        for el in root.iter():
            t = {_local(c.tag): (c.text or "").strip() for c in el}
            name = next((v for k, v in t.items() if re.search(r"hosp|site|name", k) and v), None)
            status = next((v for k, v in t.items() if re.search(r"status|capacity", k) and v), None)
            if name and status:
                recs.append({"hospital": name[:60], "status": status[:30]})
    return recs[:40]


# ---------- SA Water reservoir volumes (monthly open data) ----------
CKAN_RES = "https://data.gov.au/data/api/3/action/package_show?id=reservoir-volumes-2018"


def parse_reservoirs(text):
    """CSV with one row per reservoir; finds the name, volume and capacity / % full columns by their headers."""
    import csv
    import io
    rows = list(csv.DictReader(io.StringIO(text.lstrip("﻿"))))
    if not rows:
        return {}
    cols = {k.lower(): k for k in rows[0] if k}
    name_c = next((cols[k] for k in cols if "reservoir" in k or "name" in k), None)
    pct_c = next((cols[k] for k in cols if "%" in k or "percent" in k or "full" in k), None)
    vol_c = next((cols[k] for k in cols if "volume" in k and "%" not in k), None)
    cap_c = next((cols[k] for k in cols if "capacity" in k), None)
    date_c = next((cols[k] for k in cols if "date" in k), None)

    def num(v):
        try:
            return float(str(v).replace(",", "").replace("%", "").strip())
        except (TypeError, ValueError):
            return None
    out, vol_t, cap_t = [], 0.0, 0.0
    for r in rows:
        nm = (r.get(name_c) or "").strip() if name_c else ""
        if not nm or nm.lower().startswith("total"):
            continue
        vol, cap = num(r.get(vol_c)) if vol_c else None, num(r.get(cap_c)) if cap_c else None
        pct = num(r.get(pct_c)) if pct_c else (vol / cap * 100 if vol is not None and cap else None)
        if vol is not None and cap:
            vol_t += vol
            cap_t += cap
        out.append({"name": nm[:40], "pct": round(pct, 1) if pct is not None else None})
    return {"reservoirs": out, "total_pct": round(vol_t / cap_t * 100, 1) if cap_t else None,
            "as_of": (rows[0].get(date_c) or "") if date_c else "",
            "low": [r["name"] for r in out if r["pct"] is not None and r["pct"] < 30]}


def fetch_reservoirs(state, samples, now_iso):
    cache = state.get("reservoirs_cache") or {}
    if cache.get("fetched", "") > now_iso[:10] and cache.get("data"):  # once a day is plenty for monthly data
        return cache["data"]
    pkg = json.loads(http_get(CKAN_RES, timeout=30))
    res = [r for r in pkg["result"]["resources"] if (r.get("format") or "").lower() in ("csv", "") and r.get("url")]
    res.sort(key=lambda r: r.get("created") or r.get("last_modified") or "")
    latest = res[-1]
    text = http_get(latest["url"], timeout=30).decode("utf-8", "replace")
    samples["reservoirs"] = latest.get("name", "") + " | " + text[:600]
    data = parse_reservoirs(text)
    data["source_name"] = latest.get("name", "")
    if not data.get("as_of"):
        data["as_of"] = latest.get("name", "").replace("Reservoir Volumes for", "").strip()
    state["reservoirs_cache"] = {"fetched": now_iso, "data": data}
    return data


# ---------- SA Power Networks outages (discovery from the outage page) ----------
SAPN_PAGE = "https://www.sapowernetworks.com.au/outages/"


SAPN_SUBURBS = "https://outage.apps.sapowernetworks.com.au/OutageReport/AllIVRSuburbs"


def parse_sapn(body):
    """Suburbs SA Power Networks currently lists with outages. Accepts a JSON list of strings or of objects."""
    data = json.loads(body)
    items = data if isinstance(data, list) else next((v for v in data.values() if isinstance(v, list)), [])
    subs = []
    for it in items:
        if isinstance(it, str):
            subs.append(it.strip().title())
        elif isinstance(it, dict):
            nm = next((str(v) for k, v in it.items() if re.search(r"suburb|name|locality", k, re.I) and isinstance(v, str)), None)
            if nm:
                subs.append(nm.strip().title())
    subs = sorted(set(s for s in subs if s))
    return {"suburbs": subs[:200], "suburb_count": len(subs)}


def fetch_sapn(samples):
    body = http_get(SAPN_SUBURBS, timeout=30, accept="application/json").decode("utf-8", "replace")
    samples["sapn_data"] = body[:1200]
    try:
        return parse_sapn(body)
    except ValueError:
        return discover_sapn(samples)


def discover_sapn(samples):
    html = http_get(SAPN_PAGE, timeout=30).decode("utf-8", "replace")
    cands = re.findall(r"""["'](https?://[^"'\s]+(?:outage|Outage)[^"'\s]*)["']""", html)
    cands += [_abs(SAPN_PAGE, u) for u in re.findall(r"""["'](/[^"'\s]*(?:api|json|outage)[^"'\s]*\.(?:json|js)[^"'\s]*)["']""", html, re.I)]
    cands = [u for u in dict.fromkeys(cands) if not re.search(r"\.(css|png|jpg|svg|pdf)(\?|$)", u)]
    samples["sapn_candidates"] = " ".join(cands)[:1500]
    for u in cands[:10]:
        try:
            body = http_get(u, timeout=20).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            continue
        if u.endswith(".js") or ".js?" in u:
            for d in re.findall(r"""["'](https?://[^"'\s]+)["']""", body)[:200]:
                if re.search(r"outage|incident|api", d, re.I) and not re.search(r"\.(css|png|jpg|svg|js)(\?|$)", d):
                    samples.setdefault("sapn_js_urls", "")
                    samples["sapn_js_urls"] = (samples["sapn_js_urls"] + " " + d)[:1500]
            continue
        if body.lstrip()[:1] in "[{":
            samples["sapn_data_url"] = u
            samples["sapn_data"] = body[:1500]
            return {"data_url": u}
    raise RuntimeError("SA Power Networks outage data not found yet (see debug sample)")


# ---------- SA electricity demand (AEMO 5-minute dispatch, open data) ----------
DISPATCH_DIR = "https://nemweb.com.au/Reports/Current/DispatchIS_Reports/"


def parse_dispatch_demand(csv_text, region="SA1"):
    """AEMO DISPATCHIS file -> (settlement time, total demand MW) for the region (non-intervention run)."""
    header = None
    for line in csv_text.splitlines():
        f = line.strip().split(",")
        if len(f) < 4 or f[1] != "DISPATCH" or f[2] != "REGIONSUM":
            continue
        if f[0] == "I":
            header = f
        elif f[0] == "D" and header:
            row = dict(zip(header, f))
            if row.get("REGIONID") == region and row.get("INTERVENTION", "0") == "0":
                return row.get("SETTLEMENTDATE", "").strip('"'), float(row["TOTALDEMAND"])
    raise ValueError("no REGIONSUM row for " + region)


ROOFTOP_PV_DIR = "https://nemweb.com.au/Reports/Current/ROOFTOP_PV/ACTUAL/"
ADELAIDE_LAT, ADELAIDE_LON = -34.93, 138.60


def sun_elevation(now, lat=ADELAIDE_LAT, lon=ADELAIDE_LON):
    """Approximate solar elevation in degrees (NOAA formula, good to about a degree)."""
    import math
    from datetime import timezone
    t = now.astimezone(timezone.utc)
    doy = t.timetuple().tm_yday
    hour = t.hour + t.minute / 60 + t.second / 3600
    g = 2 * math.pi / 365 * (doy - 1 + (hour - 12) / 24)
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                       - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    solar_min = hour * 60 + eqtime + 4 * lon
    ha = math.radians(solar_min / 4 - 180)
    la = math.radians(lat)
    cos_zen = math.sin(la) * math.sin(decl) + math.cos(la) * math.cos(decl) * math.cos(ha)
    return 90 - math.degrees(math.acos(max(-1.0, min(1.0, cos_zen))))


def parse_rooftop_pv(csv_text, region="SA1"):
    """AEMO ROOFTOP_PV ACTUAL file -> (interval, MW) for the region's latest interval."""
    header, best = None, None
    for line in csv_text.splitlines():
        f = [x.strip('"') for x in line.strip().split(",")]
        if len(f) < 4 or f[1] != "ROOFTOP" or f[2] != "ACTUAL":
            continue
        if f[0] == "I":
            header = f
        elif f[0] == "D" and header:
            row = dict(zip(header, f))
            if row.get("REGIONID") == region and row.get("POWER") not in (None, ""):
                when = row.get("INTERVAL_DATETIME", "")
                if best is None or when > best[0]:
                    best = (when, float(row["POWER"]))
    if not best:
        raise ValueError("no ROOFTOP ACTUAL row for " + region)
    return best


def fetch_rooftop_pv():
    """Latest AEMO estimate of SA rooftop solar output (30-minute, published shortly after each half hour)."""
    import io
    import zipfile
    listing = http_get(ROOFTOP_PV_DIR, timeout=30).decode("utf-8", "replace")
    files = sorted(set(re.findall(r'href="([^"]*PUBLIC_ROOFTOP_PV_ACTUAL[^"]*\.zip)"', listing, re.I)),
                   key=lambda u: re.findall(r"_(\d{14})_", u)[-1] if re.findall(r"_(\d{14})_", u) else u)
    if not files:
        raise RuntimeError("no rooftop PV files listed")
    f = files[-1]
    url = f if f.startswith("http") else "https://nemweb.com.au" + (f if f.startswith("/") else "/Reports/Current/ROOFTOP_PV/ACTUAL/" + f)
    z = zipfile.ZipFile(io.BytesIO(http_get(url, timeout=30)))
    return parse_rooftop_pv(z.read(z.namelist()[0]).decode("utf-8", "replace"))


def demand_status(now, mw, hist, drop_pct=30, low_ratio=0.6, no_history_drop_pct=60,
                  prev10_mw=None, pv_mw=None, sharp_mw=400, sharp_pct=40, solar_pv_mw=100, solar_sun_deg=5):
    """Compare current SA demand with 15-45 minutes ago and with the same time of day over the past week.
    At night a large blackout shows as a sudden fall to well below normal.
    While rooftop solar is generating, grid demand can fall by half or more within the hour as the sun climbs
    or cloud clears, which looks like a blackout on the hourly check. So in daylight only a near-instant
    collapse counts: at least sharp_mw and sharp_pct gone within ten minutes (blackouts happen in seconds,
    solar ramps over tens of minutes)."""
    from datetime import datetime, timedelta
    def t(x):
        return datetime.strptime(x, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=now.tzinfo)
    recent = [h[1] for h in hist if timedelta(minutes=10) <= now - t(h[0]) <= timedelta(minutes=50)]
    same = [h[1] for h in hist if now - t(h[0]) >= timedelta(hours=20) and
            min((now - t(h[0])) % timedelta(days=1), timedelta(days=1) - (now - t(h[0])) % timedelta(days=1)) <= timedelta(minutes=40)]
    usual = sorted(same)[len(same) // 2] if len(same) >= 3 else None
    prev = max(recent) if recent else None
    fall = round((prev - mw) / prev * 100, 1) if prev and prev > 0 else None
    sun = sun_elevation(now)
    # Solar is "in play" when the sun is up or AEMO's rooftop estimate (which lags by up to half an hour) shows output.
    solar = sun >= solar_sun_deg or (pv_mw is not None and pv_mw >= solar_pv_mw)
    fall10_mw = round(prev10_mw - mw) if prev10_mw is not None else None
    sharp = (fall10_mw is not None and prev10_mw > 0 and fall10_mw >= sharp_mw
             and fall10_mw / prev10_mw * 100 >= sharp_pct)
    if solar and fall10_mw is not None:
        sudden = sharp
    # At night, or if the ten-minute reading is missing, keep the hourly check (better a false alarm than a missed blackout).
    elif usual is None:
        # With no week of history there is nothing to compare with, so only a much larger fall counts.
        sudden = sharp or (fall is not None and fall >= no_history_drop_pct)
    else:
        sudden = sharp or (fall is not None and fall >= drop_pct and mw < usual * low_ratio)
    return {"mw": round(mw), "usual_mw": round(usual) if usual else None, "fall_pct_30min": fall,
            "fall_mw_10min": fall10_mw, "rooftop_pv_mw": round(pv_mw) if pv_mw is not None else None,
            "sun_elevation": round(sun, 1), "solar_active": solar, "possible_blackout": sudden}


def fetch_demand(state, samples=None):
    from datetime import datetime, timedelta, timezone
    import io
    import zipfile
    listing = http_get(DISPATCH_DIR, timeout=30).decode("utf-8", "replace")
    files = sorted(set(re.findall(r'href="([^"]*PUBLIC_DISPATCHIS_[^"]*\.zip)"', listing, re.I)))
    if not files:
        raise RuntimeError("no dispatch files listed")

    def read(f):
        url = f if f.startswith("http") else "https://nemweb.com.au" + (f if f.startswith("/") else "/Reports/Current/DispatchIS_Reports/" + f)
        z = zipfile.ZipFile(io.BytesIO(http_get(url, timeout=30)))
        return parse_dispatch_demand(z.read(z.namelist()[0]).decode("utf-8", "replace"))

    when, mw = read(files[-1])
    prev10 = None
    if len(files) >= 3:  # 5-minute files: two back is ten minutes earlier
        try:
            prev10 = read(files[-3])[1]
        except Exception:  # noqa: BLE001
            prev10 = None
    pv = None
    try:
        pv = fetch_rooftop_pv()[1]
    except Exception as e:  # noqa: BLE001
        if samples is not None:
            samples["rooftop_pv_error"] = f"{type(e).__name__}: {e}"[:200]
    now = datetime.now(timezone.utc)
    hist = state.setdefault("sa_demand", [])
    st = demand_status(now, mw, hist, prev10_mw=prev10, pv_mw=pv)
    hist.append([now.strftime("%Y-%m-%dT%H:%M:%SZ"), round(mw)])
    cutoff = (now - timedelta(days=8)).strftime("%Y-%m-%dT%H:%M:%SZ")
    state["sa_demand"] = [h for h in hist if h[0] >= cutoff][-1000:]
    st["interval"] = when
    return st


def fetch_local(state):
    lc = CONFIG["local"]
    out, errors, samples = {}, [], {}

    def part(name, fn, sample_url=None):
        try:
            out[name] = fn()
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name}: {type(e).__name__}: {e}"[:200])

    def incidents():
        return read_cfs_incidents(samples)

    def cap():
        raw = http_get(CFS_CAP, timeout=30)
        samples["cfs_cap"] = raw[:5000].decode("utf-8", "replace")
        return parse_cap(raw)

    def fdr():
        raw = http_get(CFS_FDR, timeout=30)
        txt = raw.decode("utf-8", "replace")
        i = txt.find("Adelaide Metropolitan")
        samples["cfs_fdr"] = txt[max(0, i - 300):i + 1500] if i >= 0 else txt[:1500]
        return parse_fdr(raw, lc["fire_districts"])

    def bom():
        """Active Bureau warnings for SA: the CAP files (IDS*.cap.xml) on BoM's public FTP, skipping expired ones."""
        import ftplib
        import io
        from datetime import datetime, timezone
        out = []
        with ftplib.FTP("ftp.bom.gov.au", timeout=30) as f:
            f.login()
            f.cwd("/anon/gen/fwo")
            names = sorted(n for n in f.nlst() if re.match(r"^IDS\d+\.cap\.xml$", n))[:20]
            samples["bom_files"] = " ".join(names)
            for n in names:
                buf = io.BytesIO()
                f.retrbinary(f"RETR {n}", buf.write)
                for w in parse_bom_cap(buf.getvalue()):
                    if not w["expires"] or w["expires"] > datetime.now(timezone.utc).isoformat():
                        out.append(w)
        return out

    part("incidents", incidents)
    part("warnings", cap)
    part("fire_danger", fdr)
    part("bom", bom)
    part("grid", lambda: fetch_aemo(state))
    part("roads", lambda: fetch_roads(samples))
    part("ed", lambda: discover_ed(samples))
    part("ambulance", lambda: fetch_ambulance(samples))
    part("demand", lambda: fetch_demand(state, samples))
    part("reservoirs", lambda: fetch_reservoirs(state, samples, __import__("common").iso()))
    # SA Power Networks' outage list refuses automated requests (HTTP 403), so it is not polled;
    # widespread outages are picked up through the "sapn" news watch instead.
    if not out:
        raise RuntimeError("; ".join(errors[:3]))
    inc = out.get("incidents") or []
    warn = out.get("warnings") or []
    fd = out.get("fire_danger") or {}
    out["summary"] = {
        # None (not 0) when neither CFS feed could be read, so the board never shows "0 fires" for a feed that is down
        "fires_active": (sum(1 for i in inc if i["fire"]) if "incidents" in out
                         else sum(1 for w in warn if re.search(r"fire|burn", w.get("event", "") + " " + w.get("headline", ""), re.I))
                         if "warnings" in out else None),
        "cfs_feed_ok": "warnings" in out,
        "fire_danger_ok": bool(fd),
        "emergency_warnings": [w["headline"] for w in warn if w["level"] == "Emergency Warning"]
        + [f"{i['type']} {i['where']}" for i in inc if i["level"] == "Emergency Warning"],
        "nearby_incidents": [{**{k: w.get(k) for k in ("id", "headline", "event", "area", "level")}, "dist": distance_band(w.get("km")),
                              # Phone note only under notify_radius_km; farther fires still show on the page and board.
                              "notify": notify_near(w.get("km"), lc.get("notify_radius_km", lc["nearby_radius_km"]))}
                             for w in nearby_incidents(warn, (lc["home"]["lat"], lc["home"]["lon"]),
                                                       lc["nearby_radius_km"], lc["nearby_places"],
                                                       lc.get("structure_radius_km"), lc.get("structure_places", []))][:10],
        "watch_and_act_near": [w["headline"] for w in nearby_incidents(
            [x for x in warn if x["level"] in ("Watch and Act", "Emergency Warning")], (lc["home"]["lat"], lc["home"]["lon"]),
            lc["watch_act_radius_km"], lc["nearby_places"])] if warn else [],
        "watch_and_act": [w["headline"] for w in warn if w["level"] == "Watch and Act"]
        + [f"{i['type']} {i['where']}" for i in inc if i["level"] == "Watch and Act"],
        "worst_fire_danger": {d: worst(v["ratings"]) for d, v in fd.items()},
        "fire_ban_districts": [d for d, v in fd.items() if v["fire_ban"]],
        "fire_days": {d: {"ratings": v["ratings"][:2], "bans": v.get("bans") or []} for d, v in fd.items()},
        "bom_severe": [b["title"] for b in (out.get("bom") or []) if b["severe"]],
        "grid_lor_level": (out.get("grid") or {}).get("sa_max_level", 0),
        "grid_lor_actual": (out.get("grid") or {}).get("sa_actual", False),
        "road_closures": len((out.get("roads") or {}).get("closures") or []),
        "road_incidents": len((out.get("roads") or {}).get("incidents") or []),
        "road_hazards": [f"{r['road']}{', ' + r.get('suburb') if r.get('suburb') else ''}: {r['type']}".strip() for k in ("closures", "incidents")
                         for r in ((out.get("roads") or {}).get(k) or []) if r["hazard"]][:5],
        "ed_very_busy": [e["hospital"] for e in (out.get("ed") or []) if re.search(r"very busy", e["status"], re.I)],
        "ed": [{k: e.get(k) for k in ("hospital", "status", "capacity_pct", "avg_wait_min", "waiting", "as_of")} for e in (out.get("ed") or [])][:12],
        "ed_known": len(out.get("ed") or []),
        "ambulance": out.get("ambulance"),
        "power_out_suburbs": (out.get("sapn") or {}).get("suburb_count"),
        "power_out_list": ((out.get("sapn") or {}).get("suburbs") or [])[:30],
        "grid_demand_mw": (out.get("demand") or {}).get("mw"),
        "grid_demand_usual_mw": (out.get("demand") or {}).get("usual_mw"),
        "grid_demand_fall_pct": (out.get("demand") or {}).get("fall_pct_30min"),
        "possible_blackout": bool((out.get("demand") or {}).get("possible_blackout")),
        "grid_solar_active": (out.get("demand") or {}).get("solar_active"),
        "grid_rooftop_pv_mw": (out.get("demand") or {}).get("rooftop_pv_mw"),
        "grid_demand_fall_mw_10min": (out.get("demand") or {}).get("fall_mw_10min"),
        "reservoirs_pct": (out.get("reservoirs") or {}).get("total_pct"),
        "reservoirs_as_of": (out.get("reservoirs") or {}).get("as_of"),
        "reservoirs_low": (out.get("reservoirs") or {}).get("low") or [],
    }
    out["errors"] = errors
    out["samples"] = samples
    return out
