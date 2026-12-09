"""MusicBrainz IDs the files already have come first when matching."""
import dataclasses

import pytest

from core import albummatch
from core.providers import musicbrainz as mbp
from core.providers.base import TrackMetadata
from tests.test_album_match import REL_ID, RELEASE
from tests.test_staging import _insert, lib  # noqa: F401  (fixture)

RG = "99999999-2222-3333-4444-555555555555"


@pytest.fixture(autouse=True)
def _no_genre_lookup(monkeypatch):
    monkeypatch.setattr(mbp.musicbrainzngs, "get_artist_by_id", lambda *a, **k: {"artist": {}})


def test_ids_pair_before_titles_and_numbers():
    local = [
        # Wrong title and number, but tagged with the release track: paired by ID.
        {"id": 1, "title": "Track 7", "track_number": "7", "mb_release_track_id": "t2"},
        # Tagged with the recording only.
        {"id": 2, "title": "zzz", "track_number": "9", "mb_track_id": "r3"},
        # Would have taken 1-2 by title: it's already spoken for by ID.
        {"id": 3, "title": "Something", "track_number": "2", "duration": 182},
    ]
    m = albummatch.match(local, RELEASE["tracks"])
    assert m[1] == ("1-2", 1.0) and m[2] == ("1-3", 0.98)
    assert m[3][0] is None
    assert albummatch.id_match(local[0], RELEASE["tracks"][1]) == "mb_release_track_id"


def test_match_reports_the_pairing_id_and_current_ids(client, lib, monkeypatch):
    monkeypatch.setattr(mbp, "get_release", lambda _id: RELEASE)
    d = lib / "Shared" / "B" / "A"
    a = _insert(d / "01.mp3", title="xx", track_number="5", mb_track_id="r1", mb_album_id="old-rel")
    r = client.post("/api/lookup/album/match", json={"track_ids": [a], "mb_album_id": REL_ID}).json()
    it = r["items"][0]
    assert (it["key"], it["by_id"]) == ("1-1", "mb_track_id")
    assert it["mb"] == {"mb_track_id": "r1", "mb_album_id": "old-rel"}
    assert r["current"]["mb_album_id"] == "old-rel"


def test_search_pins_tagged_release_then_its_group(client, lib, monkeypatch):
    monkeypatch.setattr(mbp, "get_release", lambda _id: {**RELEASE, "rg_id": RG})
    monkeypatch.setattr(mbp, "search_releases", lambda album, artist, limit=15, offset=0: [
        {"mb_album_id": "x-other", "album": album, "artist": artist, "tracks": 3, "score": 1.0, "rg_id": "else"},
        {"mb_album_id": "ed-2", "album": album, "artist": artist, "tracks": 3, "score": 0.9, "rg_id": RG}])
    monkeypatch.setattr(mbp, "releases_in_group", lambda rg, limit=50: [
        {"mb_album_id": REL_ID, "album": "Abbey Road", "tracks": 3, "rg_id": RG},
        {"mb_album_id": "ed-2", "album": "Abbey Road", "tracks": 3, "rg_id": RG},
        {"mb_album_id": "ed-3", "album": "Abbey Road", "tracks": 17, "rg_id": RG}])
    a = _insert(lib / "Shared" / "x" / "1.mp3", album="Abbey Road", artist="The Beatles",
                mb_album_id=REL_ID, mb_release_group_id=RG)
    r = client.post("/api/lookup/album/search", json={"track_ids": [a], "source": "tags"}).json()
    ids = [c["mb_album_id"] for c in r["candidates"]]
    assert ids == [REL_ID, "ed-2", "ed-3", "x-other"]
    assert r["candidates"][0]["tagged"] and r["candidates"][1]["same_group"] and not r["candidates"][3].get("same_group")


def test_search_without_an_album_name_still_offers_the_tagged_release(client, lib, monkeypatch):
    monkeypatch.setattr(mbp, "get_release", lambda _id: RELEASE)
    a = _insert(lib / "Shared" / "x" / "1.mp3", mb_album_id=REL_ID)
    r = client.post("/api/lookup/album/search", json={"track_ids": [a], "source": "tags"}).json()
    assert [c["mb_album_id"] for c in r["candidates"]] == [REL_ID]


