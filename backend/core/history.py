"""
Change history + undo for destructive actions (tag edits, renames, removals).

Each undoable action records a JSON snapshot of the affected rows *before* the
change. Undo replays that snapshot: rewriting tags to disk, moving renamed files
back, and re-inserting removed rows. Cover art written from staging is
tracked: the cover it replaced is kept (core/coverstore.py) and put back.

Undo checks the files, not just the rows: a track whose file is gone (or whose
tags can't be written back) is reported as missing and its row is left alone,
so the DB never claims a restore that didn't happen on disk.

Undo goes newest-first per track: a change can't be undone while a later,
still-applied change touched the same tracks (its snapshot would be stale).
Each track is committed on its own; a change is only marked undone when every
track was restored, so re-running an undo after fixing the cause is safe.
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

from core.config import settings
from core.fileops import MoveError, move_file, prune_empty_dirs, root_for
from core.tagger import MB_FIELDS, READ_LATE_FIELDS, TAG_FIELDS, write_tags

# Columns restored when undoing a tag edit (writable to file + DB).
_MB_FIELDS = MB_FIELDS
_WRITABLE = TAG_FIELDS + _MB_FIELDS + READ_LATE_FIELDS
# Fields a staged edit may change (core/staging.py).
STAGEABLE = _WRITABLE
# Embedded cover art: staged and logged like a field, as a core/coverstore.py token.
COVER = "cover"

# Full column set, used to re-insert a removed row verbatim.
_ALL_COLUMNS = [
    "id", "path", "filename", "directory", "format", "size", "mtime", "duration",
    "bitrate", "sample_rate", "channels",
    *TAG_FIELDS, *_MB_FIELDS, *READ_LATE_FIELDS, "scanned_at", "tagged_at", "first_scanned_at",
]


def snapshot(row) -> dict:
    """Full dict snapshot of a track row (sqlite3.Row or dict)."""
    have = set(row.keys())
    return {k: (row[k] if k in have else None) for k in _ALL_COLUMNS}


def log_change(conn, kind: str, summary: str, snapshots: list[dict],
               dirs: list[dict] | None = None, files: list[dict] | None = None,
               changes: dict[int, dict] | None = None, folder_covers: list[dict] | None = None) -> int | None:
    """
    Record an undoable change within the caller's transaction. Returns its id.
    `dirs` are whole-folder moves ({src, dst}) made by the change; undo moves
    each folder back in one piece before restoring the tracks. `files` are
    other files it moved ({src, dst}: cover art out of emptied folders),
    moved back after the tracks. `changes` is what it set on each track
    ({track id: {field: new value, "path": new path if moved}}): with it, any
    one field or move can be undone on its own (undo_part). `folder_covers` are
    folder images it wrote ({dir, new, old, old_trash}); undo puts the old back.
    """
    if not snapshots and not dirs and not files and not folder_covers:
        return None
    data = {"tracks": snapshots, **({"dirs": dirs} if dirs else {}), **({"files": files} if files else {}),
            **({"changes": {str(k): v for k, v in changes.items()}} if changes else {}),
            **({"folder_covers": folder_covers} if folder_covers else {})}
    cur = conn.execute(
        "INSERT INTO change_log (ts, kind, summary, data, undone) VALUES (?, ?, ?, ?, 0)",
        (time.time(), kind, summary, json.dumps(data)),
    )
    return cur.lastrowid


def list_changes(conn, limit: int = 50) -> list[dict]:
    rows = conn.execute(
        "SELECT id, ts, kind, summary, undone, "
        "json_array_length(data, '$.tracks') AS count FROM change_log "
        "ORDER BY id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]


def undo_change(conn, change_id: int) -> dict:
    """Reverse a logged change. Returns {restored, kind}. Raises ValueError if invalid."""
    row = conn.execute(
        "SELECT * FROM change_log WHERE id = ?", (change_id,)
    ).fetchone()
    if not row:
        raise ValueError("Change not found")
    if row["undone"]:
        raise ValueError("Change already undone")

    payload = json.loads(row["data"])
    tracks = payload.get("tracks", [])
    _check_newest(conn, change_id, {t["id"] for t in tracks})
    errors: list[dict] = []
    ids = [t["id"] for t in tracks]
    # Folders whose cover may move (folder moves, extras, tracks); other kinds keep their own shapes.
    touched = _dirs_of(conn, ids)
    if row["kind"] in ("tag_edit", "delete_files"):
        touched |= {d[k] for d in payload.get("dirs", []) for k in ("src", "dst")} \
            | {str(Path(f[k]).parent) for f in payload.get("files", []) for k in ("src", "dst")} \
            | {f["dir"] for f in payload.get("folder_covers", [])}
    if row["kind"] == "tag_edit":
        _undo_dir_moves(conn, payload.get("dirs", []), errors)
        restored = _undo_tag_edits(conn, tracks, errors, payload.get("changes"), _undone(payload))
        _undo_file_moves(payload.get("files", []), errors)
        _undo_folder_covers(payload.get("folder_covers", []), errors)
    elif row["kind"] == "remove":
        restored = _undo_removes(conn, tracks)
    elif row["kind"] == "convert":
        from core import convert
        restored = convert.undo(payload.get("files", []), errors)
    elif row["kind"] == "delete_folders":
        from core import emptydirs
        restored = emptydirs.undo(payload.get("files", []), errors)
    elif row["kind"] == "delete_files":
        restored = _undo_deletes(conn, tracks, errors)
        _undo_file_moves(payload.get("files", []), errors)
    else:
        raise ValueError(f"Cannot undo change of kind {row['kind']!r}")

    from core.covers import recheck_folders
    recheck_folders(conn, touched | _dirs_of(conn, ids))
    if not errors:
        conn.execute("UPDATE change_log SET undone = 1 WHERE id = ?", (change_id,))
    return {"restored": restored, "kind": row["kind"], "errors": errors}


def _dirs_of(conn, ids: list[int]) -> set[str]:
    out: set[str] = set()
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        out.update(r[0] for r in conn.execute(
            f"SELECT DISTINCT directory FROM tracks WHERE id IN ({','.join('?' * len(part))})", part))
    return out


# ─── Undoing one piece of a change ───────────────────────────────────────────

def _undone(payload: dict) -> set[tuple[int, str]]:
    return {(int(t), f) for t, f in payload.get("undone_parts", [])}


def parts(conn, change_id: int) -> dict:
    """
    One line per field (or move) a change set on a track: old, new, undone,
    and, when it can't be undone on its own, why. Changes logged before
    per-field undo have no pieces.
    """
    row = conn.execute("SELECT * FROM change_log WHERE id = ?", (change_id,)).fetchone()
    if not row:
        raise ValueError("Change not found")
    payload = json.loads(row["data"])
    changes = payload.get("changes")
    if row["kind"] != "tag_edit" or not changes:
        return {"id": change_id, "summary": row["summary"], "parts": None}
    snaps = {t["id"]: t for t in payload["tracks"]}
    undone = _undone(payload)
    out = []
    for tid_s, fields in changes.items():
        tid, snap = int(tid_s), snaps.get(int(tid_s), {})
        for f, new in fields.items():
            done = row["undone"] or (tid, f) in undone
            out.append({"track_id": tid, "name": snap.get("title") or snap.get("filename") or str(tid),
                        "field": f, "old": snap.get(f), "new": new, "undone": bool(done),
                        "blocked": None if done else _blocker(conn, change_id, tid, f)})
    return {"id": change_id, "summary": row["summary"], "parts": out}


def _blocker(conn, change_id: int, tid: int, field: str) -> str | None:
    """Why this piece can't be undone now: a later change set the same field, or the track is gone."""
    if not conn.execute("SELECT 1 FROM tracks WHERE id = ?", (tid,)).fetchone():
        return "the track is no longer in the library"
    for c in conn.execute("SELECT id, kind, summary, data FROM change_log WHERE id > ? AND undone = 0 ORDER BY id",
                          (change_id,)).fetchall():
        p = json.loads(c["data"])
        later = p.get("changes")
        if later is None:     # logged before per-field undo: any change to the track counts
            if tid in {t["id"] for t in p.get("tracks", [])}:
                return f"changed again by a later change: {c['summary']}"
        elif field in later.get(str(tid), {}) and (tid, field) not in _undone(p):
            return f"changed again later: {c['summary']}"
    return None


