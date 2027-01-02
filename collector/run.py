"""Early Warning collector: fetch sources, detect alerts, push to ntfy, write data for the analysis run.

Run every 15 minutes by GitHub Actions. Use --dry-run to skip pushes.
"""
import argparse
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import os
import re
import subprocess
import threading
import urllib.parse
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import CONFIG, DATA_ROOT, acsc_items, ROOT, channel_list, channel_ready, channel_value, append_jsonl, iso, load_json, now_utc, push, save_json  # noqa: E402
from rules import baseline, extra_metrics, evaluate, watch_list  # noqa: E402
from sources import fetch_all  # noqa: E402
import precursors  # noqa: E402
import flash  # noqa: E402
import maritime  # noqa: E402
import home  # noqa: E402
import family  # noqa: E402
import localsa  # noqa: E402
import foresight  # noqa: E402
import campaigns  # noqa: E402
import forecast  # noqa: E402
import satellites  # noqa: E402
import incidents  # noqa: E402
import auhacks  # noqa: E402
import asx  # noqa: E402
import shocks  # noqa: E402
import chan  # noqa: E402
import walocal  # noqa: E402

SERIES_DIR = DATA_ROOT / "data" / "series"


def load_series(now, days=16):
    rows, cutoff = [], iso(now - timedelta(days=days))
    for p in sorted(SERIES_DIR.glob("*.jsonl"))[-2:]:
        for line in p.read_text().splitlines():
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if r.get("ts", "") >= cutoff:
                rows.append(r)
    return rows


def alert_id(alert, now):
    """Stable id used to link a phone notification to its row on the family page."""
    base = alert.get("id") or alert.get("key") or "alert"
    base = re.sub(r"[^A-Za-z0-9-]+", "-", str(base)).strip("-")[:50] or "alert"
    return base if base[:8].isdigit() else f"{now:%Y%m%dT%H%M}-{base}"


def map_point(alert):
    """(lat, lon) of a fire or other place an alert is about, or None. Fire locations come from the public CFS feed."""
    m = alert.get("map")
    try:
        lat, lon = float(m["lat"]), float(m["lon"])
    except (TypeError, KeyError, ValueError):
        return None
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


def map_url(pt):
    """Google Maps pin for a place. The phone's own blue dot shows where you are, and the place card gives the drive time.
    The comma is encoded because ntfy separates action fields with commas."""
    return f"https://www.google.com/maps/search/?api=1&query={pt[0]:.5f}%2C{pt[1]:.5f}"


def click_url(alert, channel=None):
    """Tapping a notification opens the family page at that alert. The title and message ride along in the link
    so the page can show it at once, even before GitHub Pages has published the latest data. The WA channel opens
    the WA family's own page."""
    base = CONFIG["wa"]["board_url"] if channel == "wa" else CONFIG["board_url"]
    c = alert.get("click")
    if isinstance(c, str) and c.startswith(base):
        return c
    q = {"alert": alert.get("id", ""), "t": alert.get("title", "")[:120],
         "m": alert.get("message", "")[:700], "p": alert.get("priority", 3)}
    pt = map_point(alert)
    if pt:  # the family page draws a map of the fire for the tapped alert
        q.update(lat=f"{pt[0]:.5f}", lon=f"{pt[1]:.5f}")
    q = urllib.parse.urlencode(q)
    return f"{base}?{q}#alerts"


def send(alert, dry_run):
    alert.setdefault("id", alert_id(alert, now_utc()))
    sent = {}
    pt = map_point(alert)
    for ch in alert["channels"]:
        sent[ch] = push(ch, alert["title"], alert["message"], priority=alert.get("priority", 3),
                        tags=alert.get("tags"), click=click_url(alert, ch),
                        actions=[("Map", map_url(pt))] if pt else None, dry_run=dry_run)
    return sent


WA_SYSTEM_NOTES = ("weekly-ok", "drill")  # the WA family also gets the Sunday "System OK" note and the drill


def wa_wanted(alert):
    """Should a collector alert also go to the WA family's channel? Yes for anything national (cyber, outages,
    Australian hacks, shocks, cables, health and disaster alerts); no for SA-only alerts (CFS, SA grid, SA Health,
    the Hills forecast), the SA family's private alerts and system notes about feeds."""
    if not channel_ready("wa") or alert.get("private") or alert.get("sa_only"):
        return False
    if alert.get("category") == "system" and alert.get("key") not in WA_SYSTEM_NOTES:
        return False
    return True


def with_wa(channels, alert):
    """Analysis alerts: the WA family gets the confirmed ones (Confirmed-only channel, or 'both') and any the analysis
    sends to 'wa' itself, unless the alert is marked sa_only or "wa": false."""
    chs = list(channels)
    if "wa" in chs or not channel_ready("wa") or alert.get("sa_only") or alert.get("wa") is False:
        return chs
    if alert.get("wa") is True or "reactive" in chs:
        chs.append("wa")
    return chs


def sa_only(alerts):
    """Mark alerts that are about SA alone, so they never reach the WA channel."""
    for a in alerts:
        a["sa_only"] = True
    return alerts


_RELAY_LOCK = threading.Lock()  # the outbox watcher and the end-of-check relay never deliver at the same time


def relay_outbox(now, dry_run):
    """Alerts written by the Claude analysis run land in alerts/outbox/*.json; push them and archive."""
    with _RELAY_LOCK:
        return _relay_all(now, dry_run)


def _relay_all(now, dry_run):
    out = []
    outbox, sent_dir = DATA_ROOT / "alerts" / "outbox", DATA_ROOT / "alerts" / "sent"
    sent_dir.mkdir(parents=True, exist_ok=True)
    for p in sorted(outbox.glob("*.json")):
        if (sent_dir / p.name).exists() or (sent_dir / (p.stem + ".invalid.json")).exists():
            # Already handled: a copy came back when the data branch was merged. Never send it twice.
            print(f"outbox: {p.name} was already handled; removed the leftover copy")
            p.unlink()
            continue
        try:
            a = _relay_one(p, sent_dir, now, dry_run)
        except Exception as e:  # noqa: BLE001 - one bad file must never stop the collector or the other alerts
            print(f"outbox: could not handle {p.name}: {type(e).__name__}: {e}")
            try:
                p.rename(sent_dir / (p.stem + ".invalid.json"))
            except OSError:
                pass
            continue
        if a:
            out.append(a)
    return out


