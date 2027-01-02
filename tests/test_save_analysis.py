import base64
import gzip
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

from save_analysis import Invalid, save  # noqa: E402

STATUS = {"updatedAt": "2026-12-03T16:45:00+10:30", "level": 3, "levelName": "Elevated", "headline": "h",
          "summary": "s", "categories": [{"key": "geo", "score": 3.2}]}
ALERT = {"slug": "daily-digest", "channel": "proactive", "title": "Daily digest: Level 3 Elevated",
         "message": "Nothing needs doing.", "priority": 2, "tags": ["sunrise"]}


def pack(obj):
    return base64.b64encode(gzip.compress(json.dumps(obj).encode())).decode()


def test_writes_status_and_alerts(tmp_path):
    written = save(tmp_path, pack(STATUS), pack([ALERT]), "20261203T0615Z")
    assert written == ["data/status.json", "alerts/outbox/20261203T0615Z-daily-digest.json"]
    assert json.loads((tmp_path / "data/status.json").read_text()) == STATUS
    a = json.loads((tmp_path / "alerts/outbox/20261203T0615Z-daily-digest.json").read_text())
    assert a["channel"] == "proactive" and a["priority"] == 2 and "slug" not in a


def test_status_only_or_alerts_only(tmp_path):
    assert save(tmp_path, pack(STATUS), "", "20261203T0615Z") == ["data/status.json"]
    assert save(tmp_path, "", pack([ALERT]), "20261203T0616Z") == ["alerts/outbox/20261203T0616Z-daily-digest.json"]


@pytest.mark.parametrize("alert", [
    {**ALERT, "channel": "Proactive"},
    {**ALERT, "title": " "},
    {**ALERT, "message": ""},
    {**ALERT, "priority": 6},
    {**ALERT, "slug": "../../data/x"},
])
def test_bad_alert_writes_nothing(tmp_path, alert):
    with pytest.raises(Invalid):
        save(tmp_path, pack(STATUS), pack([ALERT | {"slug": "ok"}, alert]), "20261203T0615Z")
    assert not any(tmp_path.rglob("*.json")), "a bad payload must not write anything, not even the good parts"


def test_bad_inputs(tmp_path):
    for status, alerts, run_id in [
        ("", "", "20261203T0615Z"),                      # nothing to save
        (pack(STATUS), "", "2026-12-03"),                # bad run id
        ("not base64!", "", "20261203T0615Z"),           # undecodable
        (pack({**STATUS, "level": 9}), "", "20261203T0615Z"),
        (pack({"level": 3}), "", "20261203T0615Z"),      # missing keys
        ("", pack([ALERT, ALERT]), "20261203T0615Z"),    # duplicate slug
    ]:
        with pytest.raises(Invalid):
            save(tmp_path, status, alerts, run_id)


def test_same_alert_is_not_saved_twice(tmp_path):
    save(tmp_path, "", pack([ALERT]), "20261203T0615Z")
    with pytest.raises(Invalid):
        save(tmp_path, "", pack([ALERT]), "20261203T0615Z")


def test_refuses_private_topic_names(tmp_path, monkeypatch):
    monkeypatch.setenv("NTFY_PROACTIVE", "https://ntfy.sh/secret-topic-123")
    with pytest.raises(Invalid):
        save(tmp_path, pack({**STATUS, "summary": "see secret-topic-123"}), "", "20261203T0615Z")
    assert not (tmp_path / "data/status.json").exists()


def test_scorecard_is_checked_and_saved(tmp_path):
    card = {"month": "December 2026", "sent": 10, "useful": 7, "noise": 3, "summary": "s", "best": [], "worst": [], "misses": [], "changes": []}
    written = save(tmp_path, "", pack([ALERT]), "20270101T0245Z", pack(card))
    assert written == ["data/scorecard.json", "alerts/outbox/20270101T0245Z-daily-digest.json"]
    assert json.loads((tmp_path / "data/scorecard.json").read_text()) == card
    for bad in ({**card, "useful": 9}, {**card, "month": ""}, {**card, "sent": "10"}, {**card, "misses": "none"}):
        with pytest.raises(Invalid):
            save(tmp_path, "", "", "20270101T0246Z", pack(bad))


def _pred(pid, kind, by="2027-01-20", pct=30):
    return {"id": pid, "text": f"{pid} text", "why": "because", "chance_pct": pct, "by": by, "kind": kind}


def test_world_predictions_have_their_own_limit_and_record():
    from datetime import date
    from save_analysis import keep_predictions, prediction_record
    today = date(2027, 1, 2)
    hacks = [_pred(f"hack-{i}", "retail") for i in range(6)]
    store, _ = keep_predictions(hacks, [], today)
    # six hack predictions open do not block world ones, and world ones stop at four
    world = [_pred(f"iran-{i}", "conflict") for i in range(5)]
    store, notes = keep_predictions(world, store, today)
    assert sum(p["kind"] == "conflict" for p in store) == 4
    assert any("4 world predictions are already open" in n for n in notes)
    store, _ = keep_predictions([{"id": "iran-0", "outcome": "yes", "outcome_note": "n", "outcome_url": "u"}], store, today)
    rec = prediction_record(store)
    assert rec["marked"] == 1 and rec["world"]["marked"] == 1 and rec["hacks"] == {"marked": 0}
