"""Match album says which tracks would be duplicates once the match is written."""
import pytest

from core.providers import musicbrainz as mbp
from tests.test_album_match import REL_ID, RELEASE
from tests.test_staging import _insert, lib  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def _mb(monkeypatch):
    monkeypatch.setattr(mbp.musicbrainzngs, "get_artist_by_id", lambda *a, **k: {"artist": {}})
    monkeypatch.setattr(mbp, "get_release", lambda _id: RELEASE)


def _match(client, ids):
    return {i["id"]: i for i in client.post("/api/lookup/album/match",
                                            json={"track_ids": ids, "mb_album_id": REL_ID}).json()["items"]}


def test_retag_that_makes_a_duplicate_is_flagged_new(client, lib):
    # Already in the library, a different folder: Something by The Beatles.
    other = _insert(lib / "Shared" / "B" / "Abbey Road" / "02.mp3", title="Something", artist="The Beatles",
                    album="Abbey Road", duration=182.0)
    # Yours: badly titled, so not a duplicate now; matching retags it "Something".
    mine = _insert(lib / "Shared" / "x" / "2.mp3", title="Track 2", artist="Beatles", track_number="2", duration=182.5)
    it = _match(client, [mine])[mine]
    assert it["key"] == "1-2"
    d = it["dup"]
    assert d["new"] and d["pct"] >= 60 and d["with"][0]["id"] == other
    assert d["with"][0]["path"] == "Shared/B/Abbey Road/02.mp3" and not d["with"][0]["in_selection"]


def test_already_a_duplicate_is_not_new_and_no_match_no_flag(client, lib):
    _insert(lib / "Shared" / "B" / "AR" / "01.mp3", title="Come Together", artist="The Beatles", duration=259.0)
    mine = _insert(lib / "Shared" / "x" / "1.mp3", title="Come Together", artist="The Beatles",
                   track_number="1", duration=259.5)
    lone = _insert(lib / "Shared" / "x" / "3.mp3", title="Maxwell's Silver Hammer", artist="The Beatles",
                   track_number="3", duration=207.0)
    items = _match(client, [mine, lone])
    assert items[mine]["dup"]["new"] is False
    assert "dup" not in items[lone]


def test_same_recording_id_counts(client, lib):
    other = _insert(lib / "Shared" / "C" / "x.mp3", title="Something (live?)", artist="Someone", mb_track_id="r2")
    mine = _insert(lib / "Shared" / "x" / "2.mp3", title="Something", artist="The Beatles", track_number="2", duration=300.0)
    d = _match(client, [mine])[mine]["dup"]
    assert d["new"] and d["with"][0]["id"] == other and d["pct"] >= 97
