"""Things that touch the family's own lives rather than the country at large.

- Hacks at companies the family actually uses (private list) and current scams (digest only).
- Heatwaves: a few hot days in a row, and hot nights, with a prompt to check on older relatives.
- School and kindy closures the day before a Catastrophic fire danger day.
- SA Health public alerts: measles exposure sites, mosquito-borne viruses and similar.
- Shortages of the family's own medicines (private list); food recalls go to the digest only.
- Family travelling overseas (private list): advice raised, departures ordered, or big events where they are.
- Space weather strong enough to disrupt Starlink or the power grid (G4+ storms, S4+ radiation storms).
- Bird flu reaching Australian poultry and fruit fly outbreaks in SA, pushed only if the family keeps animals or fruit.

The family's own lists come from the EW_FAMILY secret (see common.py) and never go into a data file: this repo and
its live-data branch are public. Only space weather and the public headline counts go into latest.json.
Pure functions apart from the fetch_* helpers, so they can be tested offline. Alerts use home.Alerts.
"""
import hashlib
import re
import urllib.parse
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from common import CONFIG, get_json, http_get
from home import ADL, Alerts

FC = CONFIG["family"]
PRIVATE = CONFIG.get("family_private") or {}
GNEWS = "https://news.google.com/rss/search?q={q}&hl=en-AU&gl=AU&ceid=AU:en"


def _head(item):
    t = (item or {}).get("title", "")
    return t.rsplit(" - ", 1)[0] if " - " in t else t


def _pub(item):
    t = (item or {}).get("title", "")
    return t.rsplit(" - ", 1)[1].strip().lower() if " - " in t else ""


def _fresh(item, now, hours):
    try:
        return now - parsedate_to_datetime(item.get("date") or "") <= timedelta(hours=hours)
    except (TypeError, ValueError):
        return True  # no date: the search itself is limited to recent days


def _items(news, key):
    return ((news or {}).get(key) or {}).get("items") or []


def _hid(s):
    """A stand-in for a private name in state.json (public on live-data): stable, but does not show the name."""
    return hashlib.sha256(("ew-family:" + (s or "").lower()).encode()).hexdigest()[:12]


OLD = re.compile(r"\b(years? ago|last year|anniversary|in 20(1\d|2[0-5])|class action|settlement|sentenced|"
                 r"pleads?|court|fined?|penalty|lessons|report finds|inquiry)\b", re.I)


# ---------- 1. Hacks at companies the family uses; scams ----------
HACK = re.compile(r"\b(data breach|breach(ed)?|hack(ed|ers?)?|cyber ?attack|cyber(security)? incidents?|cyber security incidents?|ransomware|"
                  r"customer (data|details|information) (stolen|exposed|leaked|accessed)|stolen data|leaked|"
                  # "Dan Murphy's says some member account details were accessed" (3 Dec 2026, missed)
                  r"(member|customer|user)s?['’]? accounts?( details)? (were |was |have been )?(accessed|compromised|breached)|"
                  r"account details (were |have been )?(accessed|compromised)|credential[- ]stuffing)\b", re.I)


def breach_alerts(news, services, state, now, first_run):
    """A hack or breach headline that names a company the family uses. One note per company per week."""
    a = Alerts(state, now, first_run)
    if not services:
        return a.out
    seen = set()
    for key in FC["breach_topics"]:
        for it in _items(news, key):
            h = _head(it)
            if not HACK.search(h) or OLD.search(h) or not _fresh(it, now, 72):
                continue
            for s in services:
                if s in seen or not re.search(r"(?<![A-Za-z])" + re.escape(s) + r"(?![A-Za-z])", h, re.I):
                    continue
                seen.add(s)
                a.add(f"breach-{_hid(s)}", 24 * 7, f"Hack reported at {s}, which you use"[:90],
                      f"{h[:170]}. Do not click links in emails or texts about it. Log in only through the app or website "
                      "you normally use, change that password if you use it anywhere else, and watch for fake 'refund' "
                      "or 'security check' messages.", 3, "lock", category="cyber")
    return a.out