def undo_part(conn, change_id: int, tid: int, field: str) -> dict:
    """Undo one field (or the move, field "path") a change set on one track, in any order."""
    row = conn.execute("SELECT * FROM change_log WHERE id = ?", (change_id,)).fetchone()
    if not row:
        raise ValueError("Change not found")
    payload = json.loads(row["data"])
    changes = payload.get("changes") or {}
    if row["undone"] or (tid, field) in _undone(payload):
        raise ValueError("Already undone")
    if field not in changes.get(str(tid), {}):
        raise ValueError("That change didn't set this")
    why = _blocker(conn, change_id, tid, field)
    if why:
        raise ValueError(why[0].upper() + why[1:])
    snap = next(t for t in payload["tracks"] if t["id"] == tid)
    cur = conn.execute("SELECT * FROM tracks WHERE id = ?", (tid,)).fetchone()
    if field == "path":
        if cur["path"] != changes[str(tid)]["path"]:
            raise ValueError("The file has moved since; undo that first")
        dest = Path(snap["path"])
        if dest.exists():
            raise ValueError(f"Something else is at {dest} now")
        move_file(cur["path"], str(dest))
        conn.execute("UPDATE tracks SET path = ?, filename = ?, directory = ? WHERE id = ?",
                     (str(dest), dest.name, str(dest.parent), tid))
        from api.config import get_library_roots
        prune_empty_dirs(Path(cur["path"]).parent, root_for(Path(cur["path"]).parent, get_library_roots()) or settings.music_dir)
        from core.covers import recheck_folders
        recheck_folders(conn, {str(Path(cur["path"]).parent), str(dest.parent)})
    elif field == COVER:
        if not Path(cur["path"]).exists():
            raise ValueError(f"File missing: {cur['path']}")
        restore_cover(conn, cur, snap.get(COVER))
    else:
        if not Path(cur["path"]).exists():
            raise ValueError(f"File missing: {cur['path']}")
        write_tags(cur["path"], {field: snap.get(field)})
        conn.execute(f"UPDATE tracks SET {field} = ?, tagged_at = ? WHERE id = ?", (snap.get(field), time.time(), tid))
    done = [*payload.get("undone_parts", []), [tid, field]]
    payload["undone_parts"] = done
    whole = (sum(len(v) for v in changes.values()) == len(done) and not payload.get("dirs")
             and not payload.get("folder_covers"))
    conn.execute("UPDATE change_log SET data = ?, undone = ? WHERE id = ?", (json.dumps(payload), int(whole), change_id))
    return {"undone": [tid, field], "change_undone": whole}


