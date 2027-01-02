"""Save what a Claude analysis run produced onto the live-data branch.

The scheduled analysis cannot write files to GitHub directly, so it starts the "Save analysis" workflow
(.github/workflows/analysis-save.yml) and hands it:
  STATUS_GZ  the board's status object (data/status.json), gzipped then base64-encoded (may be empty)
  ALERTS_GZ  a JSON list of phone alerts, gzipped then base64-encoded (may be empty); each one is
             {"slug", "channel", "title", "message", "priority", "tags"}, optionally "wa" (true: also send to the
             WA family's channel; false: never) and "sa_only" (true: about SA alone, never to the WA channel)
  SCORECARD_GZ  the monthly scorecard (data/scorecard.json), gzipped then base64-encoded (may be empty)
  RUN_ID     the run's UTC id, like 20261203T0615Z (alert files are named alerts/outbox/<RUN_ID>-<slug>.json)

Everything is checked before anything is written, so a bad payload writes nothing and fails the workflow
(the analysis sees the failure and says so). Usage: EW_DATA=_data python tools/save_analysis.py
"""
import base64
import gzip
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

RUN_ID = re.compile(r"^\d{8}T\d{4}Z$")
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
CHANNELS = ("proactive", "reactive", "both", "wa")
MAX_ALERTS = 10
MAX_OPEN = 6  # hack predictions waiting for an outcome
# World predictions (user's choice, 2 Jan 2027, after the US and Israel struck Iran and nothing had been written down
# in advance): strikes, blockades, shipping, fuel and travel. Their own limit and their own record, so a run of sure
# hack predictions cannot hide how the world ones do, or crowd them out.
WORLD_KINDS = ("conflict", "shipping", "fuel", "travel", "world")
MAX_OPEN_WORLD = 4
STATUS_KEYS = ("updatedAt", "level", "levelName", "headline", "summary", "categories")


class Invalid(ValueError):
    pass


def decode(blob):
    """base64(gzip(json)) -> object; empty -> None."""
    blob = (blob or "").strip()
    if not blob:
        return None
    try:
        return json.loads(gzip.decompress(base64.b64decode(blob, validate=True)).decode("utf-8"))
    except Exception as e:  # noqa: BLE001 - any decoding problem is the same failure for the caller
        raise Invalid(f"could not decode payload: {type(e).__name__}: {e}") from None


def check_status(s):
    if not isinstance(s, dict):
        raise Invalid("status must be a JSON object")
    missing = [k for k in STATUS_KEYS if k not in s]
    if missing:
        raise Invalid(f"status is missing {', '.join(missing)}")
    if not isinstance(s["level"], int) or not 1 <= s["level"] <= 5:
        raise Invalid("status level must be a whole number 1-5")
    if not isinstance(s["categories"], list) or not s["categories"]:
        raise Invalid("status categories must be a non-empty list")
    return s


def check_scorecard(c):
    if not isinstance(c, dict) or not str(c.get("month") or "").strip():
        raise Invalid("scorecard must be a JSON object with a month")
    for k in ("sent", "useful", "noise"):
        if type(c.get(k)) is not int or c[k] < 0:
            raise Invalid(f"scorecard {k} must be a whole number")
    if c["useful"] + c["noise"] != c["sent"]:
        raise Invalid("scorecard useful + noise must equal sent")
    for k in ("best", "worst", "misses", "changes"):
        if not isinstance(c.get(k, []), list):
            raise Invalid(f"scorecard {k} must be a list")
    return c