# ---------- 2. Heatwaves and hot nights ----------
def heat_alerts(outlook, state, now, first_run):
    """Three or more hot days in a row, or a hot night ahead, with a prompt to check on older family.
    (A single very hot day already alerts from home.outlook_alerts.)"""
    a = Alerts(state, now, first_run)
    local = now.astimezone(ADL)
    if not 14 <= local.hour <= 21:
        return a.out
    days = [d for d in (outlook or {}).get("days") or [] if d.get("date", "") > local.strftime("%Y-%m-%d")]
    hot = [d for d in days[:3] if (d.get("tmax") or 0) >= FC["heatwave_day_c"]]
    if len(hot) >= 3:
        peak = max(d["tmax"] for d in hot)
        a.add(f"heatwave-{hot[0]['date']}", 72, f"Heatwave coming: 3 days of {FC['heatwave_day_c']} C or more",
              f"Forecast near home: three hot days in a row, up to {peak} C. Heat is most dangerous for older people, babies "
              "and anyone unwell. Ring older relatives and neighbours today and agree a daily check-in. Stock water, "
              "and plan a cool place to go if the power goes off.", 3, "thermometer")
    elif days and (days[0].get("tmin") or 0) >= FC["hot_night_c"]:
        a.add(f"hotnight-{days[0]['date']}", 30, f"Hot night ahead ({days[0]['tmin']} C overnight)",
              f"It will not drop below {days[0]['tmin']} C tomorrow night near home, so homes stay hot. Check on older "
              "relatives and neighbours, keep fans and water handy, and keep pets cool.", 3, "thermometer")
    return a.out


# ---------- 3. School and kindy closures on Catastrophic days ----------
def school_alerts(fire_danger, state, now, first_run):
    """SA's Department for Education closes schools and preschools on its Bushfire Risk List when Catastrophic
    fire danger is forecast for their district. The decision is made the day before, so tell the family then."""
    a = Alerts(state, now, first_run)
    local = now.astimezone(ADL)
    if not 12 <= local.hour <= 21 or PRIVATE.get("school") is False:
        return a.out
    tomorrow = (local + timedelta(days=1)).strftime("%Y-%m-%d")
    for d in FC["school_districts"]:
        r = ((fire_danger or {}).get(d) or {}).get("ratings") or []
        if len(r) >= 2 and r[1].lower().startswith("catastrophic"):
            a.add(f"school-{tomorrow}", 30, "Schools and kindys in fire risk areas closed tomorrow",
                  f"Catastrophic fire danger is forecast tomorrow for {d}. Schools and kindys on the bushfire risk list will "
                  "be closed. Check education.sa.gov.au (school closures) tonight, sort out who minds the kids, and plan to "
                  "leave high-risk areas early.", 4, "school", category="nature")
            break
    return a.out


# ---------- 4. SA Health public alerts ----------
HEALTH = [
    ("measles", re.compile(r"\bmeasles\b", re.I),
     "Check sahealth.sa.gov.au for the places and times. If you were there and are not immune, or get a fever and rash, "
     "ring your GP before going in."),
    ("mosquito", re.compile(r"Murray Valley encephalitis|Japanese encephalitis|\bMVE\b|\bJEV\b|Ross River|"
                            r"Barmah Forest|mosquito[- ]borne", re.I),
     "Use repellent, cover up at dawn and dusk, and empty standing water around the house, especially near the Murray."),
    ("meningococcal", re.compile(r"meningococcal", re.I),
     "Know the signs (fever, headache, rash, stiff neck) and get to a doctor fast if they show."),
    ("legionella", re.compile(r"legionella|legionnaires", re.I),
     "Check sahealth.sa.gov.au for the area named. See a doctor if you get a fever, cough or breathlessness."),
    ("outbreak", re.compile(r"\boutbreak\b|public health (alert|warning)|exposure sites?", re.I),
     "Check sahealth.sa.gov.au for what to look out for."),
]
SA = re.compile(r"\b(SA Health|South Australia\w*|Adelaide|SA\b)", re.I)


def health_alerts(news, state, now, first_run):
    a = Alerts(state, now, first_run)
    for it in _items(news, "sahealth"):
        h = _head(it)
        if not SA.search(h) or OLD.search(h) or not _fresh(it, now, 72):
            continue
        for name, rx, advice in HEALTH:
            if rx.search(h):
                a.add(f"sahealth-{name}", 72, "SA Health alert", f"{h[:200]}. {advice}", 3, "hospital", category="bio")
                break
    return a.out


# ---------- 5. Medicine shortages (private list); food recalls go to the digest ----------
SHORTAGE = re.compile(r"\b(shortages?|out of stock|supply (issues?|problems?|disruption)|discontinued|unavailable|"
                      r"hard to (find|get)|run(ning)? out)\b", re.I)


