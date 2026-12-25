"""What could be hacked next in Australia: a weekly forecast by kind of organisation, checked against what happens.

  1. victims()   - reads the cyber headline ledger, the event journal and the confirmed small-hacks list and keeps one
                   row per Australian organisation hacked: name, sector, date, and the shared supplier it came through.
  2. chance()    - from each sector's recent pace (newer hacks count more), the chance that at least one more
                   organisation of that kind is reported hacked in the next 7 days.
  3. track       - one forecast a day is written down, and 7 days later (plus a day for late news) it is marked right
                   or wrong, next to a simple guess that ignores the recent pace. If we do not beat it, the page says so.

It forecasts KINDS of organisation, never "company X will be hacked". It never pushes an alert. The analysis run adds
its own few specific predictions (status.json "predictions", kept and marked by tools/save_analysis.py).
Pure functions, tested offline.
"""
import json
import math
import re
from datetime import datetime, timedelta
from pathlib import Path

import auhacks
import family
from common import iso

REG = json.loads((Path(__file__).resolve().parent / "au_orgs.json").read_text())
SECTORS = REG["sectors"]
ORG_RX = {n: re.compile(r"(?<![\w-])(?:" + v[2] + r")(?!\w)", re.I) for n, v in REG["orgs"].items()}
SUPPLIER_RX = {n: re.compile(r"\b(?:" + v["re"] + r")\b", re.I) for n, v in REG["suppliers"].items()}
SECTOR_RX = {k: re.compile(r"\b(?:" + v["words"] + r")\b", re.I) for k, v in SECTORS.items() if v["words"]}

SINCE = "2026-11-15T00:00:00Z"  # when the cyber headline ledger began to cover Australia
HORIZON = 7        # days ahead
HALF_LIFE = 7      # days: how fast an old hack stops counting towards the pace
PRIOR_RATE = 0.03  # hacks a day per sector assumed before seeing any (about one a month)
WAVE_DAYS = 3      # how many days of evidence that assumption is worth for Australia as a whole
PRIOR_DAYS = 10    # how many days of evidence the country-wide pace is worth for one sector
GRACE = 1          # extra days before marking, for news that arrives late
FORGET = 60        # days after which a new hack at the same organisation counts again

# The organisation is mentioned but is not the one hacked, or was not hacked at all.
NOT_VICTIM = re.compile(
    r"\b(rivals?|boost|bonanza|boon|benefit\w*|pockets|swamped|surges? following|stress[- ]test\w*|class[- ]actions?|court|"
    r"judge|cases?|fined?|fines|penalty|penalt\w+|not (a |been )?(hack|cyber|affected|impacted)\w*|unaffected|rul(es?|ed|ing) out|"
    r"fend(s|ed) off|no (sign|evidence) of (a )?(hack|cyber|breach)|glitch|gives away|cancel leave|prepar\w+|warns? of|"
    r"emails reveal|sales|donations|suspend\w* .{0,30}(precaution|fears)|fears|switched off on purpose|was a fault|not hacked|shuts? .{0,25}precaution)\b", re.I)
NEAR = 75  # characters: the hack words must be close to the name


def org(text):
    """The listed organisation this text names first, or None."""
    hits = sorted((m.start(), n) for n, r in ORG_RX.items() if (m := r.search(text or "")))
    return hits[0][1] if hits else None


def canonical(name):
    """One name per organisation ("Australia's Home Affairs Department" and "Home Affairs" are the same)."""
    return org(name) or re.sub(r"^Australia(n|['’]s)\s+|\s+(Holdings|Limited|Ltd|Group)\b.*$", "", name or "").strip()


def sector_of(name, text=""):
    if name in REG["orgs"]:
        return REG["orgs"][name][0]
    for t in (name, text):
        hit = next((k for k, r in SECTOR_RX.items() if r.search(t or "")), None)
        if hit:
            return hit
    return "other"


def supplier(text):
    return next((n for n, r in SUPPLIER_RX.items() if r.search(text or "")), None)


def named_victims(title, curated=False):
    """Listed organisations a headline says were hacked."""
    if NOT_VICTIM.search(title) or (not curated and (title.rstrip().endswith("?") or family.OLD.search(title))):
        return []
    out = []
    for n, r in ORG_RX.items():
        for m in r.finditer(title):
            around = title[max(0, m.start() - NEAR):m.end() + NEAR]
            if curated or family.HACK.search(around):
                out.append(n)
                break
    return out


def _at(s):
    return datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def _first(reports):
    """The first report that counts: a checked one, or one with a second report within 3 days (a lone early mention
    does not set the date)."""
    reports = sorted(reports)
    for i, (at, sure, text, link) in enumerate(reports):
        if sure or (i + 1 < len(reports) and _at(reports[i + 1][0]) - _at(at) <= timedelta(days=3)):
            return at, text, link
    return None


