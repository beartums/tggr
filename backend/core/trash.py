"""Where deleted files go, and how old each trash item is.

The trash lives on the music share, at <music dir>/.tggr-trash (TGGR_TRASH_DIR
overrides): every library is in that one mount, so trashing a file -- or
undoing it -- is a rename, not a copy, and the share has room. No player scans
it: each library is its own folder beside it, and tggr scans only those. It
used to be <config>/trash on the 5 GB config volume, which filled up
(2026-11-30); anything still there is listed, aged and discarded with the rest
until it is gone.

Each item's name starts with the time it was trashed (YYYYmmdd-HHMMSS_):
st_ctime can't be trusted on the SMB share (a moved file reports its old
mtime). Items without the stamp (the old trash) fall back to st_ctime, which
ext4 keeps correctly.
"""
from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path

from core.config import settings
from core.env import env

_STAMP = re.compile(r"^(\d{8}-\d{6})_")


def _preferred() -> Path:
    return Path(env("TRASH_DIR", "") or settings.music_dir / ".tggr-trash")


def trash_dir() -> Path:
    """Where new trash goes (created on demand): the share, or -- when the music
    folder isn't there or can't be written -- the old <config>/trash."""
    d = _preferred()
    try:
        d.mkdir(parents=True, exist_ok=True)
        if os.access(d, os.W_OK):
            return d
    except OSError:
        pass
    d = legacy_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def legacy_dir() -> Path:
    return settings.config_dir / "trash"


def dirs() -> list[Path]:
    """Every trash folder that exists: the current one first."""
    out = []
    for d in (_preferred(), legacy_dir()):
        if d.is_dir() and d not in out:
            out.append(d)
    return out


def is_trash_path(p) -> bool:
    parent = Path(p).parent
    return any(parent == d for d in dirs()) or parent == legacy_dir()


def path_for(name: str) -> Path:
    """A new, stamped path in the trash for something called `name`."""
    return trash_dir() / f"{time.strftime('%Y%m%d-%H%M%S')}_{name}"


def move_in(src, name: str) -> Path:
    """Move src into the trash as `name` (stamped). Returns where it went."""
    dest = path_for(name)
    shutil.move(str(src), str(dest))
    return dest


def trashed_at(f: Path) -> float:
    m = _STAMP.match(f.name)
    if m:
        try:
            return time.mktime(time.strptime(m.group(1), "%Y%m%d-%H%M%S"))
        except ValueError:
            pass
    return f.stat().st_ctime


def display_name(name: str) -> str:
    return _STAMP.sub("", name, count=1)


def items() -> list[Path]:
    return [f for d in dirs() for f in d.iterdir() if f.is_file() or f.is_dir()]


def find(name: str) -> Path | None:
    """A top-level trash item by its exact name, in any trash folder."""
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        return None
    for d in dirs():
        f = d / name
        if f.parent == d and (f.is_file() or f.is_dir()):
            return f
    return None


def total_bytes() -> int:
    return sum(q.stat().st_size for d in dirs() for q in d.rglob("*") if q.is_file())
