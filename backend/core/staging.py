"""
Staged changes: edits are held in the `staged` table and only reach the files
when they are written (apply). Every editing endpoint stages; with the
`stage_changes` setting off, the endpoint applies its own tracks right away,
so there is one write path either way.

A staged entry per track holds tag values that differ from the DB row and an
optional new path (organize / rename-on-save). Writing is one undoable change.

Each staging action is a Step: it records the entries it replaced, so staged
work can be undone one action at a time (newest first) before it is written.
Writing or discarding a track drops it from every step.

Folder moves/renames are staged separately (`staged_dirs`, src -> dst) and
written as one directory move, so cover art and other non-audio files come
along. Tracks under a staged folder show its destination as their new path.

Cover art is staged too. A track's embedded cover is a "cover" entry in its
staged tags (a core/coverstore.py token: "set:<stored image>" or "none"); a
folder's image (cover.jpg) is a row in `staged_folder_covers`. Writing keeps
the cover it replaces in the store, so History can put it back.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from collections import Counter
from pathlib import Path

from core.config import settings
from core.fileops import (
    MoveError, move_dir, move_file, prune_empty_dirs, root_for, same_filesystem,
)
from core import coverstore
from core.history import COVER, STAGEABLE, log_change, repoint_tracks, snapshot
from core.naming import NamingRules, current_rules, render_template
from core.tagger import write_tags

_UNSET = object()


class PlanError(Exception):
    pass


def _norm(v) -> str:
    return "" if v is None else str(v)


def load(conn, ids: list[int] | None = None) -> dict[int, dict]:
    """{track_id: {"tags": {...}, "new_path": str|None}} for staged tracks."""
    if ids is None:
        rows = conn.execute("SELECT * FROM staged").fetchall()
    else:
        if not ids:
            return {}
        ph = ",".join("?" * len(ids))
        rows = conn.execute(f"SELECT * FROM staged WHERE track_id IN ({ph})", ids).fetchall()
    return {
        r["track_id"]: {"tags": json.loads(r["tags"]), "new_path": r["new_path"],
                        **({"extras": r["extras"]} if r["extras"] is not None else {})}
        for r in rows
    }


def count(conn) -> int:
    """Staged changes: tracks, folder moves and folder covers."""
    return (conn.execute("SELECT COUNT(*) FROM staged").fetchone()[0]
            + conn.execute("SELECT COUNT(*) FROM staged_dirs").fetchone()[0]
            + conn.execute("SELECT COUNT(*) FROM staged_folder_covers").fetchone()[0])


# ── Folder covers ─────────────────────────────────────────────────────────────

def load_fcovers(conn) -> dict[str, str]:
    """{directory: token} for staged folder cover images."""
    return {r["directory"]: r["token"]
            for r in conn.execute("SELECT directory, token FROM staged_folder_covers ORDER BY directory")}


def _save_fcover(conn, directory: str, token: str | None) -> None:
    if token is None:
        conn.execute("DELETE FROM staged_folder_covers WHERE directory = ?", (directory,))
        return
    conn.execute(
        "INSERT INTO staged_folder_covers (directory, token, staged_at) VALUES (?, ?, ?) "
        "ON CONFLICT(directory) DO UPDATE SET token = excluded.token, staged_at = excluded.staged_at",
        (directory, token, time.time()),
    )


def stage_fcover(conn, directory: str, token: str, step: "Step | None" = None) -> bool:
    """Stage the folder's cover image: a stored image's token, or "none" to remove it.
    Removing when there is none (and none staged) is not a change: returns False."""
    from core.covers import read_folder
    if token == coverstore.NONE and directory not in load_fcovers(conn) and not read_folder(directory):
        return False
    if step:
        step.touch_fcover(directory)
    _save_fcover(conn, directory, token)
    return True


def discard_fcover(conn, directory: str) -> int:
    _forget(conn, [], fcovers=[directory])
    return conn.execute("DELETE FROM staged_folder_covers WHERE directory = ?", (directory,)).rowcount


# ── Folder moves ──────────────────────────────────────────────────────────────

def load_dirs(conn) -> dict[str, str]:
    return {r["src"]: r["dst"] for r in conn.execute("SELECT src, dst FROM staged_dirs ORDER BY src")}


def moved_path(path: str, dirs: dict[str, str]) -> str | None:
    """Where path ends up when the staged folder containing it moves."""
    for src in sorted(dirs, key=len, reverse=True):
        if path.startswith(src + "/"):
            return dirs[src] + path[len(src):]
    return None


def _save_dir(conn, src: str, dst: str | None) -> None:
    if dst is None:
        conn.execute("DELETE FROM staged_dirs WHERE src = ?", (src,))
        return
    conn.execute(
        "INSERT INTO staged_dirs (src, dst, staged_at) VALUES (?, ?, ?) "
        "ON CONFLICT(src) DO UPDATE SET dst = excluded.dst, staged_at = excluded.staged_at",
        (src, dst, time.time()),
    )


def _under(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder + "/")


def stage_dir(conn, src: str, dst: str, step: "Step | None" = None) -> None:
    """Stage moving folder src to dst. Raises PlanError when it can't be done."""
    from api.config import get_library_roots, get_music_dirs

    src, dst = os.path.normpath(src), os.path.normpath(dst)
    roots = get_library_roots()
    if not Path(src).is_dir():
        raise PlanError("folder not found")
    if src == dst:
        raise PlanError("that is where it already is")
    if src in {str(r) for r in roots} or src in {os.path.normpath(d) for d in get_music_dirs()}:
        raise PlanError("a library root can't be moved or renamed")
    if any(_under(str(r), src) for r in roots):
        raise PlanError("this folder holds library roots; it can't be moved or renamed")
    if _under(dst, src):
        raise PlanError("can't move a folder inside itself")
    root = root_for(dst, roots)
    if root is None or str(root) == dst:
        raise PlanError("destination must be inside a library root")
    if Path(dst).exists() and not _same(src, dst):
        raise PlanError("destination already exists")
    dirs = load_dirs(conn)
    for other in dirs:
        if other != src and (_under(other, src) or _under(src, other)):
            raise PlanError("a folder above or inside this one is already staged to move")
        if other != src and dirs[other] == dst:
            raise PlanError("another staged folder has the same destination")
    n = len(src) + 1
    busy = conn.execute(
        "SELECT COUNT(*) FROM staged s JOIN tracks t ON t.id = s.track_id "
        "WHERE s.new_path IS NOT NULL AND (t.directory = ? OR substr(t.directory, 1, ?) = ?)",
        (src, n, src + "/"),
    ).fetchone()[0]
    if busy:
        raise PlanError(f"{busy} track(s) in this folder already have staged moves -- write or discard them first")
    if step:
        step.touch_dir(src)
    _save_dir(conn, src, dst)


