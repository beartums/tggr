"""Audio files tggr can't read: why, and what to do about each.

They never become tracks (core/tagger.py AUDIO_EXTENSIONS), so you can't
select, tag or delete them, and Clean up → Empty folders never removes a folder
holding one (ANY_AUDIO guard). The scanner lists them in the `unreadable` table
so the track list and Files tree can show them greyed with this explanation
instead of a folder that just looks empty.
"""
from __future__ import annotations

import os

from core import convert


def advice(ext: str) -> dict[str, str]:
    """{why, fix} for one extension."""
    e = ext.lower()
    up = e.lstrip(".").upper()
    if e in convert.TARGET:
        to = convert.TARGET[e].lstrip(".").upper()
        return {"why": f"tggr can't read or tag {up} files, so it can't list, edit or delete them.",
                "fix": f"Clean up → Convert audio turns them into {to}; the originals go to the trash "
                       f"(undo from History). The {to} files then show here like any track."}
    if e in convert.PROTECTED:
        return {"why": "A DRM-protected iTunes file: nothing can read or convert it.",
                "fix": "Download it again from Apple without DRM (iTunes Plus), or delete it with a file manager."}
    return {"why": f"tggr can't read {up} files, and Convert audio doesn't handle them.",
            "fix": f"Convert them to FLAC or MP3 outside tggr, or move them out of the library."}


def under(conn, directory: str, limit: int = 200) -> dict:
    """Unreadable files at or below `directory` that are still there, with advice."""
    d = os.path.normpath(directory)
    rows = conn.execute(
        "SELECT path, directory, filename, ext, size FROM unreadable"
        " WHERE directory = ? OR substr(directory, 1, ?) = ? ORDER BY path",
        (d, len(d) + 1, d + os.sep)).fetchall()
    rows = [r for r in rows if os.path.exists(r["path"])]   # gone since the scan (converted, moved)
    return {"total": len(rows), "files": [
        {"path": r["path"], "name": r["filename"], "directory": r["directory"], "ext": r["ext"],
         "size": r["size"], **advice(r["ext"])} for r in rows[:limit]]}


def counts(conn, directory: str) -> tuple[int, int]:
    """(tracks, unreadable files) at or below `directory`, from the DB."""
    d = os.path.normpath(directory)
    args = (d, len(d) + 1, d + os.sep)
    where = "WHERE directory = ? OR substr(directory, 1, ?) = ?"
    t = conn.execute(f"SELECT COUNT(*) FROM tracks {where}", args).fetchone()[0]
    u = conn.execute(f"SELECT COUNT(*) FROM unreadable {where}", args).fetchone()[0]
    return t, u