def fetch_medicine_news(medicines):
    out = {}
    for m in medicines[:8]:
        q = f'"{m}" (shortage OR "out of stock" OR discontinued OR "supply issue") Australia when:3d'
        try:
            out[m] = _rss(q, 6)
        except Exception:  # noqa: BLE001 - one search failing must not stop the others
            out[m] = []
    return out


def medicine_alerts(med_news, state, now, first_run):
    a = Alerts(state, now, first_run)
    for m, items in (med_news or {}).items():
        for it in items:
            h = _head(it)
            if re.search(re.escape(m), h, re.I) and SHORTAGE.search(h) and not OLD.search(h) and _fresh(it, now, 96):
                a.add(f"med-{_hid(m)}", 24 * 7, f"Medicine shortage: {m}"[:90],
                      f"{h[:180]}. If someone relies on it, ask the pharmacist this week about stock and a substitute, "
                      "and fill the next script early. Check the TGA shortages list (tga.gov.au).", 3, "pill", category="supply")
                break
    return a.out


# ---------- 6. Family travelling overseas (private list) ----------
SERIOUS = re.compile(r"\b(earthquake|tsunami|cyclone|typhoon|hurricane|volcan\w*|eruption|flood(s|ing)?|wildfires?|"
                     r"terror\w*|attack|shooting|bomb\w*|explosion|coup|unrest|riots?|protests? turn|curfew|"
                     r"state of emergency|evacuat\w*|airports? (closed|shut)|flights? (cancelled|grounded|suspended)|"
                     r"airspace (closed|shut)|outbreak|strike (grounds|halts))\b", re.I)


def active_trips(trips, now):
    """Trips under way now, or starting within 3 days (so a warning can still change plans)."""
    out, today = [], now.astimezone(ADL).date()
    for t in trips or []:
        try:
            start = datetime.strptime(t["from"], "%Y-%m-%d").date()
            end = datetime.strptime(t["to"], "%Y-%m-%d").date()
        except (KeyError, ValueError, TypeError):
            continue
        if start - timedelta(days=3) <= today <= end and t.get("where"):
            out.append(t)
    return out


def fetch_trip_news(trips):
    out = {}
    for t in trips[:5]:
        q = (f'"{t["where"]}" (earthquake OR tsunami OR typhoon OR cyclone OR attack OR unrest OR "state of emergency" OR '
             'evacuation OR "flights cancelled" OR "airport closed" OR outbreak) when:1d')
        try:
            out[t["where"]] = _rss(q, 12)
        except Exception:  # noqa: BLE001
            out[t["where"]] = []
    return out


def _country_level(us_adv, where):
    for c, v in (us_adv or {}).items():
        if c.lower() == where.lower() or where.lower() in c.lower():
            return v
    return None


def travel_alerts(trips, trip_news, us_adv, state, now, first_run):
    a = Alerts(state, now, first_run)
    lv = state.setdefault("trip_levels", {})
    for t in trips:
        where, who = t["where"], t.get("who") or "Family"
        adv = _country_level(us_adv, where)
        if adv:
            prev = lv.get(_hid(where))
            lv[_hid(where)] = adv["level"]
            if prev is not None and adv["level"] > prev and adv["level"] >= 3:
                a.add(f"trip-level-{_hid(where)}-{adv['level']}", 48, f"Travel advice raised: {where}"[:90],
                      f"{who} is in or heading to {where}. Travel advice has been raised to level {adv['level']} of 4. "
                      "Check smartraveller.gov.au for what changed, and make sure they are subscribed there.", 4, "airplane",
                      category="geo")
            if adv.get("departure"):
                a.add(f"trip-departure-{_hid(where)}", 72, f"Officials leaving {where}"[:90],
                      f"{who} is in or heading to {where}. The US has ordered or allowed its staff to leave, which usually "
                      "means serious trouble. Check smartraveller.gov.au and contact them to talk about leaving early.", 4,
                      "airplane", category="geo")
        heads, pubs = [], set()
        for it in (trip_news or {}).get(where) or []:
            h = _head(it)
            if where.lower() in h.lower() and SERIOUS.search(h) and not OLD.search(h) and _fresh(it, now, 30):
                heads.append(h)
                pubs.add(_pub(it))
        if len(pubs) >= FC["trip_news_outlets"]:
            a.add(f"trip-news-{_hid(where)}", 24, f"News where {who} is: {where}"[:90],
                  f"{heads[0][:180]}. Several outlets are reporting this. Message {who} to check they are safe, and look at "
                  "smartraveller.gov.au for advice.", 3, "airplane", category="geo")
    return a.out


