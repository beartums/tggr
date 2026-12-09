"""
Album cover art in its two places: an image in the album folder (cover.jpg,
which Plex, Jellyfin and Navidrome read) and art embedded in each track.
The `cover_target` setting picks where new art goes; act() moves, copies or
deletes it per album folder. Changes are staged (stage_* below) and written
from Review; a replaced folder image goes to the trash, a replaced embedded
cover is kept by core/coverstore.py for History.
"""
from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path

from core.config import settings
from core.fileops import IMAGE_EXTS
from core.tagger import cover_info, image_size, read_cover

NAMES = ("cover", "folder", "front", "album", "albumart")     # most to least conventional
TARGETS = ("folder", "tracks", "both")
ACTIONS = ("copy_to_folder", "move_to_folder", "copy_to_tracks", "move_to_tracks",
           "delete_folder", "delete_tracks", "shrink")
_EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}
_MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
         ".gif": "image/gif", ".bmp": "image/bmp"}


def fit(mime: str, data: bytes, size: int) -> tuple[str, bytes]:
    """
    Shrink to `size` px on the longest side (0 = as is), saved as JPEG (PNG if
    it has transparency). Already small enough, or not an image Pillow reads: unchanged.
    """
    if not size:
        return mime, data
    from io import BytesIO
    from PIL import Image
    try:
        img = Image.open(BytesIO(data))
        if max(img.size) <= size:
            return mime, data
        img.thumbnail((size, size), Image.Resampling.LANCZOS)
        out = BytesIO()
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            img.save(out, "PNG", optimize=True)
            return "image/png", out.getvalue()
        img.convert("RGB").save(out, "JPEG", quality=90, optimize=True)
        return "image/jpeg", out.getvalue()
    except Exception:  # noqa: BLE001 -- unreadable: keep the original rather than fail the write
        return mime, data


def folder_image(files) -> str | None:
    """The folder's cover among its file names: cover/folder/front/album(art).<image>."""
    imgs = {Path(f).stem.lower(): f for f in sorted(files) if Path(f).suffix.lower() in IMAGE_EXTS}
    return next((imgs[n] for n in NAMES if n in imgs), None)


def record_folder(conn, directory: str, name: str | None, data: bytes | None = None) -> None:
    """Note the folder's cover (or none). Its size is read only when new or changed."""
    if not name:
        conn.execute("DELETE FROM folder_covers WHERE directory = ?", (directory,))
        return
    p = Path(directory) / name
    if data is None:
        try:
            nbytes = p.stat().st_size
        except OSError:
            return
        had = conn.execute("SELECT name, bytes, width FROM folder_covers WHERE directory = ?", (directory,)).fetchone()
        if had and had[0] == name and had[1] == nbytes and had[2]:
            return
        try:
            data = p.read_bytes()
        except OSError:
            return
    w, h = image_size(data)
    conn.execute("INSERT OR REPLACE INTO folder_covers (directory, name, width, height, bytes) VALUES (?, ?, ?, ?, ?)",
                 (directory, name, w, h, len(data)))


def read_folder(directory: str) -> tuple[Path, str, bytes] | None:
    """(path, mime, data) of the folder's cover, read from disk (the DB may be stale)."""
    try:
        name = folder_image(os.listdir(directory))
    except OSError:
        return None
    if not name:
        return None
    p = Path(directory) / name
    return p, _MIME.get(p.suffix.lower(), "image/jpeg"), p.read_bytes()


def _trash(p: Path) -> None:
    from core import integrations, trash
    integrations.changed(p)   # Navidrome/MA rescan, debounced
    trash.move_in(p, f"cover_{uuid.uuid4().hex[:8]}_{p.name}")


def write_folder(conn, directory: str, mime: str, data: bytes, size: int = 0) -> Path:
    """Write the folder's cover.<ext> (shrunk to `size`); one already there goes to the trash."""
    from core import integrations; integrations.changed(directory)   # Navidrome/MA rescan, debounced
    mime, data = fit(mime, data, size)
    old = read_folder(directory)
    dest = Path(directory) / ("cover" + _EXT.get(mime, ".jpg"))
    if old:
        _trash(old[0])
    dest.write_bytes(data)
    record_folder(conn, directory, dest.name, data)
    return dest


def recheck_folders(conn, dirs) -> None:
    """Re-read the folder cover of each folder in `dirs` and every folder under it
    that holds tracks or has a cover noted -- after files or folders moved, since
    the cover (an extra) travels with them but its row does not."""
    todo: set[str] = set()
    for d in {str(x) for x in dirs if x}:
        n = len(d) + 1
        todo.add(d)
        for sql in ("SELECT DISTINCT directory FROM tracks WHERE substr(directory, 1, ?) = ?",
                    "SELECT directory FROM folder_covers WHERE substr(directory, 1, ?) = ?"):
            todo.update(r[0] for r in conn.execute(sql, (n, d + "/")))
    for d in todo:
        try:
            name = folder_image(os.listdir(d))
        except OSError:
            name = None                      # gone (or unreadable): no cover to note
        record_folder(conn, d, name)
    conn.commit()


