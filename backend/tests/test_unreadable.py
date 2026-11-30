"""Audio tggr can't read: listed by the scanner, explained, greyed in the tree."""
import subprocess

import pytest

from core.config import settings
from core.database import db
from core.scanner import scan_library
from tests.conftest import FFMPEG


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg not available")
def test_scanner_lists_unreadable_audio_and_the_tree_counts_it(client, tmp_path, monkeypatch):
    music = tmp_path / "music"
    (music / "WavOnly" / "Disc").mkdir(parents=True)
    (music / "Mixed").mkdir()
    subprocess.run([FFMPEG, "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "0.2", "-y",
                    str(music / "WavOnly" / "Disc" / "01 a.wav")], check=True, capture_output=True)
    subprocess.run([FFMPEG, "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "0.2", "-c:a", "libmp3lame",
                    "-y", str(music / "Mixed" / "01 b.mp3")], check=True, capture_output=True)
    (music / "Mixed" / "02 c.m4p").write_bytes(b"drm")
    (music / "Mixed" / "03 d.ape").write_bytes(b"ape")
    (music / "Mixed" / "cover.jpg").write_bytes(b"jpg")          # not audio: not listed
    monkeypatch.setattr(settings, "music_dir", music)

    scan_library(music_dirs=[str(music)])

    r = client.get("/api/library/unreadable", params={"directory": str(music / "WavOnly")}).json()
    assert r["total"] == 1 and r["files"][0]["name"] == "01 a.wav"
    assert "Convert audio" in r["files"][0]["fix"] and "FLAC" in r["files"][0]["fix"]

    mixed = {f["name"]: f for f in client.get("/api/library/unreadable", params={"directory": str(music / "Mixed")}).json()["files"]}
    assert set(mixed) == {"02 c.m4p", "03 d.ape"}
    assert "DRM" in mixed["02 c.m4p"]["why"] and "doesn't handle" in mixed["03 d.ape"]["why"]

    tree = {d["name"]: d for d in client.get("/api/fs/tree", params={"path": str(music)}).json()["dirs"]}
    assert (tree["WavOnly"]["tracks"], tree["WavOnly"]["unreadable"]) == (0, 1)
    assert (tree["Mixed"]["tracks"], tree["Mixed"]["unreadable"]) == (1, 2)

    # Converted / moved away since the scan: no longer listed.
    (music / "WavOnly" / "Disc" / "01 a.wav").unlink()
    assert client.get("/api/library/unreadable", params={"directory": str(music)}).json()["total"] == 2

    # A rescan of one folder replaces only that folder's list.
    scan_library(music_dirs=[str(music / "WavOnly")], prune_under=[str(music / "WavOnly")])
    with db() as conn:
        left = sorted(r[0] for r in conn.execute("SELECT filename FROM unreadable"))
    assert left == ["02 c.m4p", "03 d.ape"]


def test_trash_folder_is_not_in_the_tree(client, tmp_path, monkeypatch):
    music = tmp_path / "music"
    (music / ".tggr-trash").mkdir(parents=True)
    (music / "Lib").mkdir()
    monkeypatch.setattr(settings, "music_dir", music)
    names = [d["name"] for d in client.get("/api/fs/tree", params={"path": str(music)}).json()["dirs"]]
    assert names == ["Lib"]
