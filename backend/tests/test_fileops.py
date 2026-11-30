import subprocess

import pytest

from core.config import settings
from core.database import db
from tests.conftest import FFMPEG


def _make_mp3(path):
    subprocess.run(
        [FFMPEG, "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "0.3",
         "-c:a", "libmp3lame", "-y", str(path)],
        check=True, capture_output=True,
    )


def _insert(path, **extra):
    cols = {"path": str(path), "filename": path.name, "directory": str(path.parent),
            "format": "mp3", "scanned_at": 1.0, **extra}
    with db() as conn:
        names = ", ".join(cols)
        ph = ", ".join("?" * len(cols))
        cur = conn.execute(f"INSERT INTO tracks ({names}) VALUES ({ph})", list(cols.values()))
        return cur.lastrowid


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg not available")
def test_delete_to_trash_and_undo(client, tmp_path):
    music = tmp_path / "music"
    music.mkdir()
    f = music / "song.mp3"
    _make_mp3(f)
    tid = _insert(f)

    assert client.post("/api/library/delete-files", json=[tid]).json()["deleted"] == 1
    assert not f.exists()
    trash = settings.config_dir / "trash"
    assert list(trash.iterdir())  # file preserved in trash
    assert client.get("/api/library/tracks").json()["total"] == 0

    cid = client.get("/api/library/history").json()[0]["id"]
    client.post(f"/api/library/history/{cid}/undo")
    assert f.exists()  # restored to original path
    assert client.get("/api/library/tracks").json()["total"] == 1


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg not available")
def test_reorganize_and_undo(client, tmp_path, monkeypatch):
    music = tmp_path / "music"
    music.mkdir()
    monkeypatch.setattr(settings, "music_dir", music)
    f = music / "raw.mp3"
    _make_mp3(f)
    tid = _insert(f, title="Song", artist="Artist", album="Album", track_number="1")

    client.patch("/api/config", json={"rename_template": "{artist}/{album}/{track_number:02d} {title}"})
    assert client.post("/api/tags/reorganize", json={"track_ids": [tid]}).json()["planned"] == 1
    assert f.exists()  # staged only
    assert client.post("/api/staged/apply", json={}).json()["applied"] == 1

    new = music / "Artist" / "Album" / "01 Song.mp3"
    assert new.exists() and not f.exists()
    assert client.get(f"/api/library/track/{tid}").json()["path"] == str(new)

    cid = client.get("/api/library/history").json()[0]["id"]
    client.post(f"/api/library/history/{cid}/undo")
    assert f.exists()  # moved back
    assert not (music / "Artist").exists()  # emptied folders pruned


def test_delete_files_requires_ids(client):
    assert client.post("/api/library/delete-files", json=[]).status_code == 400


def test_trash_info_and_empty(client):
    trash = settings.config_dir / "trash"
    trash.mkdir(parents=True, exist_ok=True)
    (trash / "old.mp3").write_bytes(b"x" * 10)

    info = client.get("/api/library/trash").json()
    assert info["count"] == 1 and info["bytes"] == 10

    assert client.post("/api/library/trash/empty").json()["removed"] == 1
    assert client.get("/api/library/trash").json()["count"] == 0


def test_trash_items_and_discard(client):
    import os, time
    trash = settings.config_dir / "trash"
    trash.mkdir(parents=True, exist_ok=True)
    (trash / "old.flac").write_bytes(b"x" * 100)
    time.sleep(0.05)
    folder = trash / "folder_ab_Album"
    (folder / "Scans").mkdir(parents=True)
    (folder / "a.jpg").write_bytes(b"y" * 20)
    (folder / "Scans" / "b.jpg").write_bytes(b"z" * 30)

    items = client.get("/api/library/trash/items").json()["items"]
    assert [i["name"] for i in items] == ["folder_ab_Album", "old.flac"]   # newest first
    assert items[0] == {**items[0], "kind": "folder", "files": 2, "bytes": 50}
    assert items[1]["bytes"] == 100 and items[1]["trashed_at"] <= items[0]["trashed_at"]

    r = client.post("/api/library/trash/discard", json={"names": ["old.flac", "gone.mp3"]}).json()
    assert r == {"removed": 1, "bytes": 100, "missing": ["gone.mp3"]}
    assert not (trash / "old.flac").exists() and folder.exists()

    for bad in ["../library.db", "folder_ab_Album/a.jpg", "..", ""]:
        assert client.post("/api/library/trash/discard", json={"names": [bad]}).status_code == 400
    assert (settings.config_dir / "trash" / "folder_ab_Album" / "a.jpg").exists()

    r = client.post("/api/library/trash/discard", json={"names": ["folder_ab_Album"]}).json()
    assert r["removed"] == 2 and r["bytes"] == 50 and not folder.exists()