def test_track_lookup_puts_the_tagged_recording_first(client, lib, monkeypatch):
    from api import lookup as lk
    got = {}

    async def by_id(rec, prefer_release=None, prefer_album=None):
        got.update(rec=rec, rel=prefer_release)
        return TrackMetadata(title="Something", mb_track_id=rec, mb_album_id=prefer_release, source="musicbrainz", score=1.0)

    async def search(**kw):
        return [TrackMetadata(title="Something", mb_track_id="r2", mb_album_id=REL_ID, source="musicbrainz", score=0.99),
                TrackMetadata(title="Something", mb_track_id="r9", mb_album_id="other", source="musicbrainz", score=0.95)]
    monkeypatch.setattr(lk._mb, "lookup_by_id", by_id)
    monkeypatch.setattr(lk._mb, "search", search)
    monkeypatch.setattr(lk, "_acoustid_key", lambda: "")
    rec = "22222222-2222-3333-4444-555555555555"
    a = _insert(lib / "Shared" / "x" / "2.mp3", title="Something", mb_track_id=rec, mb_album_id=REL_ID)
    r = client.post(f"/api/lookup/search/{a}").json()
    assert got == {"rec": rec, "rel": REL_ID}
    assert r[0]["tagged"] and r[0]["mb_track_id"] == rec and [x["mb_track_id"] for x in r[1:]] == ["r2", "r9"]


def test_pick_release_prefers_the_tagged_release():
    rels = [{"id": "a", "title": "Hits", "date": "1990"}, {"id": "b", "title": "Album", "date": "2000"}]
    assert mbp.pick_release(rels, "Album", prefer_id="a")["id"] == "a"
    assert mbp.pick_release(rels, "Album", prefer_id="zz")["id"] == "b"
    assert dataclasses.is_dataclass(TrackMetadata)


def test_search_by_release_link_comes_first(client, lib, monkeypatch):
    monkeypatch.setattr(mbp, "get_release", lambda _id: {**RELEASE, "rg_id": RG} if _id == REL_ID else None)
    monkeypatch.setattr(mbp, "search_releases", lambda album, artist, limit=15, offset=0: [
        {"mb_album_id": "x-other", "album": album, "artist": artist, "tracks": 3, "score": 1.0, "rg_id": "else"}])
    monkeypatch.setattr(mbp, "releases_in_group", lambda rg, limit=50: [
        {"mb_album_id": REL_ID, "album": "Abbey Road", "tracks": 3, "rg_id": RG},
        {"mb_album_id": "ed-2", "album": "Abbey Road", "tracks": 3, "rg_id": RG}])
    a = _insert(lib / "Shared" / "x" / "1.mp3", album="Abbey Road", artist="The Beatles")
    r = client.post("/api/lookup/album/search", json={
        "track_ids": [a], "source": "tags", "mbid": f"https://musicbrainz.org/release/{REL_ID.upper()}"}).json()
    assert [c["mb_album_id"] for c in r["candidates"]] == [REL_ID, "ed-2", "x-other"]
    assert r["candidates"][0]["by_mbid"] and r["candidates"][1]["same_group"]


def test_search_by_release_group_id_and_bad_ids(client, lib, monkeypatch):
    monkeypatch.setattr(mbp, "get_release", lambda _id: None)
    monkeypatch.setattr(mbp, "search_releases", lambda *a, **k: [])
    monkeypatch.setattr(mbp, "releases_in_group", lambda rg, limit=50: [
        {"mb_album_id": "ed-1", "album": "Abbey Road", "tracks": 3, "rg_id": RG}] if rg == RG else [])
    a = _insert(lib / "Shared" / "x" / "1.mp3")
    r = client.post("/api/lookup/album/search", json={"track_ids": [a], "mbid": RG}).json()
    assert [c["mb_album_id"] for c in r["candidates"]] == ["ed-1"] and r["candidates"][0]["by_mbid"]
    assert client.post("/api/lookup/album/search", json={"track_ids": [a], "mbid": "nope"}).status_code == 400
    assert client.post("/api/lookup/album/search", json={"track_ids": [a], "mbid": f"release/{RG}"}).status_code == 404
