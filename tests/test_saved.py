"""Saved moments: a note on a sighting, kept past the clean-up, changed only by who saved it or a supervisor."""
import time

from app.db import Database
from app.auth import LoginGate, OPERATOR


def _event(db, ts, snap):
    return db.add_event({"camera": "cam1", "track_uid": snap, "object": "person", "colour": "red", "zone": None, "ts": ts,
                         "conf": .9, "snapshot": snap, "video_pos": None, "source": "live", "x": .5, "y": .5, "w": .1, "h": .1})


def test_a_saved_sighting_and_its_picture_survive_the_clean_up(tmp_path):
    db = Database(tmp_path / "s.db")
    old = time.time() - 90 * 86400
    kept, gone = _event(db, old, "kept.jpg"), _event(db, old, "gone.jpg")
    db.execute("INSERT INTO saved (event_id, note, who, saved_ts) VALUES (?,?,?,?)", (kept, "look", "asha", time.time()))
    files = db.purge_before(time.time() - 86400)
    assert db.event(kept) and not db.event(gone)
    assert "gone.jpg" in files and "kept.jpg" not in files


def test_an_operator_may_use_saved_but_only_with_an_id():
    gate = LoginGate(None, lambda: None, None)
    assert gate.may(OPERATOR, "GET", "/api/saved") and gate.may(OPERATOR, "PUT", "/api/saved/7") and gate.may(OPERATOR, "DELETE", "/api/saved/7")
    assert not gate.may(OPERATOR, "PUT", "/api/saved/") and not gate.may(OPERATOR, "DELETE", "/api/saved") and not gate.may(OPERATOR, "POST", "/api/saved")