# ---------- 7. Space weather (NOAA Space Weather Prediction Center scales, free, no key) ----------
SWPC = "https://services.swpc.noaa.gov/products/noaa-scales.json"


def fetch_space_weather():
    return parse_space_weather(get_json(SWPC, timeout=20))


def parse_space_weather(d):
    """NOAA scales: key '0' is now, '1'-'3' are today's and the next two days' forecast (UTC dates).
    G = geomagnetic storm (1-5), R = radio blackout, S = solar radiation storm. Forecasts give probabilities,
    not a scale, for R and S."""
    def num(x):
        try:
            return int(x)
        except (TypeError, ValueError):
            return 0
    now = d.get("0") or {}
    fc = [d.get(k) or {} for k in ("1", "2", "3")]
    g_fc = [num((f.get("G") or {}).get("Scale")) for f in fc]
    g_max = max(g_fc or [0])
    return {"g_now": num((now.get("G") or {}).get("Scale")), "r_now": num((now.get("R") or {}).get("Scale")),
            "s_now": num((now.get("S") or {}).get("Scale")),
            "g_forecast": g_max,
            # first forecast day reaching the highest level, so an alert can say when
            "g_forecast_date": next((f.get("DateStamp") for f, g in zip(fc, g_fc) if g == g_max and g > 0), None),
            "s_forecast_prob": max([num((f.get("S") or {}).get("Prob")) for f in fc] or [0]),
            "stamp": f"{now.get('DateStamp', '')} {now.get('TimeStamp', '')}".strip()}