def check_alerts(alerts):
    if not isinstance(alerts, list):
        raise Invalid("alerts must be a JSON list")
    if len(alerts) > MAX_ALERTS:
        raise Invalid(f"too many alerts ({len(alerts)}); at most {MAX_ALERTS}")
    out, slugs = [], set()
    for i, a in enumerate(alerts, 1):
        if not isinstance(a, dict):
            raise Invalid(f"alert {i} must be a JSON object")
        slug = str(a.get("slug") or "")
        if not SLUG.match(slug) or slug in slugs:
            raise Invalid(f"alert {i}: slug must be unique, lower-case letters, digits and dashes (got {slug!r})")
        slugs.add(slug)
        if a.get("channel") not in CHANNELS:
            raise Invalid(f"alert {i}: channel must be one of {', '.join(CHANNELS)}")
        title, message = str(a.get("title") or "").strip(), str(a.get("message") or "").strip()
        if not title or not message:
            raise Invalid(f"alert {i}: needs a non-empty title and message")
        p = a.get("priority")
        if not isinstance(p, int) or not 1 <= p <= 5:
            raise Invalid(f"alert {i}: priority must be a whole number 1-5")
        tags = a.get("tags") or ["memo"]
        if not isinstance(tags, list):
            raise Invalid(f"alert {i}: tags must be a list")
        extra = {}
        for k in ("wa", "sa_only"):
            if k in a:
                if not isinstance(a[k], bool):
                    raise Invalid(f"alert {i}: {k} must be true or false")
                extra[k] = a[k]
        out.append((slug, {"channel": a["channel"], "title": title, "message": message, "priority": p,
                           "tags": [str(t) for t in tags][:5], **extra}))
    return out


def keep_predictions(new, store, today):
    """Merge the analysis's predictions into the permanent list (data/predictions.json).
    A prediction cannot be edited, re-dated or dropped once made: only its outcome can be added ("yes" at any time, "no"
    only once its date has passed). A bad prediction is skipped with a note; it never blocks the status or the alerts."""
    store, notes = [dict(p) for p in store or []], []
    by_id = {p["id"]: p for p in store}
    for p in new if isinstance(new, list) else []:
        pid = str(p.get("id") or "") if isinstance(p, dict) else ""
        if not SLUG.match(pid):
            notes.append(f"skipped a prediction with a bad id {pid!r}")
            continue
        old = by_id.get(pid)
        if old is None:
            text, why, pct = str(p.get("text") or "").strip(), str(p.get("why") or "").strip(), p.get("chance_pct")
            try:
                by = date.fromisoformat(str(p.get("by")))
            except ValueError:
                by = None
            if not text or not why or type(pct) is not int or not 1 <= pct <= 95 or not by \
                    or not today < by <= today + timedelta(days=45):
                notes.append(f"skipped {pid}: needs text, why, chance_pct 1-95 and a date (by) in the next 45 days")
                continue
            kind = str(p.get("kind") or "")[:40]
            world = kind in WORLD_KINDS
            cap = MAX_OPEN_WORLD if world else MAX_OPEN
            if sum(1 for q in store if not q.get("outcome") and is_world(q) == world) >= cap:
                notes.append(f"skipped {pid}: {cap} {'world' if world else 'hack'} predictions are already open")
                continue
            old = {"id": pid, "text": text[:240], "why": why[:400], "chance_pct": pct, "by": by.isoformat(),
                   "made": today.isoformat(), "kind": kind}
            store.append(old)
            by_id[pid] = old
        elif p.get("outcome") in ("yes", "no") and not old.get("outcome"):
            if p["outcome"] == "no" and today <= date.fromisoformat(old["by"]):
                notes.append(f"{pid}: cannot be marked 'no' before {old['by']}")
                continue
            old.update(outcome=p["outcome"], marked=today.isoformat(), outcome_note=str(p.get("outcome_note") or "")[:240],
                       outcome_url=str(p.get("outcome_url") or "")[:400])
    return store, notes


def is_world(p):
    return p.get("kind") in WORLD_KINDS


def _record(done):
    if not done:
        return {"marked": 0}
    return {"marked": len(done), "came_true": sum(p["outcome"] == "yes" for p in done),
            "expected_true": round(sum(p["chance_pct"] for p in done) / 100, 1),
            "brier": round(sum((p["chance_pct"] / 100 - (p["outcome"] == "yes")) ** 2 for p in done) / len(done), 3)}