def test_retention_trash_and_history(client):
    import time
    from core import retention
    trash = settings.config_dir / "trash"
    trash.mkdir(parents=True, exist_ok=True)
    (trash / "a.flac").write_bytes(b"x" * 10)
    (trash / "folder_x").mkdir()
    (trash / "folder_x" / "b.jpg").write_bytes(b"y" * 5)
    now = time.time()
    assert retention.purge_trash(30, now=now) == {"removed": 0, "bytes": 0}       # all fresh
    assert retention.purge_trash(0, now=now + 999 * 86400)["removed"] == 0         # 0 = keep forever
    assert retention.purge_trash(30, now=now + 31 * 86400) == {"removed": 2, "bytes": 15}
    assert not any(trash.iterdir())

    with db() as conn:
        conn.execute("INSERT INTO change_log (ts, kind, summary, data) VALUES (?, 'tag_edit', 'old', '{}')", (now - 100 * 86400,))
        conn.execute("INSERT INTO change_log (ts, kind, summary, data) VALUES (?, 'tag_edit', 'new', '{}')", (now,))
        assert retention.purge_history(conn, 0) == 0
        assert retention.purge_history(conn, 90, now=now) == 1
        assert [r[0] for r in conn.execute("SELECT summary FROM change_log")] == ["new"]


def test_retention_settings(client):
    s = client.get("/api/config").json()
    assert s["trash_max_days"] == 30 and s["history_max_days"] == 90
    assert client.patch("/api/config", json={"trash_max_days": 7, "history_max_days": 0}).status_code == 200
    s = client.get("/api/config").json()
    assert s["trash_max_days"] == 7 and s["history_max_days"] == 0 and s["retention_last"]["at"]
    assert client.patch("/api/config", json={"trash_max_days": -1}).status_code == 400
    assert client.patch("/api/config", json={"history_max_days": 4000}).status_code == 400


def test_disk_full_says_check_the_trash():
    import errno
    import sqlite3
    from main import _disk_full, DISK_FULL
    assert _disk_full(sqlite3.OperationalError("database or disk is full"))
    assert _disk_full(OSError(errno.ENOSPC, "No space left on device"))
    assert not _disk_full(sqlite3.OperationalError("no such table: x"))
    assert "Check the trash" in DISK_FULL


def test_disk_full_is_a_507():
    import sqlite3
    from fastapi.testclient import TestClient
    from main import app

    def full():
        raise sqlite3.OperationalError("database or disk is full")
    app.add_api_route("/api/test-disk-full", full)
    app.router.routes.insert(0, app.router.routes.pop())   # ahead of the SPA catch-all
    try:
        r = TestClient(app, raise_server_exceptions=False).get("/api/test-disk-full")
        assert r.status_code == 507 and "Check the trash" in r.json()["detail"]
    finally:
        app.router.routes = [x for x in app.router.routes if getattr(x, "path", "") != "/api/test-disk-full"]


def test_config_disk(client):
    trash = settings.config_dir / "trash"
    trash.mkdir(parents=True, exist_ok=True)
    (trash / "t.flac").write_bytes(b"x" * 1234)
    d = client.get("/api/library/disk").json()
    assert d["total"] > 0 and 0 < d["used"] <= d["total"] and d["free"] >= 0
    assert d["trash_bytes"] == 1234 and d["db_bytes"] > 0


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg not available")
def test_move_to_another_library(client, tmp_path, monkeypatch):
    music = tmp_path / "music"
    (music / "Downloaded" / "Artist" / "Album").mkdir(parents=True)
    (music / "Shared").mkdir()
    monkeypatch.setattr(settings, "music_dir", music)
    client.patch("/api/config", json={"library_roots": [str(music / "Downloaded"), str(music / "Shared")],
                                      "rename_template": "{album_artist}/{album}/{track_number:02d} {title}"})
    src = music / "Downloaded" / "Artist" / "Album"
    f1, f2 = src / "a.mp3", src / "b.mp3"
    _make_mp3(f1); _make_mp3(f2)
    (src / "cover.jpg").write_bytes(b"c")
    t1 = _insert(f1, title="One", album_artist="Artist", album="Album", track_number="1")
    t2 = _insert(f2, title="Two", album_artist="Artist", album="Album", track_number="2")

    keep = client.post("/api/tags/reorganize", json={"track_ids": [t1, t2], "library": str(music / "Shared"),
                                                      "preview": True}).json()
    assert sorted(m["to"] for m in keep["moves"]) == [str(music / "Shared/Artist/Album/a.mp3"), str(music / "Shared/Artist/Album/b.mp3")]
    assert keep["folders"] and keep["folders"][0]["whole"]          # the album's cover can follow

    lay = client.post("/api/tags/reorganize", json={"track_ids": [t1], "library": str(music / "Shared"),
                                                     "arrange": "layout", "preview": True}).json()
    assert [m["to"] for m in lay["moves"]] == [str(music / "Shared/Artist/Album/01 One.mp3")]

    assert client.post("/api/tags/reorganize", json={"track_ids": [t1], "library": "/nope"}).status_code == 400
    assert client.post("/api/tags/reorganize", json={"track_ids": [t1], "library": str(music / "Shared"),
                                                      "arrange": "x"}).status_code == 400

    r = client.post("/api/tags/reorganize", json={"track_ids": [t1, t2], "library": str(music / "Shared")}).json()
    assert r["planned"] == 2 and r["staged"] is True
    assert client.get("/api/staged/count").json()["last_step"]["summary"] == "Move 2 files to Shared"
    assert client.post("/api/staged/apply", json={}).json()["applied"] == 2
    assert (music / "Shared/Artist/Album/a.mp3").exists() and (music / "Shared/Artist/Album/cover.jpg").exists()
    assert not src.exists()