def _check_newest(conn, change_id: int, ids: set[int]) -> None:
    later = conn.execute(
        "SELECT id, summary, data FROM change_log WHERE id > ? AND undone = 0 ORDER BY id DESC",
        (change_id,),
    ).fetchall()
    for c in later:
        if ids & {t["id"] for t in json.loads(c["data"]).get("tracks", [])}:
            raise ValueError(f"Undo the later change first: {c['summary']}")


def repoint_tracks(conn, src: str, dst: str) -> None:
    """Rewrite the paths of every track under folder src to sit under dst."""
    n = len(src) + 1
    conn.execute(
        "UPDATE tracks SET path = ? || substr(path, ?), directory = ? || substr(directory, ?) "
        "WHERE directory = ? OR substr(directory, 1, ?) = ?",
        (dst, n, dst, n, src, n, src + "/"),
    )


def _undo_dir_moves(conn, dirs: list[dict], errors: list[dict]) -> None:
    """Move folders back whole (newest first), so cover art etc. comes along."""
    from api.config import get_library_roots
    from core.fileops import move_dir

    roots = None
    for d in reversed(dirs):
        src, dst = d["src"], d["dst"]
        if Path(src).exists() and not Path(dst).exists():
            continue  # already back
        try:
            move_dir(dst, src)
        except (MoveError, OSError) as exc:
            errors.append({"dir": src, "name": Path(src).name, "error": f"move back failed: {exc}"})
            continue
        repoint_tracks(conn, dst, src)
        conn.commit()
        roots = roots or get_library_roots()
        prune_empty_dirs(Path(dst).parent, root_for(dst, roots) or settings.music_dir)


def _undo_file_moves(files: list[dict], errors: list[dict]) -> None:
    from api.config import get_library_roots

    roots = get_library_roots() if files else []
    for f in files:
        src, dst = Path(f["src"]), Path(f["dst"])
        if src.exists():
            continue  # already back
        if not dst.exists():
            errors.append({"name": src.name, "error": f"file missing: {dst}"})
            continue
        try:
            move_file(dst, src)
        except (MoveError, OSError) as exc:
            errors.append({"name": src.name, "error": f"move back failed: {exc}"})
            continue
        from core import trash
        if not trash.is_trash_path(dst):
            prune_empty_dirs(dst.parent, root_for(dst, roots) or settings.music_dir)