def prediction_record(store):
    """How the marked predictions did, all together and as hacks / world. brier: 0 is perfect, 0.25 is a coin toss."""
    done = [p for p in store if p.get("outcome")]
    return _record(done) | {"hacks": _record([p for p in done if not is_world(p)]),
                            "world": _record([p for p in done if is_world(p)])}


def private_words():
    """The ntfy topic names (from the workflow's secrets): these must never reach the public repo."""
    words = []
    for var in ("NTFY_PROACTIVE", "NTFY_REACTIVE", "NTFY_WA"):
        v = (os.environ.get(var) or "").strip().rstrip("/")
        if v:
            words.append(v.rsplit("/", 1)[-1])
    return [w for w in words if len(w) >= 6]


def save(data_root, status_blob, alerts_blob, run_id, scorecard_blob=None):
    """Check everything, then write. Returns the list of paths written (relative to data_root)."""
    status, alerts, card = decode(status_blob), decode(alerts_blob), decode(scorecard_blob)
    if status is None and alerts is None and card is None:
        raise Invalid("nothing to save: status, alerts and scorecard are all empty")
    if not RUN_ID.match(run_id or ""):
        raise Invalid(f"run id must look like 20261203T0615Z (got {run_id!r})")
    if status is not None:
        check_status(status)
    if card is not None:
        check_scorecard(card)
    checked = check_alerts(alerts) if alerts is not None else []
    for w in private_words():
        if any(w in json.dumps(x) for x in (status, alerts, card)):
            raise Invalid("payload contains a private ntfy topic name; refusing to write it to the public repo")
    root = Path(data_root)
    outbox = root / "alerts" / "outbox"
    for slug, _ in checked:
        rel = f"alerts/outbox/{run_id}-{slug}.json"
        if (root / rel).exists() or (root / "alerts" / "sent" / f"{run_id}-{slug}.json").exists():
            raise Invalid(f"{rel} already exists (alert already saved)")
    written = []
    if card is not None:
        (root / "data").mkdir(parents=True, exist_ok=True)
        (root / "data" / "scorecard.json").write_text(json.dumps(card, indent=2, ensure_ascii=False) + "\n")
        written.append("data/scorecard.json")
    if status is not None:
        (root / "data").mkdir(parents=True, exist_ok=True)
        pred = root / "data" / "predictions.json"
        if status.get("predictions") or pred.exists():
            today = datetime.strptime(run_id, "%Y%m%dT%H%MZ").replace(tzinfo=timezone.utc).astimezone(
                ZoneInfo("Australia/Adelaide")).date()
            store, notes = keep_predictions(status.get("predictions"),
                                            json.loads(pred.read_text()) if pred.exists() else [], today)
            for n in notes:
                print(f"save_analysis: predictions: {n}")
            month_ago = (today - timedelta(days=30)).isoformat()
            status["predictions"] = [p for p in store if not p.get("outcome") or p["marked"] >= month_ago]
            status["predictions_record"] = prediction_record(store)
            pred.write_text(json.dumps(store, indent=2, ensure_ascii=False) + "\n")
            written.append("data/predictions.json")
        (root / "data" / "status.json").write_text(json.dumps(status, indent=2, ensure_ascii=False) + "\n")
        written.append("data/status.json")
    if checked:
        outbox.mkdir(parents=True, exist_ok=True)
    for slug, a in checked:
        (outbox / f"{run_id}-{slug}.json").write_text(json.dumps(a, indent=2, ensure_ascii=False) + "\n")
        written.append(f"alerts/outbox/{run_id}-{slug}.json")
    return written


def main():
    try:
        written = save(os.environ.get("EW_DATA", "."), os.environ.get("STATUS_GZ"), os.environ.get("ALERTS_GZ"),
                       os.environ.get("RUN_ID"), os.environ.get("SCORECARD_GZ"))
    except Invalid as e:
        print(f"save_analysis: NOT SAVED: {e}")
        return 1
    alerts = sum(1 for w in written if w.startswith("alerts/"))
    print(f"save_analysis: wrote {', '.join(written)}")
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a") as f:
            f.write(f"alerts={alerts}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
