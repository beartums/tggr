"""Releases fetched once are read back from the database (ranking a search's
candidates asks MusicBrainz only for new ones); the refresh job and a release
just added or edited there still ask."""
import time

from core import mbreleases
from core.database import db
from core.providers import musicbrainz as mbp

RID = "11111111-1111-1111-1111-111111111111"
RESP = {"release": {"id": RID, "title": "Album", "artist-credit-phrase": "Artist", "artist-credit": [],
                    "release-group": {"id": "rg"},
                    "medium-list": [{"position": "1", "format": "CD", "track-list": [
                        {"id": "t1", "position": "1", "number": "1", "title": "One", "length": "60000",
                         "recording": {"id": "r1", "title": "One"}}]}]}}


def _mb(monkeypatch):
    calls = []

    def fetch(rid, includes=None):
        calls.append(rid)
        return RESP
    monkeypatch.setattr(mbp.musicbrainzngs, "get_release_by_id", fetch)
    monkeypatch.setattr(mbp, "_RELEASE_CACHE", {})
    return calls


def test_read_back_after_the_memory_cache_goes(temp_db, monkeypatch):
    calls = _mb(monkeypatch)
    first = mbp.get_release(RID)
    mbp._RELEASE_CACHE.clear()                      # a restart, or 15 minutes later
    again = mbp.get_release(RID)
    assert calls == [RID]
    assert again["tracks"][0]["mb_track_id"] == "r1" and again == first


def test_refresh_job_and_fresh_still_ask(temp_db, monkeypatch):
    calls = _mb(monkeypatch)
    mbp.get_release(RID)
    mbp._RELEASE_CACHE.clear()
    mbp.get_release(RID, True)                      # the refresh job (strict), days later
    mbp.get_release(RID, fresh=True)                # just added or edited on MusicBrainz
    assert calls == [RID, RID, RID]


def test_too_old_asks_again(temp_db, monkeypatch):
    calls = _mb(monkeypatch)
    mbp.get_release(RID)
    with db() as conn:
        conn.execute("UPDATE mb_releases SET at = ?", (time.time() - (mbreleases.REFRESH_DAYS + 1) * 86400,))
    mbp._RELEASE_CACHE.clear()
    mbp.get_release(RID)
    assert calls == [RID, RID]


def test_genre_from_the_artist_kept(temp_db, monkeypatch):
    _mb(monkeypatch)
    rel = mbp.get_release(RID)
    rel["mb_album_artist_id"] = "a1"
    asked = []
    monkeypatch.setattr(mbp.musicbrainzngs, "get_artist_by_id",
                        lambda *a, **k: asked.append(1) or {"artist": {"tag-list": [{"name": "folk", "count": "3"}]}})
    mbp.release_genre(rel)
    mbp._RELEASE_CACHE.clear()
    assert mbp.release_genre(mbp.get_release(RID)) and asked == [1]
