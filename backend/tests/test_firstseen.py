"""tracks.first_scanned_at (core/firstseen.py, core/scanner.py)."""
import os
import subprocess

import pytest

from core import firstseen
from core.config import settings
from core.database import db
from tests.conftest import FFMPEG

needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="ffmpeg not available")


def _mp3(path, **tags):
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = [a for k, v in tags.items() for a in ("-metadata", f"{k}={v}")]
    subprocess.run([FFMPEG, "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "0.3",
                    "-c:a", "libmp3lame", *meta, "-y", str(path)], check=True, capture_output=True)
    return path


def _first(path):
    with db() as conn:
        return conn.execute("SELECT first_scanned_at, scanned_at FROM tracks WHERE path = ?", (str(path),)).fetchone()


@needs_ffmpeg
def test_set_on_first_scan_and_kept(client, tmp_path, monkeypatch):
    music = tmp_path / "music"
    f = _mp3(music / "a" / "01 x.mp3", title="x")
    monkeypatch.setattr(settings, "music_dir", music)
    from core.scanner import scan_library
    scan_library(None, None, [str(music)])
    first, scanned = _first(f)
    assert first == scanned
    _mp3(f, title="changed")                 # a changed file is re-read...
    os.utime(f, (first + 100, first + 100))
    scan_library(None, None, [str(music)])
    again, scanned2 = _first(f)
    assert scanned2 >= scanned and again == first       # ...but keeps when it was first seen


def test_backfill_uses_creation_time_else_mtime(temp_db, tmp_path, monkeypatch):
    real = tmp_path / "real.mp3"
    real.write_bytes(b"x")
    with db() as conn:
        for path, mtime in ((str(real), 2000.0), ("/gone/x.mp3", 1500.0)):
            conn.execute("INSERT INTO tracks (path, filename, directory, format, mtime, scanned_at)"
                         " VALUES (?, 'x', '/d', 'mp3', ?, 3000)", (path, mtime))
    monkeypatch.setattr(firstseen, "birth_times", lambda paths: {str(real): 1234.0})
    with db() as conn:
        assert firstseen.backfill(conn) == 2
        got = dict(conn.execute("SELECT path, first_scanned_at FROM tracks").fetchall())
    assert got == {str(real): 1234.0, "/gone/x.mp3": 1500.0}


def test_birth_times_reads_real_files(tmp_path):
    f = tmp_path / "a b.mp3"
    f.write_bytes(b"x")
    got = firstseen.birth_times([str(f), str(tmp_path / "missing")])
    assert list(got) in ([str(f)], [])       # [] where the filesystem keeps no creation time
    if got:
        assert abs(got[str(f)] - f.stat().st_mtime) < 60


def test_parse_gnu_stat():
    out = b"1764500000\t/music/a b/01 x.flac\0" b"0\t/music/old.mp3\0" b"-\t/music/odd.mp3\0"
    assert firstseen.parse(out) == {"/music/a b/01 x.flac": 1764500000.0}