def reconcile_folders(conn) -> int:
    """Bring folder_covers in line with the disk for every folder with tracks and every
    row noted (once at startup: rows left by moves made before recheck_folders)."""
    dirs = {r[0] for r in conn.execute("SELECT DISTINCT directory FROM tracks")}
    dirs |= {r[0] for r in conn.execute("SELECT directory FROM folder_covers")}
    before = conn.execute("SELECT COUNT(*) FROM folder_covers").fetchone()[0]
    for d in dirs:
        try:
            name = folder_image(os.listdir(d))
        except OSError:
            name = None
        record_folder(conn, d, name)
        conn.commit()                        # per folder: never hold the write lock over a slow share
    return conn.execute("SELECT COUNT(*) FROM folder_covers").fetchone()[0] - before


def note_track(conn, row, data: bytes | None) -> None:
    """Record a track's embedded cover (or none) in the DB after writing it."""
    info = cover_info(data)
    conn.execute("UPDATE tracks SET has_cover = :has_cover, cover_width = :cover_width, cover_height = :cover_height,"
                 " cover_bytes = :cover_bytes WHERE id = :id", {**info, "id": row["id"]})



def ext_for(mime: str) -> str:
    return _EXT.get(mime, ".jpg")


# ── Staging (core/staging.py writes them) ─────────────────────────────────────
# Every cover change goes through these: it is held for Review like a tag edit,
# written by staging.apply, and undoable from History.

def stage_track(conn, row, mime: str, data: bytes, size: int, step) -> None:
    """Stage embedding this image (shrunk to `size`) in the track."""
    from core import coverstore, staging
    staging.stage(conn, row, {"cover": coverstore.put(*fit(mime, data, size))}, step=step)


def stage_clear_track(conn, row, step) -> None:
    from core import coverstore, staging
    staging.stage(conn, row, {"cover": coverstore.NONE}, step=step)


def stage_folder(conn, directory: str, mime: str, data: bytes, size: int, step) -> None:
    """Stage this image (shrunk to `size`) as the folder's cover.<ext>; one there now goes to the trash on write."""
    from core import coverstore, staging
    staging.stage_fcover(conn, directory, coverstore.put(*fit(mime, data, size)), step)


def stage_clear_folder(conn, directory: str, step) -> bool:
    from core import coverstore, staging
    return staging.stage_fcover(conn, directory, coverstore.NONE, step)


def _too_big(data: bytes, size: int) -> bool:
    w, h = image_size(data)
    return bool(size and w and max(w, h or 0) > size)


def act(conn, directory: str, rows: list, action: str, folder_size: int = 0, embed_size: int = 0,
        step=None) -> dict:
    """
    One album folder; `rows` are its selected tracks. Stages the action's
    cover changes into `step` (written on Review, undoable); returns what was
    staged. Art is shrunk to folder_size / embed_size (0 = as is).
    """
    out = {"directory": directory, "folder": 0, "tracks": 0, "errors": [], "note": None}

    def each(fn, *args):
        for r in rows:
            try:
                fn(conn, r, *args, step)
                out["tracks"] += 1
            except Exception as e:  # noqa: BLE001 -- report per file
                out["errors"].append({"id": r["id"], "error": str(e)})

    embedded = [(r, a) for r in rows if (a := read_cover(r["path"]))]
    if action in ("copy_to_folder", "move_to_folder"):
        if not embedded:
            out["note"] = "no track has cover art"
            return out
        stage_folder(conn, directory, *embedded[0][1], folder_size, step)
        out["folder"] = 1
        if action == "move_to_folder":
            rows = [r for r, _ in embedded]
            each(stage_clear_track)
    elif action in ("copy_to_tracks", "move_to_tracks"):
        f = read_folder(directory)
        if not f:
            out["note"] = "no folder cover"
            return out
        each(stage_track, f[1], f[2], embed_size)
        if action == "move_to_tracks" and not out["errors"]:
            stage_clear_folder(conn, directory, step)
            out["folder"] = 1
    elif action == "delete_folder":
        if not stage_clear_folder(conn, directory, step):
            out["note"] = "no folder cover"
            return out
        out["folder"] = 1
    elif action == "delete_tracks":
        if not embedded:
            out["note"] = "no track has cover art"
            return out
        rows = [r for r, _ in embedded]      # History keeps what they had
        each(stage_clear_track)
    elif action == "shrink":
        f = read_folder(directory)
        if f and _too_big(f[2], folder_size):
            stage_folder(conn, directory, f[1], f[2], folder_size, step)
            out["folder"] = 1
        rows = [r for r, (_, data) in embedded if _too_big(data, embed_size)]
        art = {r["id"]: a for r, a in embedded}
        for r in rows:
            try:
                stage_track(conn, r, *art[r["id"]], embed_size, step)
                out["tracks"] += 1
            except Exception as e:  # noqa: BLE001
                out["errors"].append({"id": r["id"], "error": str(e)})
        if not out["folder"] and not rows:
            out["note"] = "nothing larger than the size settings"
    else:
        raise ValueError(f"unknown action {action}")
    return out
