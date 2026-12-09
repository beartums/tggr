"""Fill album tags: copy album-level tags within a folder into empty fields only."""
from tests.test_staging import _insert, lib  # noqa: F401  (fixture)


def _album(lib):
    d = lib / "Shared" / "Band" / "Record"
    full = _insert(d / "01 a.mp3", album="Record", album_artist="Band", year="1999", genre="Rock", track_number="1")
    part = _insert(d / "02 b.mp3", album="", album_artist="", year="1999", genre="Pop", track_number="2")
    bare = _insert(d / "03 c.mp3", album="", album_artist="", year="", genre="", track_number="3")
    other = _insert(d / "04 d.mp3", album="Record", album_artist="Band", year="2001", genre="Rock", track_number="4")
    return d, full, part, bare, other


def _row(r, field):
    return next(x for x in r["rows"] if x["field"] == field)


def test_preview_fills_only_empty_and_ranks_conflicts(client, lib):
    d, full, part, bare, other = _album(lib)
    r = client.post("/api/tags/fill-album", json={"track_ids": [full, part, bare, other]}).json()
    assert {x["field"] for x in r["rows"]} == {"album", "album_artist", "year", "genre"}
    assert _row(r, "album")["value"] == "Record" and _row(r, "album")["fill"] == 2
    assert _row(r, "year")["fill"] == 1 and [v["value"] for v in _row(r, "year")["values"]] == ["1999", "2001"]
    assert _row(r, "genre")["value"] == "Rock" and _row(r, "genre")["fill"] == 1   # Pop stays on its track
    assert r["tracks"] == 2
    assert client.get(f"/api/library/track/{bare}").json()["staged"] is None        # preview only


def test_apply_with_choice_and_skip(client, lib):
    d, full, part, bare, other = _album(lib)
    ids = [full, part, bare, other]
    key = lambda f: f"{d}\n{f}"
    res = client.post("/api/tags/fill-album", json={"track_ids": ids, "preview": False,
                                                    "choices": {key("year"): "2001"}, "skip": [key("genre")]}).json()
    assert res["staged"] is True and res["tracks"] == 2
    assert client.get(f"/api/library/track/{bare}").json()["staged"]["tags"] == {
        "album": "Record", "album_artist": "Band", "year": "2001"}
    assert client.get(f"/api/library/track/{part}").json()["staged"]["tags"] == {"album": "Record", "album_artist": "Band"}
    assert client.get(f"/api/library/track/{full}").json()["staged"] is None
    assert client.get("/api/staged/actions").json()["steps"][0]["summary"] == "Fill album tags on 2 tracks"


def test_folders_are_separate_and_nothing_to_do(client, lib):
    d, full, part, bare, other = _album(lib)
    elsewhere = _insert(lib / "Shared" / "Band" / "Other" / "01 x.mp3", album="", album_artist="")
    r = client.post("/api/tags/fill-album", json={"track_ids": [full, elsewhere]}).json()
    assert r["rows"] == [] and r["tracks"] == 0          # no folder has both a value and an empty
    r = client.post("/api/tags/fill-album", json={"track_ids": [full, other], "preview": False}).json()
    assert r["tracks"] == 0 and "staged" not in r


# 1x1 PNGs, two different images
import base64
PNG_A = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
PNG_B = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


def _covers(monkeypatch, art: dict):
    """read_cover by filename (the rows have no files)."""
    import core.tagger
    monkeypatch.setattr(core.tagger, "read_cover", lambda p: art.get(str(p).rsplit("/", 1)[-1]))


def _staged_cover(client, tid):
    st = client.get(f"/api/library/track/{tid}").json()["staged"]
    return st and st["tags"].get("cover")


def test_cover_fills_tracks_without_art_most_common_first(client, lib, monkeypatch):
    d = lib / "Shared" / "Band" / "Covered"
    a = _insert(d / "01 a.mp3", album="X")
    b = _insert(d / "02 b.mp3", album="X")
    c = _insert(d / "03 c.mp3", album="X")
    e = _insert(d / "04 e.mp3", album="X", has_cover=0)
    _covers(monkeypatch, {"01 a.mp3": ("image/png", PNG_A), "02 b.mp3": ("image/png", PNG_A),
                          "03 c.mp3": ("image/png", PNG_B)})
    r = client.post("/api/tags/fill-album", json={"track_ids": [a, b, c, e]}).json()
    cov = _row(r, "cover")
    assert cov["fill"] == 1 and [v["count"] for v in cov["values"]] == [2, 1]
    assert cov["value"] == str(a) and r["cover_tracks"] == 1 and not _staged_cover(client, e)   # preview stages nothing
    res = client.post("/api/tags/fill-album", json={"track_ids": [a, b, c, e], "preview": False,
                                                    "choices": {f"{d}\ncover": str(c)}}).json()
    assert res["staged"] and res["tracks"] == 1
    from core import coverstore
    assert coverstore.get(_staged_cover(client, e)) == ("image/png", PNG_B)
    assert not any(_staged_cover(client, t) for t in (a, b, c))


def test_cover_from_folder_image_and_skip(client, lib, monkeypatch):
    d = lib / "Shared" / "Band" / "Folder"
    d.mkdir(parents=True)
    (d / "cover.png").write_bytes(PNG_A)
    a = _insert(d / "01 a.mp3", album="X")
    _covers(monkeypatch, {})
    cov = _row(client.post("/api/tags/fill-album", json={"track_ids": [a]}).json(), "cover")
    assert cov["value"] == "folder" and "cover.png" in cov["values"][0]["label"]
    res = client.post("/api/tags/fill-album", json={"track_ids": [a], "preview": False, "skip": [f"{d}\ncover"]}).json()
    assert res["tracks"] == 0 and not _staged_cover(client, a)