def effective(row, entry: dict | None) -> dict:
    """The row as it will be once its staged tags are written."""
    d = dict(row)
    if entry:
        d.update(entry["tags"])
        cover = d.pop(COVER, None)
        if cover:
            d["has_cover"] = 0 if cover == coverstore.NONE else 1
    return d


def _save(conn, track_id: int, tags: dict, new_path: str | None, extras: int | None = None) -> None:
    if not tags and not new_path:
        conn.execute("DELETE FROM staged WHERE track_id = ?", (track_id,))
        return
    conn.execute(
        "INSERT INTO staged (track_id, tags, new_path, staged_at, extras) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(track_id) DO UPDATE SET tags = excluded.tags, "
        "new_path = excluded.new_path, staged_at = excluded.staged_at, extras = excluded.extras",
        (track_id, json.dumps(tags), new_path, time.time(), extras if new_path else None),
    )


class Step:
    """One staging action; call save() when done to make it undoable."""

    def __init__(self, conn, summary: str):
        self.conn, self.summary = conn, summary
        self.prev: dict[int, dict | None] = {}
        self.prev_dirs: dict[str, str | None] = {}
        self.prev_fcovers: dict[str, str | None] = {}

    def touch(self, track_id: int) -> None:
        if track_id not in self.prev:
            self.prev[track_id] = load(self.conn, [track_id]).get(track_id)

    def touch_dir(self, src: str) -> None:
        if src not in self.prev_dirs:
            self.prev_dirs[src] = load_dirs(self.conn).get(src)

    def touch_fcover(self, directory: str) -> None:
        if directory not in self.prev_fcovers:
            self.prev_fcovers[directory] = load_fcovers(self.conn).get(directory)

    def save(self) -> int | None:
        now = load(self.conn, list(self.prev))
        changed: dict = {str(t): p for t, p in self.prev.items() if p != now.get(t)}
        dirs_now = load_dirs(self.conn)
        changed.update({DIR_KEY + s: d for s, d in self.prev_dirs.items() if d != dirs_now.get(s)})
        fc_now = load_fcovers(self.conn)
        changed.update({FCOVER_KEY + s: t for s, t in self.prev_fcovers.items() if t != fc_now.get(s)})
        if not changed:
            return None
        if "{fields}" in self.summary:
            self.summary = self.summary.replace("{fields}", _changed_fields(self.prev, now))

        def after_of(k):
            if k.startswith(DIR_KEY):
                return dirs_now.get(k[len(DIR_KEY):])
            if k.startswith(FCOVER_KEY):
                return fc_now.get(k[len(FCOVER_KEY):])
            return now.get(int(k))
        after = {k: after_of(k) for k in changed}
        return self.conn.execute(
            "INSERT INTO staged_steps (ts, summary, data, after) VALUES (?, ?, ?, ?)",
            (time.time(), self.summary, json.dumps(changed), json.dumps(after)),
        ).lastrowid