def victims(store, ledger, events, hacks, now, checked=None, cleared=()):
    """Update the list of Australian organisations hacked. A listed organisation needs two reports (or one from the
    analysis's own checked events, or a confirmed small hack); its date is that of the first report.
    checked: hacks the analysis verified on a public register or official notice (status.json "hacked_orgs"), for the ones
    our news searches miss. cleared: names found not to have been hacked after all; they are left out for good."""
    seen = {}
    def add(name, at, text, sure, sec=None, link=""):
        if at > iso(now):
            return
        s = seen.setdefault(name, {"reports": [], "sector": sec or sector_of(name, text), "via": None})
        s["reports"].append((at, sure, text, link))
        s["via"] = s["via"] or (sup if (sup := supplier(text)) and sup != name else None)
    for r in ledger or []:
        if r.get("kind") == "attack":
            for n in named_victims(r["title"]):
                add(n, r["at"], r["title"], False, link=r.get("link") or "")
    for e in events or []:
        if e.get("scenario") in ("cyber", "ausinfra", "ai") and e.get("date"):
            for n in named_victims(e["title"], curated=True):
                if family.HACK.search(e["title"]):
                    add(n, e["date"][:10] + "T00:00:00Z", e["title"], True)
    for h in hacks or []:
        if h.get("confirmed") and h.get("kind") != "ransomware claim" and not auhacks.not_a_new_hack(h.get("title", "")):
            n = canonical(h["name"])
            if n and n.split()[0].lower() not in auhacks.GENERIC and (n not in REG["suppliers"] or n in REG["orgs"]):
                add(n, h["first_seen"], h.get("title", ""), True, link=h.get("link") or "")
    for c in checked or []:
        if isinstance(c, dict) and c.get("name") and c.get("sector") in SECTORS and re.match(r"2\d{3}-\d\d-\d\d$", str(c.get("date"))):
            n = canonical(str(c["name"]))[:60]
            add(n, c["date"] + "T00:00:00Z", str(c.get("note") or f"{n} hacked"), True, sec=c["sector"], link=str(c.get("url") or ""))
            seen.get(n, {})["via"] = str(c["via"])[:40] if c.get("via") else seen.get(n, {}).get("via")
    rows = {v["name"]: v for v in store or []}
    for n, s in seen.items():
        first = _first(s["reports"])
        if not first:
            continue
        s["at"], s["title"], s["link"] = first
        old = rows.get(n)
        if old and _at(s["at"]) - _at(old["last_at"]) <= timedelta(days=FORGET):
            old["via"] = old.get("via") or s["via"]
            if s["at"] < old["at"]:
                old["at"] = s["at"]
            continue
        rows[n] = {"name": n, "sector": s["sector"], "big": bool(REG["orgs"].get(n, [0, False])[1]), "at": s["at"],
                   "last_at": s["at"], "via": s["via"], "title": s["title"][:160], "link": s["link"]}
    return sorted((v for v in rows.values() if v["name"] not in cleared and _at(v["at"]) >= now - timedelta(days=400)), key=lambda v: v["at"])


def _pace(dates, now, since, half_life):
    """(weighted hacks, weighted days watched): newer days count more."""
    k = math.log(2) / half_life
    days = max(0.0, (now - since).total_seconds() / 86400)
    return (sum(math.exp(-k * (now - d).total_seconds() / 86400) for d in dates if since <= d <= now),
            (1 - math.exp(-k * days)) / k)


def chance(dates, now, since, prior, half_life=HALF_LIFE, prior_days=PRIOR_DAYS, horizon=HORIZON):
    """Chance (0-1) of at least one more in the horizon. prior: the pace (a day) assumed before this sector's own
    evidence, worth prior_days of watching."""
    seen, exposure = _pace(dates, now, since, half_life)
    return 1 - math.exp(-(prior * prior_days + seen) / (prior_days + exposure) * horizon)


def _groups(vs):
    g = {k: [] for k in SECTORS}
    for v in vs:
        g.setdefault(v["sector"], []).append(v)
    g["big"] = [v for v in vs if v.get("big")]
    return g


def predict(vs, now, since, half_life=HALF_LIFE, prior_days=PRIOR_DAYS):
    """{sector: chance}, using only what was known at `now`. "big" is any household name, whatever its sector.
    A wave lifts every sector: each one starts from an equal share of the pace across all of them, then moves
    towards its own record. (Without this a sector not hit yet was given under 10% and was then hit 43% of the time.)"""
    known = [v for v in vs if _at(v["at"]) <= now]
    seen, exposure = _pace([_at(v["at"]) for v in known], now, since, half_life)
    n = len(SECTORS)
    share = (PRIOR_RATE * n * WAVE_DAYS + seen) / (WAVE_DAYS + exposure) / n
    return {k: min(0.95, max(0.02, chance([_at(v["at"]) for v in rows], now, since, share, half_life, prior_days)))
            for k, rows in _groups(known).items()}


def base_rate(vs, now, since):
    """The simple guess to beat: every sector's long-run average pace, with no extra weight on recent hacks."""
    return predict(vs, now, since, half_life=3650)


def happened(vs, sector, start, end):
    return [v["name"] for v in _groups(vs).get(sector, []) if start < _at(v["at"]) <= end]