def _undo_tag_edits(conn, snapshots: list[dict], errors: list[dict],
                    changes: dict | None = None, undone: set | None = None) -> int:
    """
    Put each track back as its snapshot has it. With `changes` (logged since
    per-field undo), only the fields this change set and that aren't undone
    already: rewriting the rest from an old snapshot would also undo other
    changes' undone pieces.
    """
    from api.config import get_library_roots

    restored = 0
    vacated: set[Path] = set()
    for snap in snapshots:
        cur = conn.execute(
            "SELECT path FROM tracks WHERE id = ?", (snap["id"],)
        ).fetchone()
        if not cur:
            continue  # row gone; nothing to restore onto
        old_path = snap["path"]
        cur_path = cur["path"]

        # Move the file back if it was renamed during the change.
        if cur_path != old_path and Path(cur_path).exists():
            try:
                move_file(cur_path, old_path)
            except (MoveError, OSError) as exc:
                errors.append({"id": snap["id"], "name": snap.get("title") or snap["filename"],
                               "error": f"move back failed: {exc}"})
                continue
            vacated.add(Path(cur_path).parent)

        name = snap.get("title") or snap["filename"]
        if not Path(old_path).exists():
            errors.append({"id": snap["id"], "name": name, "error": f"file missing: {cur_path}"})
            continue
        # ReplayGain / disc tags NULL = never read from the file (rows scanned before it was
        # read): leave the file's values alone. "" = read, and there were none.
        fields = [k for k in _WRITABLE if k not in READ_LATE_FIELDS or snap.get(k) is not None]
        cover_back = False
        if changes is not None:
            mine = changes.get(str(snap["id"]), {})
            fields = [k for k in fields if k in mine and (snap["id"], k) not in (undone or set())]
            cover_back = COVER in mine and (snap["id"], COVER) not in (undone or set()) and COVER in snap
        try:
            if fields or changes is None:
                write_tags(old_path, {k: snap.get(k) for k in fields})
            if cover_back:
                restore_cover(conn, {"id": snap["id"], "path": old_path}, snap[COVER])
        except Exception as exc:
            # The file may have moved back already: record where it is, so a
            # retry starts from there. The tags stay as they were.
            dest = Path(old_path)
            conn.execute("UPDATE tracks SET path = ?, filename = ?, directory = ? WHERE id = ?",
                         (old_path, dest.name, str(dest.parent), snap["id"]))
            conn.commit()
            errors.append({"id": snap["id"], "name": name, "error": f"tag write failed: {exc}"})
            continue

        set_cols = ["path", "filename", "directory", *fields, "tagged_at"]
        conn.execute(
            f"UPDATE tracks SET {', '.join(f'{c} = ?' for c in set_cols)} WHERE id = ?",
            [*(snap.get(c) for c in set_cols), snap["id"]],
        )
        conn.commit()
        restored += 1

    if vacated:
        roots = get_library_roots()
        for d in vacated:
            prune_empty_dirs(d, root_for(d, roots) or settings.music_dir)
    return restored


def restore_cover(conn, row, token: str | None) -> None:
    """Put a track's embedded cover back as a logged token had it ("none": no cover)."""
    from core import coverstore
    from core.covers import note_track
    from core.tagger import remove_cover, write_cover
    if not token or token == coverstore.NONE:
        remove_cover(row["path"])
        note_track(conn, row, None)
    else:
        mime, data = coverstore.get(token)
        write_cover(row["path"], mime, data)
        note_track(conn, row, data)


def _undo_folder_covers(records: list[dict], errors: list[dict]) -> None:
    """Folder images a write put in place: the new one goes to the trash, the old one comes back."""
    from core import trash
    for rec in reversed(records):
        d = rec["dir"]
        try:
            if rec.get("new") and Path(rec["new"]).exists():
                trash.move_in(rec["new"], f"cover_undone_{Path(rec['new']).name}")
            if rec.get("old_trash"):
                if not Path(rec["old_trash"]).exists():
                    errors.append({"dir": d, "name": Path(d).name, "error": "old folder cover is no longer in the trash"})
                    continue
                if Path(rec["old"]).exists():
                    errors.append({"dir": d, "name": Path(d).name, "error": f"something else is at {rec['old']} now"})
                    continue
                shutil.move(rec["old_trash"], rec["old"])
        except OSError as exc:
            errors.append({"dir": d, "name": Path(d).name, "error": f"folder cover: {exc}"})


def _reinsert(conn, snap: dict) -> None:
    cols = ", ".join(_ALL_COLUMNS)
    placeholders = ", ".join("?" * len(_ALL_COLUMNS))
    conn.execute(
        f"INSERT OR REPLACE INTO tracks ({cols}) VALUES ({placeholders})",
        [snap.get(c) for c in _ALL_COLUMNS],
    )


def _undo_removes(conn, snapshots: list[dict]) -> int:
    for snap in snapshots:
        _reinsert(conn, snap)
    return len(snapshots)


def _undo_deletes(conn, snapshots: list[dict], errors: list[dict]) -> int:
    """Restore files moved to trash, then re-insert their rows."""
    restored = 0
    for snap in snapshots:
        trash = snap.get("_trash")
        dest = Path(snap["path"])
        if trash and Path(trash).exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(trash, str(dest))
        elif not dest.exists():   # trash emptied, and nobody put it back
            errors.append({"id": snap["id"], "name": snap.get("title") or snap["filename"],
                           "error": "file missing: no copy left in the trash"})
            continue
        _reinsert(conn, snap)
        conn.commit()
        restored += 1
    return restored
