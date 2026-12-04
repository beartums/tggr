"""
When each track was first scanned (tracks.first_scanned_at): set by the
scanner when a file first enters the library, and kept by rescans and by
tggr's own moves (they update the row, never re-insert it).

Tracks from before this existed get their file's creation time instead
(statx birth time: the share reports it, Python's os.stat on Linux doesn't,
so GNU stat reads it), else the earlier of its mtime and its last scan.
"""
from __future__ import annotations

import logging
import os
import subprocess

logger = logging.getLogger("tggr.firstseen")

BATCH = 500


def birth_times(paths: list[str]) -> dict[str, float]:
    """{path: creation time} for the paths whose filesystem knows it."""
    out: dict[str, float] = {}
    if not paths:
        return out
    if hasattr(os.stat_result, "st_birthtime"):          # macOS, BSD, Windows
        for p in paths:
            try:
                out[p] = os.stat(p).st_birthtime
            except (OSError, AttributeError):
                pass
        return out
    for i in range(0, len(paths), 200):
        chunk = paths[i:i + 200]
        try:
            # stat reads the \t and \0 escapes itself (a real NUL can't go in an argument).
            res = subprocess.run(["stat", "--printf=%W\\t%n\\0", "--", *chunk],
                                 capture_output=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.warning("stat for creation times failed: %s", exc)
            return out
        out.update(parse(res.stdout))       # a missing file is just left out (stat exits 1)
    return out


def parse(stdout: bytes) -> dict[str, float]:
    """GNU stat's "%W\t%n\0" records -> {path: birth time}; 0 or "-" = unknown."""
    out = {}
    for item in stdout.split(b"\0"):
        w, _, name = item.partition(b"\t")
        try:
            t = float(w)
        except ValueError:
            continue
        if t > 0:
            out[os.fsdecode(name)] = t
    return out


def backfill(conn, should_stop=lambda: False) -> int:
    """Fill first_scanned_at where it's empty; returns how many rows were set."""
    done = 0
    while not should_stop():
        rows = conn.execute("SELECT id, path, mtime, scanned_at FROM tracks WHERE first_scanned_at IS NULL"
                            " LIMIT ?", (BATCH,)).fetchall()
        if not rows:
            break
        born = birth_times([r["path"] for r in rows])
        conn.executemany("UPDATE tracks SET first_scanned_at = ? WHERE id = ?",
                         [(born.get(r["path"]) or min(t for t in (r["mtime"], r["scanned_at"]) if t), r["id"])
                          for r in rows])
        conn.commit()
        done += len(rows)
    if done:
        logger.info("first scanned: filled %d existing tracks from file creation times", done)
    return done
