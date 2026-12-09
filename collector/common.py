"""Shared helpers: HTTP, JSON files, time, ntfy push."""
import math
import json
import os
import time
import urllib.request
import urllib.error
import http.client
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Where the collector's data lives (data/, state/, alerts/). On GitHub Actions this is a checkout of the
# live-data branch (EW_DATA=_data), so main only ever holds code and pages. Locally it defaults to the repo.
DATA_ROOT = Path(os.environ["EW_DATA"]).resolve() if os.environ.get("EW_DATA") else ROOT
CONFIG = json.loads((ROOT / "collector" / "config.json").read_text())
# The family's home location is private: it comes from the EW_HOME secret (JSON with lat, lon and optionally
# structure_places), never from the public config. Without it, local alerts centre on the Adelaide CBD.
try:
    _home = json.loads(os.environ.get("EW_HOME") or "{}")
    if _home.get("lat") is not None and _home.get("lon") is not None:
        CONFIG["local"]["home"] = {"lat": float(_home["lat"]), "lon": float(_home["lon"])}
    if isinstance(_home.get("structure_places"), list):
        CONFIG["local"]["structure_places"] = [str(x) for x in _home["structure_places"]]
except (ValueError, TypeError, AttributeError):
    print("EW_HOME secret is not valid JSON; using the default home location")
# The family's own lists (companies they use, medicines, trips, animals) are private too: EW_FAMILY secret, JSON like
# {"services": ["Telstra"], "medicines": ["salbutamol"], "trips": [{"who": "Sam", "where": "Japan", "from": "2027-01-05",
#   "to": "2027-01-20"}], "animals": true, "fruit_trees": true, "school": true}. Used only in memory (collector/family.py).
try:
    _fam = json.loads(os.environ.get("EW_FAMILY") or "{}")
    CONFIG["family_private"] = _fam if isinstance(_fam, dict) else {}
except ValueError:
    print("EW_FAMILY secret is not valid JSON; family checks use no private lists")
    CONFIG["family_private"] = {}
UA = CONFIG["user_agent"]


def now_utc():
    return datetime.now(timezone.utc)


def iso(dt=None):
    return (dt or now_utc()).strftime("%Y-%m-%dT%H:%M:%SZ")


def http_get(url, timeout=25, accept="*/*"):
    if url.startswith("ftp://"):
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.read()
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def acsc_items(result):
    """ACSC entries whether the result is the plain RSS list or the news-search fallback dict."""
    return (result.get("items") or []) if isinstance(result, dict) else (result or [])


def get_json(url, **kw):
    return json.loads(http_get(url, accept="application/json", **kw).decode("utf-8", "replace"))


def load_json(path, default):
    p = DATA_ROOT / path
    try:
        return json.loads(p.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def _finite(o):
    """Replace NaN/Infinity with None: they are not valid JSON and make browsers reject the whole file."""
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: _finite(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_finite(v) for v in o]
    return o


def save_json(path, data):
    p = DATA_ROOT / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(_finite(data), indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n")


def append_jsonl(path, row):
    p = DATA_ROOT / path
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as f:
        f.write(json.dumps(_finite(row), ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n")


def in_box(lat, lon, box):
    lat_min, lat_max, lon_min, lon_max = box
    if lat is None or lon is None:
        return False
    if lon < 0 and lon_max > 180:  # boxes may run past 180 E
        lon += 360
    return lat_min <= lat <= lat_max and lon_min <= lon <= lon_max


def _ascii(s):
    return s.encode("ascii", "ignore").decode()


def push(channel, title, message, priority=3, tags=None, click=None, actions=None, dry_run=False):
    """Send to ntfy. channel is 'proactive' or 'reactive'. actions: [(label, url)] shown as buttons under the
    notification (ntfy "view" actions; URLs must not contain commas). Returns True if sent."""
    topic = os.environ.get("NTFY_PROACTIVE" if channel == "proactive" else "NTFY_REACTIVE", "").strip()
    if dry_run or not topic:
        print(f"[push skipped: {'dry run' if dry_run else 'no topic'}] {channel}: {title} | {message}")
        return False
    headers = {"User-Agent": UA, "Title": _ascii(title)[:200], "Priority": str(priority)}
    if tags:
        headers["Tags"] = ",".join(tags)
    if click:
        headers["Click"] = click
    if actions:
        headers["Actions"] = "; ".join(f"view, {_ascii(label)}, {url}, clear=true" for label, url in actions[:3])
    req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=message.encode("utf-8"),
                                 headers=headers, method="POST")
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20):
                return True
        except (OSError, http.client.HTTPException) as e:  # includes URLError, timeouts and dropped connections
            print(f"ntfy attempt {attempt + 1} failed: {e}")
            time.sleep(3)
    return False