def mark(track, vs, now):
    """Mark forecasts whose week is over. A forecast is never changed after it is written, only marked."""
    for f in track:
        end = _at(f["at"]) + timedelta(days=HORIZON)
        if "hit" not in f and now >= end + timedelta(days=GRACE):
            f["hit"] = {k: happened(vs, k, _at(f["at"]), end) for k in f["p"]}
    return track


def record(track):
    """How good the marked forecasts were. brier: 0 is perfect, 0.25 is a coin toss."""
    ours, base, bins = [], [], {}
    for f in track:
        for k, names in (f.get("hit") or {}).items():
            y = 1.0 if names else 0.0
            ours.append((f["p"][k] - y) ** 2)
            base.append((f["base"][k] - y) ** 2)
            b = "high" if f["p"][k] >= 0.6 else "mid" if f["p"][k] >= 0.3 else "low"
            n, h, s = bins.get(b, (0, 0, 0.0))
            bins[b] = (n + 1, h + int(y), s + f["p"][k])
    if not ours:
        return {"marked": 0}
    return {"marked": len(ours), "days": sum(1 for f in track if f.get("hit")), "brier": round(sum(ours) / len(ours), 3),
            "simple_guess_brier": round(sum(base) / len(base), 3),
            "bands": {b: {"n": n, "came_true_pct": round(100 * h / n), "we_said_pct": round(100 * s / n)}
                      for b, (n, h, s) in bins.items()}}


def word(p):
    return "Very likely" if p >= 0.8 else "Likely" if p >= 0.55 else "Possible" if p >= 0.25 else "Lower"


def build(vs, track, now, since):
    """The forecast for the page and the analysis. Adds today's forecast to the track (one a day)."""
    p, base = predict(vs, now, since), base_rate(vs, now, since)
    week_ago = predict(vs, now - timedelta(days=7), since) if now - timedelta(days=7) > since else {}
    mark(track, vs, now)
    if not track or _at(track[-1]["at"]) <= now - timedelta(hours=23, minutes=30):
        track.append({"at": iso(now), "p": {k: round(v, 3) for k, v in p.items()},
                      "base": {k: round(v, 3) for k, v in base.items()}})
    recent = [v for v in vs if _at(v["at"]) >= now - timedelta(days=21)]
    groups, rows = _groups(recent), []
    suppliers = {}
    for v in recent:
        if v.get("via"):
            suppliers.setdefault(v["via"], []).append(v["name"])
    for k, meta in SECTORS.items():
        hit = sorted(groups.get(k, []), key=lambda v: v["at"], reverse=True)
        in7 = [v for v in hit if _at(v["at"]) >= now - timedelta(days=7)]
        why = [f"{len(hit)} hacked in the last 3 weeks, {len(in7)} of them in the last 7 days." if hit
               else "None that we know of in the last 3 weeks."]
        for s, names in suppliers.items():
            if k in REG["suppliers"].get(s, {}).get("sectors", []):
                why.append(f"{s} ({REG['suppliers'][s]['what']}) was hacked and exposed {', '.join(names[:4])}. "
                           "Other businesses using it may still come forward.")
        rows.append({"key": k, "name": meta["name"], "chance_pct": round(p[k] * 100), "word": word(p[k]),
                     "week_ago_pct": round(week_ago[k] * 100) if k in week_ago else None, "why": why,
                     "recent": [{"name": v["name"], "date": v["at"][:10], "via": v.get("via"), "link": v.get("link")}
                                for v in hit[:6]], "action": meta["action"]})
    rows.sort(key=lambda r: -r["chance_pct"])
    return {"generated_at": iso(now), "horizon_days": HORIZON,
            "until": iso(now + timedelta(days=HORIZON)), "since": iso(since),
            "big_name": {"chance_pct": round(p["big"] * 100), "word": word(p["big"]),
                         "recent": [{"name": v["name"], "date": v["at"][:10]} for v in
                                    sorted(groups["big"], key=lambda v: v["at"], reverse=True)[:6]]},
            "sectors": rows, "victims_total": len(vs), "record": record(track),
            "note": "Chance that at least one more organisation of this kind in Australia is reported hacked in the next "
                    "7 days, from the recent pace of reports. It cannot say which company. A low number is not an all-clear: in "
                    "tests on Nov-Dec 2026, kinds of organisation rated low were hit more often than the number said."}


def update(store, ledger, events, hacks, now, status=None):
    """One check: refresh the list of hacked organisations, mark old forecasts, write today's. Returns (store, forecast)."""
    store = store or {}
    status = status or {}
    cleared = sorted({*(store.get("cleared") or []), *(canonical(str(n)) for n in status.get("not_hacked") or [])})
    vs = victims(store.get("victims"), ledger, events, hacks, now, status.get("hacked_orgs"), cleared)
    track = store.get("track") or []
    out = build(vs, track, now, _at(SINCE))
    return {"generated_at": iso(now), "victims": vs, "cleared": cleared, "track": track[-400:]}, out
