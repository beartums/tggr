"""
Images for staged cover art, and the covers a write replaced (so History can
put them back). Each image is stored once, named by its content hash, on the
music share next to the trash (<music dir>/.tggr-covers), not on the config
volume: 300 KB per album adds up, and the config volume filling up stopped
every write on 2026-11-30.

A staged cover is a token in a track's staged tags under "cover":
  "set:<sha1>.<ext>"  embed this stored image
  "none"              remove the embedded cover
History records the token that was there before ("none" if there was no art).

Images nothing refers to (not staged, and older than History keeps) are
removed by core/retention.py.
"""
from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

from core.config import settings
from core.env import env

NONE = "none"
_EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif", "image/bmp": ".bmp"}
_MIME = {v: k for k, v in _EXT.items()}


def store_dir() -> Path:
    """Created on demand: the share, or <config>/covers when the share can't be written."""
    d = Path(env("COVER_STORE_DIR", "") or settings.music_dir / ".tggr-covers")
    try:
        d.mkdir(parents=True, exist_ok=True)
        if os.access(d, os.W_OK):
            return d
    except OSError:
        pass
    d = settings.config_dir / "covers"
    d.mkdir(parents=True, exist_ok=True)
    return d


def put(mime: str, data: bytes) -> str:
    """Store an image (once per content) and return its token."""
    name = hashlib.sha1(data).hexdigest() + _EXT.get(mime, ".jpg")
    p = store_dir() / name
    if p.exists():
        os.utime(p)                       # still in use: keep it from being aged out
    else:
        tmp = p.with_suffix(p.suffix + ".part")
        tmp.write_bytes(data)
        tmp.replace(p)
    return "set:" + name


def name_of(token: str | None) -> str | None:
    """The stored file's name in a "set:" token, checked to be just a name."""
    if not token or not token.startswith("set:"):
        return None
    name = token[4:]
    if "/" in name or "\\" in name or name.startswith(".") or Path(name).suffix not in _MIME:
        return None
    return name


def get(token: str) -> tuple[str, bytes]:
    """(mime, data) of a "set:" token. Raises FileNotFoundError when it is gone."""
    name = name_of(token)
    if not name:
        raise FileNotFoundError(f"not a stored cover: {token}")
    for d in (store_dir(), settings.config_dir / "covers"):
        p = d / name
        if p.exists():
            return _MIME[p.suffix], p.read_bytes()
    raise FileNotFoundError(f"stored cover {name} is gone (aged out?)")


def referenced(conn) -> set[str]:
    """Stored images still staged somewhere (never aged out)."""
    import json
    names: set[str] = set()
    for (tags,) in conn.execute("SELECT tags FROM staged WHERE tags LIKE '%\"cover\"%'"):
        n = name_of(json.loads(tags).get("cover"))
        if n:
            names.add(n)
    for (tok,) in conn.execute("SELECT token FROM staged_folder_covers"):
        n = name_of(tok)
        if n:
            names.add(n)
    return names


def purge(conn, max_days: int) -> int:
    """Remove stored images older than max_days (0 = keep) that nothing staged uses."""
    if not max_days:
        return 0
    keep, cutoff, n = referenced(conn), time.time() - max_days * 86400, 0
    for d in {store_dir(), settings.config_dir / "covers"}:
        if not d.is_dir():
            continue
        for p in d.iterdir():
            try:
                if p.name not in keep and p.stat().st_mtime < cutoff:
                    p.unlink()
                    n += 1
            except OSError:
                pass
    return n
