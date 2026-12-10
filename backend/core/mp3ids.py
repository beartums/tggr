"""
Clean up → MP3 recording IDs: make each MP3's two recording-ID frames agree.

tggr used to write an MP3's recording ID only to TXXX "MusicBrainz Track Id",
but players and Aurral read the UFID frame (core/tagger.py UFID_OWNER). So an
MP3 tggr matched can carry a stale UFID, or none. Per file:

  add_ufid      TXXX, no UFID           -> UFID = TXXX
  replace_ufid  both, different         -> UFID = TXXX (what tggr last wrote)
  add_txxx      UFID, no TXXX           -> TXXX = UFID (tggr reads it either way)

A check reads every MP3 in the library (minutes on a NAS) in the background;
the fix writes what the last check found. Replacing a UFID changes the track's
identity in Aurral and the players, so each fix saves what it replaced to
<config>/mp3-recording-ids-<time>.json.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time

from core.config import settings
from core.database import db
from core.tagger import mp3_recording_ids, set_mp3_recording_id

logger = logging.getLogger("tggr.mp3ids")

_lock = threading.Lock()
state: dict = {"status": "idle", "action": None, "done": 0, "total": 0,
               "found": [], "fixed": None, "error": None, "log": None, "at": None}


def classify(txxx: str | None, ufid: str | None) -> tuple[str, str] | None:
    """(action, the ID both frames get), or None when they already agree."""
    if txxx and not ufid:
        return "add_ufid", txxx
    if txxx and ufid and txxx.lower() != ufid.lower():
        return "replace_ufid", txxx
    if ufid and not txxx:
        return "add_txxx", ufid
    return None


def _check() -> None:
    with db() as conn:
        rows = conn.execute("SELECT id, path FROM tracks WHERE lower(path) LIKE '%.mp3' ORDER BY path").fetchall()
    state.update(total=len(rows), done=0, found=[])
    found = []
    for i, (tid, path) in enumerate(rows):
        try:
            txxx, ufid = mp3_recording_ids(path)
        except Exception:
            txxx = ufid = None          # unreadable or gone: nothing to fix
        c = classify(txxx, ufid)
        if c:
            found.append({"id": tid, "path": path, "action": c[0], "to": c[1], "txxx": txxx, "ufid": ufid})
        state["done"] = i + 1
    state["found"] = found


def _fix() -> None:
    items = list(state["found"])
    state.update(total=len(items), done=0)
    fixed, failed, log = [], [], []
    from core import integrations
    for i, it in enumerate(items):
        try:
            txxx, ufid = mp3_recording_ids(it["path"])
            c = classify(txxx, ufid)
            if c:                              # re-read: skip a file changed since the check
                set_mp3_recording_id(it["path"], c[1])
                with db() as conn:
                    conn.execute("UPDATE tracks SET mb_track_id = ?, mtime = ? WHERE id = ?",
                                 (c[1], os.stat(it["path"]).st_mtime, it["id"]))
                log.append({"path": it["path"], "action": c[0], "txxx": txxx, "ufid": ufid, "now": c[1]})
                fixed.append(it["id"])
        except Exception as exc:
            failed.append({"path": it["path"], "error": str(exc)})
        state["done"] = i + 1
    name = None
    if log:
        name = os.path.join(str(settings.config_dir), f"mp3-recording-ids-{time.strftime('%Y%m%d-%H%M%S')}.json")
        with open(name, "w") as f:
            json.dump(log, f, indent=1)
        integrations.changed(*{os.path.dirname(x["path"]) for x in log})
    state.update(found=[], fixed={"files": len(fixed), "failed": failed}, log=name)
    logger.info("MP3 recording IDs: %d fixed, %d failed, log %s", len(fixed), len(failed), name)


def start(action: str) -> dict:
    """Start a check or a fix in the background; 409-style error if one is running."""
    with _lock:
        if state["status"] == "running":
            raise RuntimeError("A check or fix is already running")
        if action == "fix" and not state["found"]:
            raise ValueError("Nothing to fix: run a check first")
        state.update(status="running", action=action, error=None, at=time.time(),
                     **({"fixed": None, "log": None} if action == "check" else {}))

    def run():
        try:
            (_check if action == "check" else _fix)()
            state["status"] = "done"
        except Exception as exc:
            logger.exception("MP3 recording IDs %s failed", action)
            state.update(status="error", error=str(exc))
    threading.Thread(target=run, daemon=True, name=f"mp3ids-{action}").start()
    return status()


def status() -> dict:
    found = state["found"]
    counts = {a: sum(1 for f in found if f["action"] == a) for a in ("add_ufid", "replace_ufid", "add_txxx")}
    return {**{k: state[k] for k in ("status", "action", "done", "total", "fixed", "error", "log", "at")},
            "counts": counts, "found": found[:500], "found_total": len(found)}
