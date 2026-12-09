"""Staged cover art: Review lines, discard, staging undo, History undo of written covers."""
import pytest

from core.scanner import scan_library
from core.tagger import read_cover
from tests.conftest import FFMPEG
from tests.test_covers import JPG, _album, _ids, _write
from tests.test_staging import lib  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not FFMPEG, reason="ffmpeg not available")


def _png(color):
    from io import BytesIO
    from PIL import Image
    b = BytesIO(); Image.new("RGB", (40, 40), color).save(b, "PNG"); return b.getvalue()


def test_review_line_discard_and_undo_step(client, lib):
    d = _album(lib, "Rev", embedded=True)
    scan_library(music_dirs=[str(lib / "Shared")])
    a, _b = _ids(d)
    client.post(f"/api/covers/{a}", files={"file": ("n.png", _png("red"), "image/png")})
    line = client.get("/api/staged/actions").json()["steps"][0]["lines"][0]
    assert (line["field"], line["old"], line["new"][:4]) == ("cover", "current", "set:")
    assert client.get(f"/api/covers/stored/{line['new'][4:]}").status_code == 200     # Review shows it
    assert client.get("/api/covers/stored/..%2Fx.png").status_code == 404
    assert client.get(f"/api/covers/{a}", params={"embedded": True}).status_code == 200
    assert client.get(f"/api/library/track/{a}").json()["staged"]["tags"]["cover"] == line["new"]
    client.post("/api/staged/undo")                                                   # undo the staging action
    assert client.get("/api/staged/count").json()["count"] == 0
    client.post(f"/api/covers/{a}", files={"file": ("n.png", _png("red"), "image/png")})
    client.post("/api/staged/discard-part", json={"track_id": a, "field": "cover"})
    assert client.get("/api/staged/count").json()["count"] == 0
    assert read_cover(sorted(d.glob("*.mp3"))[0]) == ("image/jpeg", JPG)              # file never touched


def test_written_cover_undo_restores_the_old_one(client, lib):
    d = _album(lib, "Undo", embedded=True)
    (d / "cover.jpg").write_bytes(JPG)
    scan_library(music_dirs=[str(lib / "Shared")])
    a, _b = _ids(d)
    client.patch("/api/config", json={"cover_target": "both", "cover_embed_size": 0, "cover_folder_size": 0})
    new = _png("blue")
    client.post("/api/covers/set", data={"track_ids": str(_ids(d))}, files={"file": ("x.png", new, "image/png")})
    _write(client)
    f1 = sorted(d.glob("*.mp3"))[0]
    assert read_cover(f1) == ("image/png", new) and (d / "cover.png").read_bytes() == new
    assert not (d / "cover.jpg").exists()                                              # old folder image: trash
    change = client.get("/api/library/history").json()[0]
    parts = client.get(f"/api/library/history/{change['id']}").json()["parts"]
    assert {(p["field"], p["old"][:4], p["new"][:4]) for p in parts} == {("cover", "set:", "set:")}
    r = client.post(f"/api/library/history/{change['id']}/undo-part", json={"track_id": a, "field": "cover"})
    assert r.status_code == 200, r.text
    assert read_cover(f1) == ("image/jpeg", JPG)                                       # one track on its own
    r = client.post(f"/api/library/history/{change['id']}/undo").json()
    assert not r["errors"], r
    assert all(read_cover(p) == ("image/jpeg", JPG) for p in d.glob("*.mp3"))
    assert (d / "cover.jpg").read_bytes() == JPG and not (d / "cover.png").exists()


def test_removing_a_cover_that_isnt_there_is_not_a_change(client, lib):
    d = _album(lib, "Bare")
    scan_library(music_dirs=[str(lib / "Shared")])
    r = client.post("/api/covers/albums", json={"track_ids": _ids(d), "action": "delete_folder"}).json()
    assert r["albums"][0]["note"] == "no folder cover" and client.get("/api/staged/count").json()["count"] == 0


def test_folder_cover_review_line_and_discard(client, lib):
    d = _album(lib, "FC", embedded=True)
    scan_library(music_dirs=[str(lib / "Shared")])
    client.post("/api/covers/albums", json={"track_ids": _ids(d), "action": "copy_to_folder"})
    line = client.get("/api/staged/actions").json()["steps"][0]["lines"][0]
    assert (line["kind"], line["dir"], line["old"], line["new"][:4]) == ("folder_cover", str(d), "current", "set:")
    assert client.get("/api/covers/folder", params={"directory": str(d)}).status_code == 404   # none yet
    client.post("/api/staged/discard-folder-cover", json={"directory": str(d)})
    assert client.get("/api/staged/count").json()["count"] == 0 and not (d / "cover.jpg").exists()


def test_failed_cover_stays_staged(client, lib, monkeypatch):
    d = _album(lib, "Fail", embedded=True)
    scan_library(music_dirs=[str(lib / "Shared")])
    a, _b = _ids(d)
    client.patch("/api/config", json={"cover_embed_size": 0})
    client.post(f"/api/covers/{a}", files={"file": ("n.png", _png("red"), "image/png")})
    import core.tagger
    def boom(*_a, **_k):
        raise OSError("disk says no")
    monkeypatch.setattr(core.tagger, "write_cover", boom)
    r = client.post("/api/staged/apply", json={}).json()
    assert "cover write failed" in r["errors"][0]["error"]
    assert client.get(f"/api/library/track/{a}").json()["staged"]["tags"]["cover"].startswith("set:")