DIR_KEY = "dir:"  # step keys for folder moves; track keys are the id
FCOVER_KEY = "fcover:"  # step keys for folder cover images


def _is_track_key(k: str) -> bool:
    return not (k.startswith(DIR_KEY) or k.startswith(FCOVER_KEY))


def _changed_fields(prev: dict, now: dict) -> str:
    """'genre, year' -- what a step changed, for its label."""
    fields: list[str] = []
    for t, p in prev.items():
        a, b = p or {"tags": {}, "new_path": None}, now.get(t) or {"tags": {}, "new_path": None}
        for k in sorted(set(a["tags"]) | set(b["tags"])):
            if a["tags"].get(k) != b["tags"].get(k) and k not in fields:
                fields.append(k)
        if a["new_path"] != b["new_path"] and "location" not in fields:
            fields.append("location")
    names = [f.replace("_", " ") for f in fields]
    return ", ".join(names[:3]) + (f" +{len(names) - 3}" if len(names) > 3 else "") or "tags"


def last_step(conn) -> dict | None:
    r = conn.execute(
        "SELECT id, ts, summary, data FROM staged_steps ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if not r:
        return None
    return {"id": r["id"], "ts": r["ts"], "summary": r["summary"], "count": len(json.loads(r["data"]))}


def step_count(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM staged_steps").fetchone()[0]


def undo_step(conn) -> dict:
    """Put back what the newest staging action replaced. Raises ValueError if none."""
    r = conn.execute("SELECT * FROM staged_steps ORDER BY id DESC LIMIT 1").fetchone()
    if not r:
        raise ValueError("Nothing staged to undo")
    restored = 0
    for tid, prev in json.loads(r["data"]).items():
        if not _is_track_key(tid):
            continue
        tid = int(tid)
        if not conn.execute("SELECT 1 FROM tracks WHERE id = ?", (tid,)).fetchone():
            continue
        if prev is None:
            _save(conn, tid, {}, None)
        else:
            _save(conn, tid, prev["tags"], prev["new_path"], prev.get("extras"))
        restored += 1
    for key, prev in json.loads(r["data"]).items():
        if key.startswith(DIR_KEY):
            _save_dir(conn, key[len(DIR_KEY):], prev)
            restored += 1
        elif key.startswith(FCOVER_KEY):
            _save_fcover(conn, key[len(FCOVER_KEY):], prev)
            restored += 1
    conn.execute("DELETE FROM staged_steps WHERE id = ?", (r["id"],))
    return {"summary": r["summary"], "restored": restored}


def _forget(conn, ids: list[int] | None, dirs: list[str] = (), fcovers: list[str] = ()) -> None:
    """Drop tracks/folders/folder covers from every step (written or discarded)."""
    if ids is None:
        conn.execute("DELETE FROM staged_steps")
        return
    gone = {str(i) for i in ids} | {DIR_KEY + d for d in dirs} | {FCOVER_KEY + d for d in fcovers}
    for r in conn.execute("SELECT id, data, after FROM staged_steps").fetchall():
        data = json.loads(r["data"])
        kept = {k: v for k, v in data.items() if k not in gone}
        if len(kept) == len(data):
            continue
        if kept:
            after = json.loads(r["after"]) if r["after"] else None
            if after is not None:
                after = {k: v for k, v in after.items() if k not in gone}
            conn.execute("UPDATE staged_steps SET data = ?, after = ? WHERE id = ?",
                         (json.dumps(kept), json.dumps(after) if after is not None else None, r["id"]))
        else:
            conn.execute("DELETE FROM staged_steps WHERE id = ?", (r["id"],))


def _track_lines(row, prev: dict | None, after: dict | None) -> list[dict]:
    """One line per change a step made to a track: each tag, and the path."""
    a, b = prev or {"tags": {}, "new_path": None}, after or {"tags": {}, "new_path": None}
    name = row["title"] or row["filename"]
    lines = []
    for f in sorted(set(a["tags"]) | set(b["tags"])):
        if f == COVER:            # tokens; "current" = whatever the file holds now
            old, new = a["tags"].get(f, "current"), b["tags"].get(f, "current")
            if old != new:
                lines.append({"kind": "tag", "id": row["id"], "name": name, "field": f, "old": old, "new": new})
            continue
        old = a["tags"].get(f, row[f]) if f in a["tags"] else row[f]
        new = b["tags"].get(f, row[f]) if f in b["tags"] else row[f]
        if _norm(old) != _norm(new):
            lines.append({"kind": "tag", "id": row["id"], "name": name, "field": f, "old": old, "new": new})
    old_p, new_p = a["new_path"] or row["path"], b["new_path"] or row["path"]
    if old_p != new_p:
        lines.append({"kind": "path", "id": row["id"], "name": name, "old": old_p, "new": new_p})
    return lines


def describe(conn) -> dict:
    """
    Staged changes grouped by the action that staged them (newest first),
    one line per change, plus anything staged outside a recorded action.
    """
    steps = conn.execute("SELECT * FROM staged_steps ORDER BY id DESC").fetchall()
    entries, dirs = load(conn), load_dirs(conn)
    ids = set(entries)
    for s in steps:
        ids |= {int(k) for k in json.loads(s["data"]) if _is_track_key(k)}
    rows = {}
    for chunk in (list(ids)[i:i + 900] for i in range(0, len(ids), 900)):
        ph = ",".join("?" * len(chunk))
        rows.update({r["id"]: r for r in conn.execute(f"SELECT * FROM tracks WHERE id IN ({ph})", chunk)})

    def dir_line(src, old_dst, new_dst):
        return {"kind": "folder", "src": src, "old": old_dst, "new": new_dst,
                "tracks": conn.execute(
                    "SELECT COUNT(*) FROM tracks WHERE directory = ? OR substr(directory, 1, ?) = ?",
                    (src, len(src) + 1, src + "/")).fetchone()[0]}

    def fcover_line(d, old, new):
        return {"kind": "folder_cover", "dir": d, "old": old or "current", "new": new or "current"}

    covered_tracks: set[int] = set()
    covered_dirs: set[str] = set()
    covered_fcovers: set[str] = set()
    out = []
    for s in steps:
        data = json.loads(s["data"])
        after = json.loads(s["after"]) if s["after"] else None
        lines = []
        for k, prev in data.items():
            if k.startswith(DIR_KEY):
                src = k[len(DIR_KEY):]
                covered_dirs.add(src)
                if after is not None:
                    lines.append(dir_line(src, prev, after.get(k)))
            elif k.startswith(FCOVER_KEY):
                d = k[len(FCOVER_KEY):]
                covered_fcovers.add(d)
                if after is not None:
                    lines.append(fcover_line(d, prev, after.get(k)))
            else:
                tid = int(k)
                covered_tracks.add(tid)
                if after is not None and tid in rows:
                    lines += _track_lines(rows[tid], prev, after.get(k))
        out.append({"id": s["id"], "ts": s["ts"], "summary": s["summary"], "count": len(data),
                    "details": after is not None, "lines": lines})

    other = []
    for tid, e in entries.items():
        if tid not in covered_tracks and tid in rows:
            other += _track_lines(rows[tid], None, e)
    for src, dst in dirs.items():
        if src not in covered_dirs:
            other.append(dir_line(src, None, dst))
    for d, tok in load_fcovers(conn).items():
        if d not in covered_fcovers:
            other.append(fcover_line(d, None, tok))
    return {"count": count(conn), "steps": out, "other": other}


def stage(conn, row, tags: dict | None = None, new_path=_UNSET, step: Step | None = None,
          extras=_UNSET) -> None:
    """Merge tags (and/or a new path) into row's staged entry. extras: bring the
    folder's other files along (1), leave them (0), or the default (None)."""
    if step:
        step.touch(row["id"])
    cur = load(conn, [row["id"]]).get(row["id"], {"tags": {}, "new_path": None})
    merged = {**cur["tags"], **{k: v for k, v in (tags or {}).items() if k in STAGEABLE or k == COVER}}
    # A value equal to what is on file is not a change (a cover: removing one that isn't there).
    merged = {k: v for k, v in merged.items()
              if (not (v == coverstore.NONE and row["has_cover"] == 0) if k == COVER else _norm(v) != _norm(row[k]))}
    path = cur["new_path"] if new_path is _UNSET else new_path
    if path == row["path"]:
        path = None
    _save(conn, row["id"], merged, path, cur.get("extras") if extras is _UNSET else extras)


def plan_path(row, tags: dict, template: str, roots: list[Path], rules: NamingRules | None = None) -> str:
    """Absolute destination for row under its library root. Raises PlanError."""
    root = root_for(row["path"], roots)
    if root is None:
        raise PlanError("not inside a library root (see Settings → Library roots)")
    try:
        rel = render_template(template, tags, Path(row["path"]).suffix, rules or current_rules())
    except (KeyError, ValueError, IndexError) as exc:
        raise PlanError(f"bad template: {exc}")
    return str(root / rel)


def stage_edit(conn, row, tags: dict, step: Step | None = None) -> None:
    """Stage a tag edit; with rename-on-save, also stage the matching path."""
    from api.config import _load as load_settings, get_library_roots
    from core.layout import template_for

    stage(conn, row, tags, step=step)
    app = load_settings()
    if app.rename_on_save and not moved_path(row["path"], load_dirs(conn)):
        entry = load(conn, [row["id"]]).get(row["id"])
        roots = get_library_roots()
        from core.groups import LayoutConflict
        try:
            from core.layout import folder_discs
            discs = folder_discs(conn, [row["directory"]])[row["directory"]]
            dest = plan_path(row, {**effective(row, entry), "folder_discs": discs}, template_for(conn, row), roots,
                             NamingRules.from_settings(app))
        except (PlanError, LayoutConflict):
            return  # leave the file where it is (a group conflict shows in Quality)
        stage(conn, row, new_path=dest, step=step)


def discard(conn, ids: list[int] | None = None, dirs: list[str] | None = None) -> int:
    """Drop staged changes: everything when both are None, else just these."""
    if ids is None and dirs is None:
        _forget(conn, None)
        return (conn.execute("DELETE FROM staged").rowcount
                + conn.execute("DELETE FROM staged_dirs").rowcount
                + conn.execute("DELETE FROM staged_folder_covers").rowcount)
    ids, dirs = ids or [], dirs or []
    _forget(conn, ids, dirs)
    n = 0
    if ids:
        ph = ",".join("?" * len(ids))
        n += conn.execute(f"DELETE FROM staged WHERE track_id IN ({ph})", ids).rowcount
    for d in dirs:
        n += conn.execute("DELETE FROM staged_dirs WHERE src = ?", (d,)).rowcount
    return n


def discard_part(conn, tid: int, field: str) -> bool:
    """
    Drop one staged field (or the move, field "path") from one track, whichever
    action staged it. It also leaves every action's record, so undoing an
    action later can't bring it back.
    """
    entry = load(conn, [tid]).get(tid)
    if not entry:
        return False
    tags, new_path = dict(entry["tags"]), entry["new_path"]
    if field == "path":
        if new_path is None:
            return False
        new_path = None
    elif field in tags:
        del tags[field]
    else:
        return False
    _save(conn, tid, tags, new_path, entry.get("extras"))
    key = str(tid)
    for r in conn.execute("SELECT id, data, after FROM staged_steps").fetchall():
        data = json.loads(r["data"])
        if key not in data:
            continue
        after = json.loads(r["after"]) if r["after"] else None

        def drop(e):
            if e is None:
                return None
            e = {"tags": {k: v for k, v in e["tags"].items() if k != field}, "new_path": e["new_path"]}
            if field == "path":
                e["new_path"] = None
            return e
        data[key] = drop(data[key])
        if after is not None and key in after:
            after[key] = drop(after[key])
        empty = {"tags": {}, "new_path": None}
        if (data[key] or empty) == ((after or {}).get(key) or empty):       # nothing left of it in this action
            data.pop(key)
            if after is not None:
                after.pop(key, None)
        if data:
            conn.execute("UPDATE staged_steps SET data = ?, after = ? WHERE id = ?",
                         (json.dumps(data), json.dumps(after) if after is not None else None, r["id"]))
        else:
            conn.execute("DELETE FROM staged_steps WHERE id = ?", (r["id"],))
    return True


def discard_step(conn, step_id: int) -> int:
    """
    Drop what one action staged, in any order: each field or move it set that
    is still staged as it left it. Later actions' changes stay.
    """
    r = conn.execute("SELECT * FROM staged_steps WHERE id = ?", (step_id,)).fetchone()
    if not r:
        raise ValueError("No such staged action")
    if not r["after"]:
        raise ValueError("This action was staged before details were recorded: use Discard all")
    after, dirs, fcs, n = json.loads(r["after"]), load_dirs(conn), load_fcovers(conn), 0
    for key, a in after.items():
        if key.startswith(DIR_KEY):
            src = key[len(DIR_KEY):]
            if a is not None and dirs.get(src) == a:
                discard(conn, [], [src]); n += 1
            continue
        if key.startswith(FCOVER_KEY):
            d = key[len(FCOVER_KEY):]
            if a is not None and fcs.get(d) == a:
                n += discard_fcover(conn, d)
            continue
        cur = load(conn, [int(key)]).get(int(key))
        if not cur or not a:
            continue
        for f, v in a["tags"].items():
            if cur["tags"].get(f) == v and discard_part(conn, int(key), f):
                n += 1
        if a["new_path"] and cur["new_path"] == a["new_path"] and discard_part(conn, int(key), "path"):
            n += 1
    conn.execute("DELETE FROM staged_steps WHERE id = ?", (step_id,))
    return n


def apply(conn, ids: list[int] | None = None, summary: str | None = None,
          dirs: list[str] | None = None, progress=None) -> dict:
    """
    Write staged changes to the files. Per track: tags first, then the move;
    then folder moves (whole folders). Everything when ids and dirs are None.
    Each track/folder is committed on its own, so a failure part-way leaves
    everything written recorded and everything unwritten still staged.
    progress(done, total, name) is called before each track and folder.
    """
    from api.config import get_library_roots

    entries = load(conn, ids)
    staged_dirs = load_dirs(conn)
    fcovers = load_fcovers(conn)
    if ids is not None or dirs is not None:
        staged_dirs = {s: d for s, d in staged_dirs.items() if s in (dirs or [])}
        # A folder's cover goes with its tracks: written when any of them is.
        mine = set(dirs or [])
        for i in range(0, len(ids or []), 900):
            part = ids[i:i + 900]
            mine.update(r[0] for r in conn.execute(
                f"SELECT DISTINCT directory FROM tracks WHERE id IN ({','.join('?' * len(part))})", part))
        fcovers = {d: t for d, t in fcovers.items() if d in mine}
    if not entries and not staged_dirs and not fcovers:
        return {"applied": 0, "errors": [], "change_id": None}

    ph = ",".join("?" * len(entries))
    rows = {
        r["id"]: r
        for r in conn.execute(f"SELECT * FROM tracks WHERE id IN ({ph})", list(entries)).fetchall()
    } if entries else {}
    # Every file and folder must still be where the scan found it. If any is
    # gone the DB is stale (moved or deleted behind tggr's back): write
    # nothing and say so once, rather than failing track by track.
    missing = [{"id": tid, "name": r["title"] or r["filename"], "error": "file missing"}
               for tid, r in rows.items() if not Path(r["path"]).exists()]
    missing += [{"dir": s, "name": Path(s).name, "error": "folder missing"}
                for s in [*staged_dirs, *fcovers] if not Path(s).is_dir()]
    if missing:
        return {"applied": 0, "folders": 0, "errors": missing, "missing": len(missing), "change_id": None}

    # Two tracks headed for the same file: refuse both.
    dests = Counter(e["new_path"] for e in entries.values() if e["new_path"])
    roots = get_library_roots()

    total, done = len(entries) + len(staged_dirs) + len(fcovers), 0

    def tick(name: str) -> None:
        nonlocal done
        if progress:
            progress(done, total, name)
        done += 1

    errors: list[dict] = []
    snaps: dict[int, dict] = {}   # first (pre-change) snapshot per track
    changed: dict[int, dict] = {}  # what was set on each track, for per-field undo
    vacated: list[Path] = []
    went: dict[str, str] = {}          # old path -> new path, for each track moved
    choice: dict[str, set[int]] = {}   # folder -> the extras choices its moved tracks carry
    for tid, entry in entries.items():
        row = rows.get(tid)
        tick(row["title"] or row["filename"] if row else "")
        if row is None:
            discard(conn, [tid])
            continue
        tags, new = entry["tags"], entry["new_path"]
        name = row["title"] or row["filename"]
        if new:
            problem = None
            if dests[new] > 1:
                problem = "another staged track has the same destination"
            elif not same_filesystem(row["path"], new):
                problem = (
                    "destination is on a different filesystem -- outside the "
                    "mounted library? Check Settings → Library roots"
                )
            elif Path(new).exists() and not _same(row["path"], new):
                problem = "destination already exists"
            if problem:
                errors.append({"id": tid, "name": name, "error": problem})
                continue

        snap = snapshot(row)
        cover = tags.get(COVER)
        tags = {k: v for k, v in tags.items() if k != COVER}
        if tags:
            try:
                write_tags(row["path"], tags)
            except Exception as exc:
                errors.append({"id": tid, "name": name, "error": f"tag write failed: {exc}"})
                continue
        cover_failed = False
        if cover:
            try:
                snap[COVER] = write_track_cover(conn, row, cover)
            except Exception as exc:  # noqa: BLE001 -- the cover stays staged; the tags are done
                errors.append({"id": tid, "name": name, "error": f"cover write failed: {exc}"})
                cover_failed = True
                cover = None

        moved_to = None
        if new:
            try:
                move_file(row["path"], new)
                moved_to = new
            except (MoveError, OSError) as exc:
                errors.append({"id": tid, "name": name, "error": f"move failed: {exc}"})

        sets = dict(tags)
        if moved_to:
            dest = Path(moved_to)
            sets.update(path=moved_to, filename=dest.name, directory=str(dest.parent))
            vacated.append(Path(row["path"]).parent)
            went[row["path"]] = moved_to
            if entry.get("extras") is not None:
                choice.setdefault(str(Path(row["path"]).parent), set()).add(entry["extras"])
        if tags or moved_to or cover:
            changed[tid] = {**tags, **({"path": moved_to} if moved_to else {}), **({COVER: cover} if cover else {})}
        if sets:
            sets["tagged_at"] = time.time()
            conn.execute(
                f"UPDATE tracks SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
                [*sets.values(), tid],
            )
        # Keep a failed move (or cover) staged so it can be retried; the tags are done.
        keep = {COVER: entry["tags"][COVER]} if cover_failed else {}
        _save(conn, tid, keep, None if (moved_to or not new) else new)
        if not keep:
            _forget(conn, [tid])
        conn.commit()
        if sets or cover:
            snaps.setdefault(tid, snap)

    # Folder cover images, before folder moves (they travel with their folder).
    folder_covers: list[dict] = []
    for d, token in fcovers.items():
        tick(Path(d).name)
        try:
            folder_covers.append(write_folder_cover(conn, d, token))
        except Exception as exc:  # noqa: BLE001 -- stays staged
            errors.append({"dir": d, "name": Path(d).name, "error": f"folder cover write failed: {exc}"})
            continue
        _save_fcover(conn, d, None)
        _forget(conn, [], fcovers=[d])
        conn.commit()

    moved_dirs: list[dict] = []
    for src, dst in staged_dirs.items():
        tick(Path(src).name)
        problem = None
        if not Path(src).is_dir():
            problem = "folder no longer exists"
        elif Path(dst).exists() and not _same(src, dst):
            problem = "destination already exists"
        elif not same_filesystem(src, dst):
            problem = "destination is on a different filesystem -- outside the mounted library?"
        if problem:
            errors.append({"dir": src, "name": Path(src).name, "error": problem})
            continue
        n = len(src) + 1
        under = conn.execute(
            "SELECT * FROM tracks WHERE directory = ? OR substr(directory, 1, ?) = ?",
            (src, n, src + "/"),
        ).fetchall()
        try:
            move_dir(src, dst)
        except (MoveError, OSError) as exc:
            errors.append({"dir": src, "name": Path(src).name, "error": f"move failed: {exc}"})
            continue
        for r in under:
            snaps.setdefault(r["id"], snapshot(r))
        repoint_tracks(conn, src, dst)
        _save_dir(conn, src, None)
        _forget(conn, [], [src])
        conn.commit()
        moved_dirs.append({"src": src, "dst": dst})
        vacated.append(Path(src).parent)

    if progress:
        progress(total, total, "")
    moved_files = _bring_extras(conn, went, choice)
    for d in set(vacated) | {Path(m["src"]).parent for m in moved_files}:
        stop = root_for(d, roots) or settings.music_dir
        prune_empty_dirs(d, stop)
    # Folder covers moved with the files: note them where they are now.
    from core.covers import recheck_folders
    recheck_folders(conn, {str(Path(p).parent) for pair in went.items() for p in pair}
                    | {x for m in moved_dirs for x in (m["src"], m["dst"])}
                    | {str(Path(m[k]).parent) for m in moved_files for k in ("src", "dst")})

    n = len(snaps)
    if not summary:
        summary = f"Wrote changes to {n} track{'s' if n != 1 else ''}"
        if moved_dirs:
            summary += f" ({len(moved_dirs)} folder{'s' if len(moved_dirs) != 1 else ''} moved)"
        if folder_covers:
            summary += f" ({len(folder_covers)} folder cover{'s' if len(folder_covers) != 1 else ''})"
    change_id = log_change(conn, "tag_edit", summary, list(snaps.values()), moved_dirs, moved_files, changed,
                           folder_covers)
    return {"applied": n, "folders": len(moved_dirs), "folder_covers": len(folder_covers),
            "errors": errors, "change_id": change_id}


def write_track_cover(conn, row, token: str) -> str:
    """Embed (or remove) a track's cover; returns the token of what was there before."""
    from core.covers import note_track
    from core.tagger import read_cover, remove_cover, write_cover
    new = None if token == coverstore.NONE else coverstore.get(token)   # missing image: fail before touching
    old = read_cover(row["path"])
    before = coverstore.put(*old) if old else coverstore.NONE
    if new is None:
        remove_cover(row["path"])
        note_track(conn, row, None)
    else:
        write_cover(row["path"], *new)
        note_track(conn, row, new[1])
    return before


def write_folder_cover(conn, directory: str, token: str) -> dict:
    """Put the folder's cover image in place (the old one goes to the trash); a record for undo."""
    from core import covers, integrations, trash
    new = None if token == coverstore.NONE else coverstore.get(token)
    old = covers.read_folder(directory)
    rec: dict = {"dir": directory, "old": None, "old_trash": None, "new": None}
    if old:
        rec.update(old=str(old[0]), old_trash=str(trash.move_in(old[0], f"cover_{uuid.uuid4().hex[:8]}_{old[0].name}")))
    if new is not None:
        dest = Path(directory) / ("cover" + covers.ext_for(new[0]))
        dest.write_bytes(new[1])
        rec["new"] = str(dest)
        covers.record_folder(conn, directory, dest.name, new[1])
    else:
        covers.record_folder(conn, directory, None)
    integrations.changed(directory)
    return rec


def remaining(conn, folders) -> dict[str, int]:
    """Tracks the library index still has directly in each folder."""
    out = {}
    for d in folders:
        out[str(d)] = conn.execute("SELECT COUNT(*) FROM tracks WHERE directory = ?", (str(d),)).fetchone()[0]
    return out


def occupied(conn, moves: dict[str, str]) -> set[str]:
    """Destination folders holding tracks other than the ones moving in."""
    arriving: dict[str, set[str]] = {}
    for o, n in moves.items():
        arriving.setdefault(str(Path(n).parent), set()).update({o, n})
    out = set()
    for d, paths in arriving.items():
        there = {r[0] for r in conn.execute("SELECT path FROM tracks WHERE directory = ?", (d,))}
        if there - paths:
            out.add(d)
    return out


def _bring_extras(conn, went: dict[str, str], choice: dict[str, set[int]]) -> list[dict]:
    """
    After the tracks moved: each folder's other files (core/extras.py) follow
    when its tracks' extras choice says so, or by default when the whole album
    left. A name already taken at the destination keeps what is there; the
    incoming one goes to the trash. Undo moves them all back.
    """
    from core import extras
    if not went:
        return []
    folders = {Path(o).parent for o in went} | {Path(o).parent.parent for o in went}
    moved = []
    for p in extras.plan(went, remaining(conn, folders), occupied(conn, went)):
        picked = choice.get(p.src, set())
        if p.parent_of_discs:   # follows its disc folders' choice
            picked = set().union(*(v for k, v in choice.items() if Path(k).parent == Path(p.src)))
        bring = 0 not in picked if picked else p.whole
        if not bring:
            continue
        for src, dst in p.items:
            to = Path(dst) if dst else None
            if to is None or to.exists():
                from core import trash
                to = trash.path_for(f"leftover_{uuid.uuid4().hex[:8]}_{Path(src).name}")
            try:
                move_file(src, to)
            except (MoveError, OSError):
                continue  # stays; the folder just isn't pruned
            moved.append({"src": src, "dst": str(to)})
    return moved


def _same(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False
