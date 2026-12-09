"""Age limits: trash items and History entries older than the days set in
Settings (trash_max_days, history_max_days; 0 = keep forever) are removed.

Run at startup and every few hours (core/tasks.py retention_loop). Without it
the trash grew until the config volume was full and every write failed with
"database or disk is full" (2026-11-30).

A trash item's age is the time stamped on its name (core/trash.py). Discarding trash breaks Undo for the History entries that
would restore from it, exactly as Empty trash always has.
"""
from __future__ import annotations

import shutil
import time

from core.config import settings

DAY = 86400


def trash_entry(f) -> dict:
    """One top-level trash item: name, kind, files, bytes, trashed_at."""
    from core import trash
    at = trash.trashed_at(f)
    base = {"name": f.name, "label": trash.display_name(f.name), "trashed_at": at}
    if f.is_dir():
        inside = [q for q in f.rglob("*") if q.is_file()]
        return {**base, "kind": "folder", "files": len(inside), "bytes": sum(q.stat().st_size for q in inside)}
    return {**base, "kind": "file", "files": 1, "bytes": f.stat().st_size}


def remove_trash_item(f) -> dict:
    e = trash_entry(f)
    if f.is_dir():
        shutil.rmtree(f)
    else:
        f.unlink()
    return e


def purge_trash(days: int, now: float | None = None) -> dict:
    """Remove trash items that arrived more than `days` days ago. 0 = none."""
    from core import trash
    removed, freed = 0, 0
    if days <= 0:
        return {"removed": 0, "bytes": 0}
    cutoff = (now or time.time()) - days * DAY
    for f in trash.items():
        try:
            if trash.trashed_at(f) < cutoff:
                e = remove_trash_item(f)
                removed += e["files"]
                freed += e["bytes"]
        except OSError:
            continue        # gone or unreadable: try again next round
    return {"removed": removed, "bytes": freed}


def purge_history(conn, days: int, now: float | None = None) -> int:
    """Delete History entries older than `days` days. 0 = none. Returns the count."""
    if days <= 0:
        return 0
    cutoff = (now or time.time()) - days * DAY
    return conn.execute("DELETE FROM change_log WHERE ts < ?", (cutoff,)).rowcount


last: dict = {}


def run() -> dict:
    """One round with the current settings; the result is kept in `last`."""
    from api.config import _load
    from core.database import db
    s = _load()
    out = {"at": time.time(), "trash": purge_trash(s.trash_max_days)}
    with db() as conn:
        out["history"] = purge_history(conn, s.history_max_days)
        from core import coverstore     # replaced/staged covers: kept as long as History
        out["covers"] = coverstore.purge(conn, s.history_max_days)
    last.clear()
    last.update(out)
    return out