RETRY_HOURS = 6  # keep trying an undelivered alert for this long, then file it as undelivered


def _relay_one(p, sent_dir, now, dry_run):
    """Deliver one outbox file. Returns the alert once it is finished with (delivered, or given up on);
    returns None while it is still waiting for a retry. Unusable files are set aside as *.invalid.json."""
    try:
        a = json.loads(p.read_text())
    except (json.JSONDecodeError, UnicodeDecodeError):
        a = None
    if not isinstance(a, dict) or not str(a.get("title") or "").strip() or not str(a.get("message") or "").strip():
        print(f"outbox: {p.name} is not a usable alert (needs a title and a message); set aside")
        p.rename(sent_dir / (p.stem + ".invalid.json"))
        return None
    a["title"], a["message"] = str(a["title"]).strip(), str(a["message"]).strip()
    nb = a.pop("not_before", None)
    try:
        if nb and now < datetime.strptime(nb, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc):
            return None  # a timed repeat of an emergency alert: not due yet
    except (TypeError, ValueError):
        pass
    wanted = channel_list(a.get("channel") or "proactive")
    if a.get("source", "analysis") == "analysis":
        wanted = with_wa(wanted, a)  # confirmed national alerts from the analysis reach the WA family too
    a["channel"] = channel_value(wanted)
    done = [c for c in a.get("delivered") or [] if c in wanted]  # channels that got through on an earlier try
    try:
        a["priority"] = min(5, max(1, int(a.get("priority", 3))))
    except (TypeError, ValueError):
        a["priority"] = 3
    if not isinstance(a.get("tags"), list) or not a["tags"]:
        a["tags"] = ["memo"]
    a["tags"] = [str(t) for t in a["tags"]][:5]
    a["id"] = alert_id({"id": p.stem}, now)
    a["channels"] = [c for c in wanted if c not in done]
    result = send(a, dry_run)
    a["channels"] = wanted
    a["sent"] = {**{c: True for c in done}, **result}
    failed = [c for c in wanted if not a["sent"].get(c)]
    if failed and not dry_run:
        first = a.get("first_failed_at") or iso(now)
        age = now - datetime.strptime(first, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if age < timedelta(hours=RETRY_HOURS):
            delivered = [c for c in wanted if a["sent"].get(c)]
            if a.get("first_failed_at") != first or (a.get("delivered") or []) != delivered:
                keep = {k: v for k, v in a.items() if k not in ("channels", "sent", "id")}
                keep.update(first_failed_at=first, delivered=delivered)
                p.write_text(json.dumps(keep, indent=2) + "\n")  # written once, so retries do not create commits
            print(f"outbox: {p.name} not delivered to {', '.join(failed)}; will retry")
            return None
        a["undelivered"] = failed
        print(f"outbox: giving up on {p.name} after {RETRY_HOURS} h (not delivered to {', '.join(failed)})")
    a["sent_at"] = iso(now)
    a.setdefault("source", "analysis")
    a.pop("delivered", None)
    (sent_dir / p.name).write_text(json.dumps(a, indent=2) + "\n")
    p.unlink()
    return a


def queue_retry(alert, now):
    """A collector alert that did not reach every channel is put in the outbox so the relay keeps trying."""
    failed = [c for c in alert["channels"] if not alert["sent"].get(c)]
    if not failed:
        return None
    outbox = DATA_ROOT / "alerts" / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    p = outbox / f"{alert['id']}-retry.json"
    p.write_text(json.dumps({
        "channel": channel_value(failed), "title": alert["title"], "message": alert["message"],
        "priority": alert.get("priority", 3), "tags": alert.get("tags") or ["memo"], "source": "collector",
        "first_failed_at": iso(now)}, indent=2) + "\n")
    return p


WATCH_SECONDS = 60


def _git(*args, timeout=60):
    return subprocess.run(["git", "-C", str(DATA_ROOT), *args], capture_output=True, timeout=timeout)


def fetch_new_outbox():
    """Copy alert files that reached the live-data branch after this check started into the local outbox.
    Only those files are written, so the rest of the working copy (which the full check is still writing) is
    left alone. Returns how many were copied."""
    if _git("fetch", "-q", "origin", "live-data").returncode:
        return 0
    ls = _git("ls-tree", "--name-only", "FETCH_HEAD", "alerts/outbox/", timeout=30)
    sent_dir, n = DATA_ROOT / "alerts" / "sent", 0
    for path in ls.stdout.decode().split():
        name = Path(path).name
        local = DATA_ROOT / "alerts" / "outbox" / name
        if (not name.endswith(".json") or local.exists() or (sent_dir / name).exists()
                or (sent_dir / (local.stem + ".invalid.json")).exists()):
            continue
        blob = _git("show", f"FETCH_HEAD:{path}", timeout=30)
        if blob.returncode:
            continue
        local.parent.mkdir(parents=True, exist_ok=True)
        tmp = local.with_name(name + ".tmp")
        tmp.write_bytes(blob.stdout)
        tmp.replace(local)  # appears whole, never half-written
        n += 1
    return n


def watch_outbox(stop, dry_run, out):
    """Runs beside the full check (which takes several minutes): every minute, deliver alerts that the analysis
    or the collector has put in the outbox, so they are not held up until the check ends."""
    while True:
        try:
            fetch_new_outbox()
            if any((DATA_ROOT / "alerts" / "outbox").glob("*.json")):
                out += relay_outbox(now_utc().replace(second=0, microsecond=0), dry_run)
        except Exception as e:  # noqa: BLE001 - the watcher must never stop the check
            print(f"outbox watcher: {type(e).__name__}: {e}")
        if stop.wait(WATCH_SECONDS):
            return


def start_outbox_watch(dry_run):
    """Only in the workflow, where the live data is its own git checkout (EW_DATA); never on a local main."""
    if dry_run or DATA_ROOT == ROOT or not (DATA_ROOT / ".git").exists() or os.environ.get("EW_OUTBOX_WATCH") == "0":
        return None
    stop, out = threading.Event(), []
    t = threading.Thread(target=watch_outbox, args=(stop, dry_run, out), daemon=True)
    t.start()
    return stop, t, out


def stop_outbox_watch(watch):
    """Stop the watcher and return the alerts it delivered."""
    if not watch:
        return []
    stop, t, out = watch
    stop.set()
    t.join(timeout=150)
    if t.is_alive():
        print("outbox watcher did not stop in time")
    return list(out)


def summarise(results, health, anomalies, now):
    us = results.get("us_advisories") or {}
    au_rel = set(CONFIG["au_relevant_countries"])
    day_ago = (now - timedelta(days=1)).timestamp() * 1000
    return {
        "generated_at": iso(now),
        "source_health": health,
        "aircraft": {"anomalies": anomalies, "detail": results.get("aircraft")},
        "us_level4": sorted(c for c, a in us.items() if a["level"] == 4),
        "us_levels_au_relevant": {c: us[c]["level"] for c in sorted(us) if c in au_rel},
        "us_departure_orders": sorted(c for c, a in us.items() if a["departure"]),
        "uk_recent_updates": (results.get("uk_advice") or [])[:10],
        "gdacs_current_orange_red": [d for d in (results.get("gdacs") or []) if d["current"] and d["alert"] in ("Orange", "Red")],
        "quakes_m6_24h": [q for q in (results.get("usgs") or []) if (q["mag"] or 0) >= 6 and (q["time"] or 0) >= day_ago],
        "who_latest": (results.get("who") or [])[:8],
        "acsc_latest": acsc_items(results.get("acsc"))[:6],
        "cisa_latest": sorted(results.get("cisa") or [], key=lambda a: "/ics-advisories/" in (a.get("link") or ""))[:8],  # alerts and joint advisories before product bulletins
        "markets": results.get("markets"),
        "telecom": (results.get("telecom") or {}).get("networks"),
        "analyst_latest": (results.get("analysts") or {}).get("feeds"),
        "gps_jamming": (results.get("gps") or {}).get("regions"),
        "navwarn": results.get("navwarn"),
        "internet_countries": (results.get("internet") or {}).get("countries"),
        "news_watch": (results.get("news_watch") or {}).get("watch"),
        "sectors": (results.get("sectors") or {}).get("baskets"),
        "cyber": results.get("cyber"),
    }


def load_jsonl(path):
    p = DATA_ROOT / path
    if not p.exists():
        return []
    out = []
    for line in p.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def recent_titles(items, now, hours):
    out = []
    for it in items:
        try:
            dt = parsedate_to_datetime(it.get("date") or "")
        except (TypeError, ValueError):
            continue
        if dt and dt.tzinfo and now - dt <= timedelta(hours=hours):
            out.append(it.get("title", ""))
    return out


CABLE_DAMAGE = r"\b(cut|severed?|damaged?|sabotaged?|snapped|broken|breaks?|fault|outage|disrupt\w*|ruptured?)\b"
CABLE_NOT_NEWS = r"\b(jailed|jails|convict\w*|sentenced|trial|court|anniversary|route|plans?|planned|proposed|to build|contract|funding)\b"
POWER_WORDS = (r"without power|blackouts?|power cuts?|power (is |was )?out\b|los(e|t|es) power|"
               r"(power|electricity|SA Power Networks)\b.*\boutages?|\boutages?\b.*\b(power|electricity|SA Power Networks)")
SA_WORDS = r"SA Power|South Australia\w*|Adelaide|\bSA\b"


def headline(item):
    """A Google News title without its trailing ' - Publisher', so a publisher's name never counts as a match."""
    t = item.get("title", "")
    return t.rsplit(" - ", 1)[0] if " - " in t else t


def power_reports(items):
    """Headlines that report a power outage in South Australia (both the place and the outage must be in the headline)."""
    out = []
    for i in items or []:
        t = headline(i)
        if re.search(POWER_WORDS, t, re.I) and re.search(SA_WORDS, t):
            out.append(t[:140])
    return out[:3]


def cable_alerts(mar, state, now, first_run, telecom=None, news=None):
    """Two stages. WATCH: a vessel from a flag of interest loitering over an Australian cable corridor goes on a
    watch list (dashboard only, no phone alert). ESCALATE: if a watched vessel was seen in the last 12 hours AND
    there is a comms symptom (an Australian carrier down 10%+, or reports of cable damage near Australia),
    send one alert."""
    mc = CONFIG["maritime"]
    regions = {z["key"]: z["region"] for z in mc["zones"]}
    names = {z["key"]: z["name"] for z in mc["zones"]}
    watch = state.setdefault("cable_watch", {})
    for v in (mar or {}).get("loitering", []):
        if v["of_interest"] and regions.get(v["zone"]) == "Australia" and v["minutes"] >= mc["alert_minutes"]:
            w = watch.setdefault(str(v["mmsi"]), {"first": iso(now)})
            w.update({"last": iso(now), "name": v["name"] or str(v["mmsi"]), "flag": v["flag"], "zone": names[v["zone"]],
                      "minutes": v["minutes"]})
    cutoff = iso(now - timedelta(hours=12))
    for m in [m for m, w in watch.items() if w["last"] < cutoff]:
        del watch[m]
    if not watch:
        return []
    symptoms = []
    for name, row in (telecom or {}).items():
        d = [row[ds]["drop_pct"] for ds in ("ping-slash24", "bgp") if isinstance(row.get(ds), dict)
             and row[ds].get("drop_pct") is not None and (row[ds].get("baseline") or 0) >= 50]
        if d and max(d) >= mc.get("comms_drop_pct", 10):
            symptoms.append(f"{name} network down about {round(max(d))}%")
    for it in ((news or {}).get("cables") or {}).get("items", []):
        t = it.get("title", "").rsplit(" - ", 1)[0]
        # must report damage to a communications cable, not merely mention one (e.g. plans for a new power cable)
        if (re.search(r"\bcables?\b", t, re.I) and re.search(CABLE_DAMAGE, t, re.I) and not re.search(CABLE_NOT_NEWS, t, re.I)
                and re.search(r"Australia|Australian|Pacific|Sydney|Perth|Darwin|Tasmania|Indonesia|Singapore|Guam", t)):
            symptoms.append(f"report: {t[:90]}")
            break
    if not symptoms:
        return []
    cd = state.setdefault("cooldown", {})
    last = cd.get("cable-escalation")
    if last and now - datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) < timedelta(hours=12):
        return []
    cd["cable-escalation"] = iso(now)
    if first_run:
        return []
    v = sorted(watch.values(), key=lambda w: w["last"])[-1]
    return [{"key": "cable-escalation", "channels": ["proactive"], "category": "cyber",
             "title": "UNCONFIRMED: possible undersea cable incident",
             "message": (f"{v['flag']}-flagged vessel {v['name']} loitered in the {v['zone']}, and now: {'; '.join(symptoms[:2])}. "
                         "Internet and phone services may be disrupted; keep phones charged and some cash on hand.")[:390],
             "priority": 4, "confirmed": False, "tags": ["anchor"]}]


