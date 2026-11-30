"""The trash on the music share (core/trash.py): stamped names, age from the
stamp, the old <config>/trash listed alongside until it's gone."""
import os
import time

import pytest

from core import retention, trash
from core.config import settings


@pytest.fixture()
def share(tmp_path, monkeypatch):
    music = tmp_path / "music"
    music.mkdir()
    monkeypatch.setattr(settings, "music_dir", music)
    monkeypatch.delenv("TGGR_TRASH_DIR", raising=False)
    return music


def test_new_trash_goes_to_the_share_with_a_stamp(client, share):
    f = share / "A" / "1.flac"
    f.parent.mkdir()
    f.write_bytes(b"x" * 7)
    dest = trash.move_in(f, "convert_ab_1.flac")
    assert dest.parent == share / ".tggr-trash" and not f.exists() and dest.exists()
    assert trash.display_name(dest.name) == "convert_ab_1.flac"
    assert abs(trash.trashed_at(dest) - time.time()) < 5
    assert trash.is_trash_path(dest)


def test_age_comes_from_the_stamp_not_ctime(client, share):
    d = trash.trash_dir()
    old = d / "20260101-120000_old.flac"
    old.write_bytes(b"o")
    assert trash.trashed_at(old) == time.mktime((2026, 1, 1, 12, 0, 0, 0, 0, -1))
    assert retention.purge_trash(30) == {"removed": 1, "bytes": 1}   # long past 30 days, though just written


def test_old_trash_is_listed_aged_and_discarded_with_the_new(client, share):
    legacy = settings.config_dir / "trash"
    legacy.mkdir()
    (legacy / "7_song.mp3").write_bytes(b"l" * 3)
    trash.path_for("leftover_x_cover.jpg").write_bytes(b"n" * 2)

    items = client.get("/api/library/trash/items").json()["items"]
    assert {i["label"] for i in items} == {"7_song.mp3", "leftover_x_cover.jpg"}
    assert client.get("/api/library/trash").json() == {"count": 2, "bytes": 5}
    assert client.get("/api/library/disk").json()["old_trash_bytes"] == 3

    old_name = next(i["name"] for i in items if i["label"] == "7_song.mp3")
    assert client.post("/api/library/trash/discard", json={"names": [old_name]}).json()["removed"] == 1
    assert not (legacy / "7_song.mp3").exists()
    assert client.post("/api/library/trash/empty").json()["removed"] == 1
    assert client.get("/api/library/trash").json()["count"] == 0


def test_falls_back_to_config_when_the_music_folder_is_missing(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "music_dir", tmp_path / "nope" / "music")
    monkeypatch.setattr(os, "access", lambda *a, **k: False)   # and can't be written
    assert trash.trash_dir() == settings.config_dir / "trash"


def test_trash_dir_env_override(client, tmp_path, monkeypatch):
    monkeypatch.setenv("TGGR_TRASH_DIR", str(tmp_path / "elsewhere"))
    assert trash.trash_dir() == tmp_path / "elsewhere"


from tests.conftest import FFMPEG  # noqa: E402


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg not available")
def test_delete_to_the_share_and_undo(client, share):
    from tests.test_fileops import _insert, _make_mp3
    f = share / "Lib" / "song.mp3"
    f.parent.mkdir()
    _make_mp3(f)
    tid = _insert(f)
    assert client.post("/api/library/delete-files", json=[tid]).json()["deleted"] == 1
    got = list((share / ".tggr-trash").iterdir())
    assert len(got) == 1 and got[0].name.endswith(f"_{tid}_song.mp3") and not f.exists()
    cid = client.get("/api/library/history").json()[0]["id"]
    client.post(f"/api/library/history/{cid}/undo")
    assert f.exists() and not any((share / ".tggr-trash").iterdir())