def _when(date_stamp, now):
    """'later today', 'tomorrow' or a weekday name for a forecast date (NOAA days run on UTC)."""
    try:
        day = datetime.strptime(date_stamp, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return "in the next few days"
    today = now.astimezone(ADL).date()
    if day <= today:
        return "later today"
    if day == today + timedelta(days=1):
        return "tomorrow"
    return f"around {day.strftime('%A')}"


def space_alerts(sw, state, now, first_run):
    """Pushed only when space weather is strong enough to disrupt Starlink (and other satellite services) or
    Australian power and phone networks:
    - severe (G4) or extreme (G5) geomagnetic storms, now or forecast: NOAA's own impact notes for these levels
      include power-grid voltage problems and protection trips, satellite tracking problems and GPS errors for hours;
    - severe (S4) or extreme (S5) solar radiation storms, now: satellite electronics and orientation problems.
    Weaker storms and radio blackouts (R scale: short-wave radio on the sunlit side, not Starlink or the grid) are
    kept in latest.json / brief.json for the page and digest only."""
    a = Alerts(state, now, first_run)
    if not sw:
        return a.out
    g_now, g = sw.get("g_now") or 0, max(sw.get("g_now") or 0, sw.get("g_forecast") or 0)
    if g >= FC["space_g_alert"]:
        size = "extreme" if g == 5 else "severe"
        if g_now >= FC["space_g_alert"]:
            title, lead = "happening now", f"An {size} solar storm is happening now." if g == 5 else \
                f"A {size} solar storm is happening now."
        else:
            w = _when(sw.get("g_forecast_date"), now)
            title, lead = f"expected {w}", f"{'An' if g == 5 else 'A'} {size} solar storm is expected {w}. It may hit " \
                "less hard than forecast."
        a.add(f"space-g{g}", 48, f"Solar storm {title} (level {g} of 5)",
              f"{lead} It can make Starlink and other satellite internet slow or drop out, throw GPS off by a lot, and "
              "in a big one strain the power grid and cause outages. Phones and MeshCore usually keep working. Charge "
              "phones, power banks and radios, and do not rely on GPS alone if driving somewhere new.",
              4 if g == 5 else 3, "sunny", category="cyber")
    s = sw.get("s_now") or 0
    if s >= FC["space_s_alert"]:
        a.add(f"space-s{s}", 48, f"Radiation storm from the sun (level {s} of 5)",
              f"{'An extreme' if s == 5 else 'A severe'} radiation storm from the sun is hitting satellites now. Starlink "
              "and other satellite internet, and GPS, may drop out or be unreliable for a day or more. It is not a health "
              "risk on the ground. Charge phones and power banks, and use calls, texts or MeshCore if the internet drops.",
              4 if s == 5 else 3, "sunny", category="cyber")
    return a.out


# ---------- 8. Bird flu in Australian poultry; fruit fly in SA (pushed only if the family keeps animals / fruit) ----------
H5 = re.compile(r"\b(H5N1|H5\w*|H7\w*|bird flu|avian (influenza|flu))\b", re.I)
AU_PLACE = re.compile(r"\b(Australia\w*|Victoria\w*|NSW|New South Wales|Queensland|Tasmania\w*|South Australia\w*|Adelaide|"
                      r"Western Australia|WA\b|ACT\b)", re.I)
DETECT = re.compile(r"\b(detected|confirmed|outbreak|found|cases?|spread|arrives?|reache[sd])\b", re.I)
FLY = re.compile(r"fruit fl(y|ies)", re.I)
FLY_SA = re.compile(r"\b(Adelaide|South Australia\w*|SA\b|Riverland|PIRSA)\b", re.I)


def biosecurity_alerts(news, private, state, now, first_run):
    a = Alerts(state, now, first_run)
    if private.get("animals"):
        for it in _items(news, "avian_au"):
            h = _head(it)
            if H5.search(h) and AU_PLACE.search(h) and DETECT.search(h) and not OLD.search(h) and _fresh(it, now, 72):
                a.add("bio-birdflu", 24 * 7, "Bird flu found in Australian birds",
                      f"{h[:180]}. Keep your birds away from wild birds and their droppings (cover feed and water), wash "
                      "hands after handling them, and report sick or dead birds to the Emergency Animal Disease Hotline "
                      "1800 675 888.", 3, "chicken", category="bio")
                break
    if private.get("fruit_trees"):
        for it in _items(news, "fruitfly_sa"):
            h = _head(it)
            if FLY.search(h) and FLY_SA.search(h) and DETECT.search(h) and not OLD.search(h) and _fresh(it, now, 96):
                a.add("bio-fruitfly", 24 * 7, "Fruit fly outbreak in SA",
                      f"{h[:180]}. Check the PIRSA outbreak map (pir.sa.gov.au) to see if home is in a zone. If it is, do not "
                      "move home-grown fruit or vegetables out of it, and pick up fallen fruit.", 3, "cherries", category="supply")
                break
    return a.out


# ---------- Helpers and the one entry point run.py calls ----------
def _rss(q, limit):
    from sources import parse_rss  # local import: sources pulls in heavy optional parts
    return parse_rss(http_get(GNEWS.format(q=urllib.parse.quote(q)), timeout=20), limit=limit)


def run(news, loc, outlook, us_adv, state, now, first_run, health):
    """All family checks. Each part is isolated so one failure never stops the rest. Returns (alerts, public_summary)."""
    alerts, summary = [], {}
    private = PRIVATE

    def part(name, fn):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            health[f"family_{name}"] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
            return None

    mine = part("breach", lambda: breach_alerts(news, private.get("services") or [], state, now, first_run)) or []
    alerts += part("heat", lambda: heat_alerts(outlook, state, now, first_run)) or []
    alerts += part("school", lambda: school_alerts((loc or {}).get("fire_danger"), state, now, first_run)) or []
    alerts += part("health", lambda: health_alerts(news, state, now, first_run)) or []
    meds = private.get("medicines") or []
    if meds:
        mine += part("medicine", lambda: medicine_alerts(fetch_medicine_news(meds), state, now, first_run)) or []
    trips = active_trips(private.get("trips"), now)
    if trips:
        mine += part("travel", lambda: travel_alerts(trips, fetch_trip_news(trips), us_adv, state, now, first_run)) or []
    for a in mine:  # these reveal the family's own details: run.py keeps them out of the public alert log
        a["private"] = True
    alerts += mine
    sw = part("space", fetch_space_weather)
    if sw is not None:
        health["space_weather"] = {"ok": True}
        summary["space_weather"] = sw
        alerts += part("space_alerts", lambda: space_alerts(sw, state, now, first_run)) or []
    alerts += part("biosecurity", lambda: biosecurity_alerts(news, private, state, now, first_run)) or []
    return alerts, summary