CRITICAL_FEEDS = {
    "cfs": ("CFS bushfire warnings", "Check cfs.sa.gov.au or the Alert SA app for bushfire warnings until it is back."),
    "fdr": ("fire danger ratings and fire bans", "Check cfs.sa.gov.au for today's fire danger rating until it is back."),
    "telecom": ("the phone network outage monitor", "Phone and internet outage alerts may not arrive until it is back."),
}
FEED_DOWN_AFTER = timedelta(minutes=60)


def source_alerts(health, loc, state, now, first_run):
    """A quiet 'System check' note when a feed the family relies on has been unreadable for an hour, and one
    more when it returns. Short blips say nothing."""
    sm = (loc or {}).get("summary") or {}
    ok = {"cfs": bool(sm.get("cfs_feed_ok")), "fdr": bool(sm.get("fire_danger_ok")),
          "telecom": bool((health.get("telecom") or {}).get("ok"))}
    down = state.setdefault("feed_down", {})
    out = []

    def note(key, title, message, tag):
        if not first_run:
            out.append({"key": key, "channels": ["proactive"], "category": "system", "title": title, "message": message,
                        "priority": 2, "confirmed": True, "tags": [tag]})

    for key, (name, advice) in CRITICAL_FEEDS.items():
        rec = down.get(key)
        if ok[key]:
            if rec and rec.get("alerted"):
                note(f"feed-up-{key}", f"System check: {name} working again"[:90],
                     f"Early Warning can read {name} again. Alerts that depend on it are back to normal.", "white_check_mark")
            down.pop(key, None)
            continue
        rec = down.setdefault(key, {"since": iso(now)})
        since = datetime.strptime(rec["since"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if not rec.get("alerted") and now - since >= FEED_DOWN_AFTER:
            rec["alerted"] = iso(now)
            note(f"feed-down-{key}", f"System check: {name} not updating"[:90],
                 f"Early Warning has not been able to read {name} for about an hour, so it cannot warn you from that source. {advice}",
                 "wrench")
    return out


def local_alerts(loc, state, now, first_run):
    """Bushfire emergency warnings, extreme fire danger near Adelaide, and severe grid shortfalls in SA."""
    sm = (loc or {}).get("summary") or {}
    cd = state.setdefault("cooldown", {})
    day = now.strftime("%Y-%m-%d")
    out = []
    # Where each CFS fire or warning is (already public in the CFS feed), so its phone alert can carry a map.
    where = {}
    for w in (loc or {}).get("warnings") or []:
        try:
            pt = {"lat": round(float(w["lat"]), 5), "lon": round(float(w["lon"]), 5)}
        except (TypeError, KeyError, ValueError):
            continue
        for k in (w.get("id"), w.get("headline")):
            if k:
                where.setdefault(k, pt)

    # Fires close to home also go to the Confirmed-only channel (user's choice, 11 Dec 2026): CFS fires and house
    # fires under notify_radius_km, and Watch and Act / Emergency Warnings among the nearby incidents.
    def add(key, hours, title, message, priority, tag, place=None, reactive=False):
        last = cd.get(key)
        if last and now - datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) < timedelta(hours=hours):
            return
        cd[key] = iso(now)
        if not first_run:
            out.append({"key": key, "channels": ["proactive", "reactive"] if reactive else ["proactive"],
                        "category": "nature", "title": title[:90],
                        "message": message[:390], "priority": priority, "confirmed": True, "tags": [tag],
                        **({"map": place} if place else {})})

    near_heads = {n.get("headline") for n in sm.get("nearby_incidents", [])}
    for w in sm.get("emergency_warnings", [])[:3]:
        add("cfs-ew-" + "".join(ch for ch in w.lower() if ch.isalnum())[:40], 12, "CFS Emergency Warning",
            f"{w}. Check alert.sa.gov.au and ABC Radio Adelaide 891 AM and follow CFS advice now.", 5, "fire", where.get(w),
            reactive=w in near_heads)
    for w in sm.get("watch_and_act_near", [])[:3]:
        if w in sm.get("emergency_warnings", []):
            continue
        close = w in near_heads
        add("cfs-wa-" + "".join(ch for ch in w.lower() if ch.isalnum())[:40], 12,
            "CFS Watch and Act near home" if close else "CFS Watch and Act",
            f"{w}. Conditions are changing: check alert.sa.gov.au and ABC Radio Adelaide 891 AM, and be ready to act on your bushfire plan.",
            5 if close else 4, "fire", where.get(w), reactive=close)
    for i in [i for i in sm.get("nearby_incidents", []) if i.get("notify") is not False][:3]:
        if i.get("level") in ("Watch and Act", "Emergency Warning"):
            continue  # already alerted above
        place = (i.get("area") or i.get("headline") or "").title()
        parts = [p.strip() for p in (i.get("headline") or "").split(" : ")]
        town = next((p for p in parts if p and p.lower() != (i.get("event") or "").lower()), place).title()
        dist = f", {i['dist']} from home" if i.get("dist") else " near home"
        add("cfs-near-" + "".join(ch for ch in (i.get("id") or i.get("headline") or "").lower() if ch.isalnum())[:50], 24,
            f"CFS: {i.get('event') or 'Fire'} at {town}"[:90],
            f"CFS is responding to a {(i.get('event') or 'fire').lower()} at {place}{dist}. No warning has been issued. "
            "If you're nearby, check the Alert SA app and watch for smoke.",
            3 if re.search(localsa.VEGETATION, (i.get("event") or "") + " " + (i.get("headline") or ""), re.I) else 4,
            "fire_engine", where.get(i.get("id")) or where.get(i.get("headline")), reactive=True)
    # Fire days: one note on the morning of a total fire ban or Catastrophic day in our districts (user's choice,
    # 1 Jan 2027). Extreme ratings without a ban stay on the page: in December 2026 each Extreme day brought 3-5 notes.
    bans, cat = home.fire_day(sm.get("fire_days"), 0)
    if bans or cat:
        local_day = now.astimezone(home.ADL).strftime("%Y-%m-%d")
        rating = {d: (v.get("ratings") or ["?"])[0] for d, v in (sm.get("fire_days") or {}).items()}
        places = ", ".join(f"{d} ({rating.get(d)})" for d in (cat or bans))
        if cat:
            cd.setdefault(f"fdr-{local_day}-ban", iso(now))  # a ban on the same day is not told separately
            add(f"fdr-{local_day}-cat", 20, "Catastrophic fire danger today",
                f"Catastrophic fire danger today: {places}. Leaving early is the safest plan: if you are in a bushfire "
                "risk area, go today before any fire starts. Keep phones charged and the Alert SA app on.", 4, "fire")
        else:
            add(f"fdr-{local_day}-ban", 20, "Total fire ban today",
                f"Total fire ban today: {places}. No fires outdoors, and no tools that spark. Keep phones charged, follow "
                "your bushfire plan and check alert.sa.gov.au if you see smoke.", 4, "fire")
    if sm.get("possible_blackout"):
        add(f"blackout-{now:%Y%m%d%H}", 3, "UNCONFIRMED: possible large power outage in SA",
            f"SA electricity demand fell {sm.get('grid_demand_fall_pct')}% in under an hour to {sm.get('grid_demand_mw')} MW "
            f"(usual ~{sm.get('grid_demand_usual_mw') or '?'} MW). A sudden fall like this can mean a large blackout. "
            "Charge phones now if you still have power; check SA Power Networks and ABC 891.", 4, "zap")
    lvl = sm.get("grid_lor_level") or 0
    if lvl >= 2:
        kind = "Actual" if sm.get("grid_lor_actual") else "Forecast"
        add(f"lor-{day}-{lvl}-{kind}", 12, f"Power supply tight in SA ({kind} LOR{lvl})",
            f"AEMO has issued a {kind.lower()} lack of reserve level {lvl} notice for SA. "
            + ("Rolling blackouts are possible; charge phones and power banks, and plan for medical devices."
               if lvl >= 3 else "Supply is tight; blackouts are unlikely but possible if more generators fail."),
            4 if lvl >= 3 or kind == "Actual" else 3, "zap")
    return out


SIGNS_TOLD_HOURS = 72  # a sign the family was told about stays "known" while lit, and for 72 h after it goes out


def precursor_alerts(scenarios, prev_ind, state, now, first_run):
    """Alert when a scenario's warning-sign score is over the alert line AND a sign has lit that the family has not
    been told about (12 h cooldown). The same signs dipping under the line and coming back are not news: from 19 to
    23 Nov 2026 the pandemic alert went out five times on much the same signs."""
    line = precursors.PLAYBOOK["alert_score"]
    cd = state.setdefault("cooldown", {})
    seed = "signs_told" not in state or first_run  # first sight: remember what is showing, push nothing
    told_all = state.setdefault("signs_told", {})
    out = []
    for s in scenarios:
        key = f"esc-{s['key']}"
        told = {k: t for k, t in (told_all.get(s["key"]) or {}).items()
                if now - datetime.strptime(t, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                < timedelta(hours=SIGNS_TOLD_HOURS)}
        lit = [i["id"] for i in s["lit"]]
        fresh = {i for i in lit if i not in told}
        last = cd.get(key)
        recent = last and now - datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) < timedelta(hours=12)
        if s["score"] >= line and seed:
            told.update({i: iso(now) for i in lit})
        elif s["score"] >= line and fresh and not recent:
            cd[key] = iso(now)
            out.append({"key": key, "channels": ["proactive"], "category": SCENARIO_CATEGORY.get(s["key"], "geo"),
                        "title": f"Warning signs building: {s['name']}"[:90],
                        "message": signs_message(s, new=fresh if len(fresh) < len(lit) else None),
                        "priority": 4, "confirmed": False, "tags": ["warning"]})
            told.update({i: iso(now) for i in lit})
        else:
            told.update({i: iso(now) for i in lit if i in told})  # known signs stay known while they show
        if told:
            told_all[s["key"]] = told
        else:
            told_all.pop(s["key"], None)
    return out


SCENARIO_CATEGORY = {"bio": "bio", "nuclear": "nuclear", "cyber": "cyber", "ai": "cyber", "ausinfra": "cyber",
                     "local": "nature"}


def signs_message(s, limit=700, new=None):
    """Phone text for a warning-signs alert: each sign with what actually set it off (the headline or reading),
    so the family can judge it themselves instead of being told only how many signs there are.
    new: ids of signs the family has not been told about yet; they are listed first and marked NEW."""
    new = set(new or ())
    lit = sorted(s["lit"], key=lambda i: (i["id"] not in new, -i["weight"]))
    head = f"{len(lit)} automatic warning sign{'s' if len(lit) != 1 else ''} showing. None confirmed:"
    tail = "\nThese are keyword and data matches, not checked facts. The next analysis will check them."
    lines = []
    for i in lit:
        label = i.get("short") or precursors.short_name(i)
        detail = re.sub(r"\s+", " ", str(i.get("detail") or "")).strip()
        label = f"NEW {label}" if i["id"] in new else label
        lines.append(f"\n• {label}: {detail[:110]}" if detail else f"\n• {label}")
    body = head
    for n, ln in enumerate(lines):
        more = len(lines) - n - 1
        room = limit - len(body) - len(tail) - (len(f"\n+{more} more on the board") if more else 0)
        if len(ln) > room:
            body += f"\n+{len(lines) - n} more on the board"
            break
        body += ln
    return body + tail


def analytics_series(rows, now, days=14):
    """Hourly (last value per hour) history of the metrics the analytics page charts."""
    cutoff = iso(now - timedelta(days=days))
    keep = ("esc_", "gps_", "mil_", "dark_", "navwarn_", "mkt_", "rel_", "cy_", "trf_")
    extra = {"airlift", "raaf", "tankers", "nc3", "bizjets_airborne", "retreat_bizjets"}
    by_hour = {}
    for r in rows:
        ts = r.get("ts", "")
        if ts < cutoff:
            continue
        by_hour[ts[:13]] = {"ts": ts, **{k: v for k, v in r.items() if k.startswith(keep) or k in extra}}
    return {"generated_at": iso(now), "rows": [by_hour[h] for h in sorted(by_hour)]}


WA_ALERT_FIELDS = ("id", "title", "message", "priority", "at", "sent_at", "map", "tags", "confirmed", "region")


def save_wa(log, summary=None):
    """data/wa.json for the WA family's page: their local summary (when given) and the alerts sent to their channel."""
    wa = load_json("data/wa.json", {})
    if summary is not None:
        wa = {**summary, "recent_alerts": wa.get("recent_alerts", [])}
    mine = [{k: a[k] for k in WA_ALERT_FIELDS if k in a} for a in log
            if "wa" in channel_list(a.get("channels") or a.get("channel")) and not a.get("private")]
    if summary is None and not mine:
        return
    wa["recent_alerts"] = (mine + wa.get("recent_alerts", []))[:25]
    save_json("data/wa.json", wa)


def save_brief():
    """Short version of latest.json + indicators.json for the analysis run (see brief.py)."""
    try:
        import brief
        save_json("data/brief.json", brief.build(load_json("data/latest.json", {}), load_json("data/indicators.json", {}),
                                                   load_json("data/campaigns.json", {}),
                                                   load_json("data/forecast.json", {}), load_json("data/predictions.json", [])))
    except Exception as e:  # noqa: BLE001 - the brief must never stop the check
        print(f"brief failed: {type(e).__name__}: {e}")


def relay_only(now, dry_run):
    """Quick pass between full checks: push any alerts the analysis has dropped into the outbox."""
    log = relay_outbox(now, dry_run)
    if not log:
        return
    for a in log:
        append_jsonl("alerts/log.jsonl", a)
    latest = load_json("data/latest.json", {})
    latest["recent_alerts"] = (log + latest.get("recent_alerts", []))[:25]
    save_json("data/latest.json", latest)
    save_wa(log)
    save_brief()
    print(f"{iso(now)}: relayed {len(log)} alert(s) from the outbox")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--relay-only", action="store_true", help="only deliver alerts waiting in alerts/outbox")
    args = ap.parse_args()
    now = now_utc().replace(second=0, microsecond=0)
    if args.relay_only:
        relay_only(now, args.dry_run)
        return

    watch = start_outbox_watch(args.dry_run)
    state = load_json("state/state.json", {})
    first_run = not state.get("bootstrapped")
    series = load_series(now)
    results, health = fetch_all()
    alerts, state, anomalies = evaluate(results, state, series, now)

    ac = results.get("aircraft") or {}
    mk = results.get("markets") or {}
    row = {"ts": iso(now), **{k: ac.get(k) for k in ("bizjets_airborne", "retreat_bizjets", "mil_total", "tankers", "nc3", "isr")},
           **{k: v for k, v in ac.items() if k.startswith(("mil_", "dark_")) or k in ("airlift", "raaf")},
           **extra_metrics(results),
           **{f"mkt_{k}": v.get("price") for k, v in mk.items() if isinstance(v, dict)},
           **{shocks.hub_slug(h): n for h, n in (ac.get("traffic_by_hub") or {}).items()},
           **chan.metrics(results.get("chan"))}

    # Satellites (refreshed every few hours) and the precursor playbook
    sat_out = load_json("data/satellites.json", {})
    t0 = time.time()
    try:
        fresh, state = satellites.refresh(now, state, sat_out)
        if fresh:
            sat_out = fresh
            save_json("data/satellites.json", sat_out)
        health["satellites"] = {"ok": True, "secs": round(time.time() - t0, 1), "refreshed": bool(fresh)}
    except Exception as e:  # noqa: BLE001
        health["satellites"] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
    mar = {}
    t0 = time.time()
    try:
        mar = maritime.fetch_maritime(state)
        save_json("data/maritime.json", mar)
        health["maritime"] = {"ok": True, "secs": round(time.time() - t0, 1)}
    except Exception as e:  # noqa: BLE001
        health["maritime"] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
    loc, chk, pm = {}, {}, {}
    for name, fn in (("local_sa", lambda: localsa.fetch_local(state)), ("chokepoints", foresight.fetch_chokepoints),
                     ("prediction_markets", lambda: foresight.fetch_markets(state, now))):
        t0 = time.time()
        try:
            val = fn()
            health[name] = {"ok": True, "secs": round(time.time() - t0, 1)}
            if isinstance(val, dict) and val.get("errors"):
                health[name]["partial_errors"] = val["errors"][:5]
        except Exception as e:  # noqa: BLE001
            val = {}
            health[name] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
        if name == "local_sa":
            loc = val
        elif name == "chokepoints":
            chk = val
        else:
            pm = val
    if loc.get("summary") is not None:
        nw = (results.get("news_watch") or {}).get("watch") or {}
        pick = lambda k, words: [headline(i)[:140] for i in (nw.get(k) or {}).get("items", [])
                                 if re.search(words, headline(i), re.I)][:3]
        loc["summary"]["sawater_news"] = pick("sawater", r"SA Water")
        loc["summary"]["power_news"] = power_reports((nw.get("sapn") or {}).get("items"))
        loc["summary"]["murray_news"] = pick("murray", r"River Murray")
    if loc.get("samples"):
        save_json("data/debug_samples.json", loc.pop("samples"))
    alerts += sa_only(local_alerts(loc, state, now, first_run))
    outlook, fuel = {}, None
    try:
        t0 = time.time()
        outlook = home.fetch_outlook()
        health["outlook"] = {"ok": True, "secs": round(time.time() - t0, 1)}
    except Exception as e:  # noqa: BLE001
        health["outlook"] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
    try:
        alerts += sa_only(home.outlook_alerts(outlook, state, now, first_run,
                                                ((loc or {}).get("summary") or {}).get("fire_days")))
        alerts += sa_only(home.bom_alerts(loc, state, now, first_run))
        fa, fuel = home.fuel_alerts(series + [row], (results.get("news_watch") or {}).get("watch"), state, now, first_run)
        alerts += [dict(a, sa_only=True) if a.get("key") == "fuel-price" else a for a in fa]  # Adelaide pump prices
        week = iso(now - timedelta(days=7))
        sent_7d = sum(1 for a in load_jsonl("alerts/log.jsonl") if (a.get("sent_at") or a.get("at") or "") >= week
                      and not str(a.get("title", "")).startswith(("TEST", "System OK", "DRILL")))
        alerts += home.weekly_ok(health, state, now, first_run, sent_7d)
        alerts += home.quarterly_drill(state, now, first_run)
    except Exception as e:  # noqa: BLE001 - home extras must never stop the rest of the check
        health["home"] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
    # Small Australian hacks: the specialist feeds join the news so the family's own-company check sees them too
    nw_all = (results.get("news_watch") or {}).get("watch")
    if isinstance(nw_all, dict) and results.get("au_hacks"):
        nw_all["au_hack_feeds"] = {"name": "Australian security news (Cyber Daily, iTnews)",
                                   "items": results["au_hacks"].get("news") or []}
    family_out = {}
    try:  # the family's own risks: hacks at companies they use, heat, school closures, SA Health, medicines, trips...
        fa, family_out = family.run((results.get("news_watch") or {}).get("watch"), loc, outlook,
                                    results.get("us_advisories"), state, now, first_run, health)
        alerts += [a if str(a.get("key", "")).startswith("space-") else dict(a, sa_only=True) for a in fa]  # space weather is national
    except Exception as e:  # noqa: BLE001 - must never stop the rest of the check
        health["family"] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
    wa_out = None
    try:  # the WA family's local emergencies, fire danger, weather, fuel and news (their own channel and page)
        wa_alerts, wa_out = walocal.run(state, now, first_run, health)
        if channel_ready("wa"):  # without the NTFY_WA topic the page still updates, but nothing is pushed
            alerts += wa_alerts
    except Exception as e:  # noqa: BLE001 - must never stop the rest of the check
        health["wa_local"] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
    if loc.get("summary") is not None:
        loc["summary"]["outlook"] = {"days": (outlook.get("days") or [])[:3], "air": outlook.get("air"),
                                     "air_word": home.air_word((outlook.get("air") or {}).get("pm25"))}
        loc["summary"]["fuel"] = fuel
    alerts += source_alerts(health, loc, state, now, first_run)
    alerts += cable_alerts(mar, state, now, first_run, (results.get("telecom") or {}).get("networks"),
                           (results.get("news_watch") or {}).get("watch"))
    if loc.get("summary") is not None:
        loc["summary"]["cable_watch"] = [f"{w['flag']} vessel {w['name']} ({w['zone']})" for w in state.get("cable_watch", {}).values()]
    # National shocks: a whole country's flights, power, networks or payments halted (official + traffic + news)
    shock_out = {}
    try:
        shock_out, shock_alerts = shocks.evaluate(results, series, now, state, first_run, baseline)
        alerts += shock_alerts
        health["shocks"] = {"ok": True}
    except Exception as e:  # noqa: BLE001 - must never stop the rest of the check
        health["shocks"] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
    # Conflict flash: strikes on a watched country reported AND a measured or official sign agrees -> one plain alert
    flash_out = {}
    try:
        flash_out, flash_alerts = flash.evaluate((results.get("news_watch") or {}).get("watch"),
                                                 (results.get("internet") or {}).get("countries"), state,
                                                 shock_out.get("shocks"), now, first_run)
        alerts += flash_alerts
        health["flash"] = {"ok": True}
    except Exception as e:  # noqa: BLE001 - must never stop the rest of the check
        health["flash"] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
    prev_ind = load_json("data/indicators.json", {})
    ctx = {
        "anomalies": anomalies,
        "internet": (results.get("internet") or {}).get("countries"),
        "telecom": (results.get("telecom") or {}).get("networks"),
        "departures": precursors.new_departures(
            sorted(c for c, a in (results.get("us_advisories") or {}).items() if a.get("departure")), state, now)
        if results.get("us_advisories") else [],
        "news": (results.get("news_watch") or {}).get("watch"),
        "markets": mk,
        "satellites": sat_out,
        "acsc_new": recent_titles(acsc_items(results.get("acsc")), now, hours=48),
        "sectors": (results.get("sectors") or {}).get("baskets") or {},
        "who": results.get("who") or [],
        "cyber": (results.get("cyber") or {}).get("summary") or {},
        "maritime": mar,
        "local": loc.get("summary") or {},
        "chokepoints": chk,
        "pmarkets": (pm or {}).get("markets") or [],
        "shocks": shock_out.get("shocks") or [],
        "now": now,
    }
    scenarios = precursors.score_scenarios(ctx, {s["key"]: s["score"] for s in prev_ind.get("scenarios", [])})
    row.update({f"esc_{s['key']}": s["score"] for s in scenarios})
    row.update({f"rel_{k}": v.get("relative_5d") for k, v in ctx["sectors"].items()})
    row.update({f"cy_{k}": v for k, v in ctx["cyber"].items() if isinstance(v, (int, float))})
    row["lit"] = precursors.lit_ids(scenarios)
    append_jsonl(f"data/series/{now.strftime('%Y-%m')}.jsonl", row)
    save_json("data/indicators.json", {"generated_at": iso(now), "scenarios": scenarios,
                                       "note": "Scores count known warning signs showing now (0-100). They are not probabilities."})
    alerts += [dict(a, sa_only=True) if a.get("key") == "esc-local" else a
               for a in precursor_alerts(scenarios, prev_ind, state, now, first_run)]  # local signs are SA ones

    # The stock exchange: listed companies telling the market about a cyber incident, or halting trading over one
    asx_out = None
    t0 = time.time()
    try:
        asx_out = asx.fetch(state, now)
        health["asx"] = {"ok": True, "secs": round(time.time() - t0, 1)}
        if asx_out.get("errors"):
            health["asx"]["partial_errors"] = asx_out["errors"][:5]
    except Exception as e:  # noqa: BLE001 - must never stop the rest of the check
        health["asx"] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
    asx_found = (asx_out or {}).get("disclosures") or []

    # Incident triage: proximity x velocity x criticality for outages and cyber incidents
    inc = []
    try:
        inc = incidents.triage((results.get("news_watch") or {}).get("watch"), now, state,
                               (results.get("telecom") or {}).get("networks"), loc.get("summary") or {},
                               (results.get("status_pages") or {}).get("active"), asx_found)
        alerts += incidents.incident_alerts(inc, state, now, first_run)
        health["incidents"] = {"ok": True}
    except Exception as e:  # noqa: BLE001 - triage must never stop the rest of the check
        health["incidents"] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}

    # Hacks at Australian businesses big and small (lower threshold until config small_hacks.until)
    au_hacks = []
    try:
        ah, au_hacks = auhacks.assess(results.get("au_hacks"), (results.get("news_watch") or {}).get("watch"), state, now,
                                      first_run, (family.PRIVATE or {}).get("services"), inc,
                                      load_json("data/latest.json", {}).get("recent_alerts"), asx_found)
        alerts += ah
        health["au_hacks_check"] = {"ok": True}
    except Exception as e:  # noqa: BLE001 - must never stop the rest of the check
        health["au_hacks_check"] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}

    # Cyber campaign tracker: link small cyber incidents into suspected campaigns (board and analysis only, no push)
    try:
        ledger = load_json("data/cyber_ledger.json", [])
        campaigns.update_ledger(ledger, campaigns.harvest((results.get("news_watch") or {}).get("watch"),
                                                           results.get("cisa"), now), now)
        save_json("data/cyber_ledger.json", ledger)
        save_json("data/campaigns.json", campaigns.build(ledger, now, load_json("data/campaigns.json", {})))
        health["campaigns"] = {"ok": True}
    except Exception as e:  # noqa: BLE001 - the tracker must never stop the rest of the check
        health["campaigns"] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}

    # What could be hacked next in Australia: a weekly forecast by kind of organisation, marked a week later (no push)
    try:
        store, fc = forecast.update(load_json("data/au_victims.json", {}), load_json("data/cyber_ledger.json", []),
                                    load_jsonl("data/events.jsonl"), list(state.get("au_hacks", {}).values()), now,
                                    load_json("data/status.json", {}))
        save_json("data/au_victims.json", store)
        save_json("data/forecast.json", fc)
        health["forecast"] = {"ok": True}
    except Exception as e:  # noqa: BLE001 - the forecast must never stop the rest of the check
        health["forecast"] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}

    # Event journal and learned patterns
    journal = load_jsonl("data/events.jsonl")
    for ev in precursors.journal_events(load_json("data/status.json", {}), journal, series + [row], now):
        append_jsonl("data/events.jsonl", ev)
        journal.append(ev)
    save_json("data/patterns.json", precursors.learn_patterns(journal, now))
    save_json("data/analytics.json", analytics_series(series + [row], now))

    watched = stop_outbox_watch(watch)  # alerts the watcher delivered during this check
    log = list(watched)
    for a in alerts:
        if wa_wanted(a) and "wa" not in a["channels"]:
            a["channels"] = a["channels"] + ["wa"]
    if not args.dry_run and not first_run:
        for name, payload in home.nag_files(alerts, now):  # emergencies repeat so they are not slept through
            (DATA_ROOT / "alerts" / "outbox").mkdir(parents=True, exist_ok=True)
            (DATA_ROOT / "alerts" / "outbox" / name).write_text(json.dumps(payload, indent=2) + "\n")
    for a in alerts:
        a["sent"] = send(a, args.dry_run)
        a["at"] = a["sent_at"] = iso(now)
        a["source"] = "collector"
        if a.get("private"):  # names a company the family uses, a medicine or a trip: phones only, never the public log
            log.append({**a, "title": "Private family alert", "message": "Sent to phones only.", "key": "private"})
            continue
        log.append(a)
        if not args.dry_run:
            queue_retry(a, now)
    try:
        log += relay_outbox(now, args.dry_run)
    except Exception as e:  # noqa: BLE001 - never lose this check's data or its "already alerted" record
        print(f"outbox relay failed: {type(e).__name__}: {e}")
    welcomed = set(state.get("welcomed", []))
    names = {"proactive": "Early warning", "reactive": "Confirmed only", "wa": "WA family"}
    for ch in [c for c in names if c != "wa" or channel_ready("wa")]:
        if ch not in welcomed and push(ch, "Early Warning connected",
                                       f"You're subscribed to the {names[ch]} channel. Alerts will arrive here.",
                                       priority=2, tags=["white_check_mark"],
                                       click=CONFIG["wa"]["board_url"] if ch == "wa" else None, dry_run=args.dry_run):
            welcomed.add(ch)
    state["welcomed"] = sorted(welcomed)
    for a in log:
        append_jsonl("alerts/log.jsonl", a)

    save_wa(log, wa_out)
    recent = load_json("data/latest.json", {}).get("recent_alerts", [])
    summary = summarise(results, health, anomalies, now)
    summary["recent_alerts"] = (log + recent)[:25]
    summary["local_sa"] = loc
    summary["chokepoints"] = {k: {kk: vv for kk, vv in v.items() if kk != "daily"} for k, v in chk.items()}
    summary["prediction_markets"] = (pm or {}).get("markets")
    summary["incidents"] = inc
    summary["au_hacks"] = au_hacks
    summary["national_shocks"] = shock_out
    summary["conflict_flash"] = flash_out
    summary["watching"] = watch_list(state, now)
    summary["status_pages"] = results.get("status_pages")
    summary["asx"] = asx_out
    summary["ukmto"] = results.get("ukmto")
    summary["space_weather"] = family_out.get("space_weather")
    try:  # 4chan chatter: tip-off for the analysis only, never a phone alert
        summary["chan"] = chan.assess(results.get("chan"), series, now)
    except Exception as e:  # noqa: BLE001
        print(f"chan assess failed: {type(e).__name__}: {e}")
    if chk:
        save_json("data/chokepoints.json", {"generated_at": iso(now), "chokepoints": chk})
    save_json("data/latest.json", summary)
    save_brief()
    save_json("state/state.json", state)

    ok = sum(1 for h in health.values() if h["ok"])
    print(f"{iso(now)}: {ok}/{len(health)} sources ok, {len(log)} alerts{' (bootstrap run)' if first_run else ''}")
    for name, h in health.items():
        if not h["ok"]:
            print(f"  FAILED {name}: {h['error']}")


if __name__ == "__main__":
    main()
