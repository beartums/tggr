"""Aurral: read its AURRAL_IDS tag, and unmonitor the tracks it downloaded once scanned."""
import json
from pathlib import Path

import pytest

from core import integrations
from core.database import db
from core.tagger import read_tags
from tests.test_integrations import fake
from tests.test_staging import _insert

IDS = {"artistMbid": "a1", "albumMbid": "rg-1", "trackMbid": "rec-1"}


def _tag(path, ext, value):
    if ext == ".mp3":
        from mutagen.id3 import ID3, TXXX
        t = ID3(path)
        t.add(TXXX(encoding=3, desc="AURRAL_IDS", text=[value]))
        t.save(path)
    elif ext == ".m4a":
        from mutagen.mp4 import MP4, MP4FreeForm
        f = MP4(path)
        f["----:com.apple.iTunes:AURRAL_IDS"] = [MP4FreeForm(value.encode())]
        f.save()
    else:
        import mutagen
        f = mutagen.File(path)
        f["AURRAL_IDS"] = [value]
        f.save()


@pytest.mark.parametrize("ext", [".mp3", ".m4a", ".flac"])
def test_reads_aurral_ids_plain_or_prefixed(make_audio, ext):
    path = make_audio(ext)
    assert read_tags(path)["aurral_ids"] is None
    _tag(path, ext, "AURRAL_IDS=" + json.dumps(IDS))
    assert json.loads(read_tags(path)["aurral_ids"]) == IDS


def _aurral_files(*ids):
    for i, (album, track) in enumerate(ids):
        _insert(Path(f"/music/x/{i}.m4a"),
                aurral_ids=json.dumps({"albumMbid": album, "trackMbid": track}))


def _routes(puts, listing):
    def tracks(url, body):
        if "/tracks/" in url:                      # PUT /api/library/tracks/:id
            puts.append((url.rsplit("/", 1)[1], body))
            return 200, {"success": True}
        album = url.split("albumId=")[1]
        return 200, listing.get(album, [])
    return {"/api/library/tracks": tracks}


def test_unmonitor_pass(client, monkeypatch):
    _aurral_files(("rg-1", "rec-1"), ("rg-1", "rec-2"), ("rg-1", "rec-3"), ("rg-2", "rec-9"))
    listing = {"rg-1": [{"id": "11", "mbid": "rec-1", "title": "One", "monitored": True},
                        {"id": "12", "mbid": "rec-2", "title": "Two", "monitored": False}]}
    puts = []
    calls = fake(monkeypatch, _routes(puts, listing))

    # A preview changes nothing and records nothing.
    r = integrations.aurral_unmonitor("http://aurral", "k", dry_run=True)
    assert (r["unmonitored"], r["already"], r["missing"]) == (1, 1, 2) and puts == []
    assert r["tracks"] == [{"album": "rg-1", "title": "One", "id": "11"}]
    assert integrations.aurral_wanted() == {"rg-1": {"rec-1", "rec-2", "rec-3"}, "rg-2": {"rec-9"}}

    r = integrations.aurral_unmonitor("http://aurral", "k")
    assert r["unmonitored"] == 1 and puts == [("11", {"monitored": False})]
    put = [c for c in calls if c["url"].endswith("/tracks/11")][0]
    assert put["headers"]["x-api-key"] == "k"
    assert integrations.last["aurral_unmonitor"]["ok"]
    # Everything is settled: the next pass asks Aurral nothing.
    assert integrations.aurral_wanted() == {}
    n = len(calls)
    assert integrations.aurral_unmonitor("http://aurral", "k")["unmonitored"] == 0 and len(calls) == n


def test_failures_are_retried_and_a_bad_key_stops(client, monkeypatch):
    _aurral_files(("rg-1", "rec-1"), ("rg-2", "rec-2"))
    fake(monkeypatch, {"/api/library/tracks": (500, {})})
    r = integrations.aurral_unmonitor("http://aurral", "k")
    assert r["failed"] == 2 and not integrations.last["aurral_unmonitor"]["ok"]
    assert integrations.aurral_wanted() == {"rg-1": {"rec-1"}, "rg-2": {"rec-2"}}   # tried again next time

    calls = fake(monkeypatch, {"/api/library/tracks": (401, {})})
    r = integrations.aurral_unmonitor("http://aurral", "bad")
    assert "not authorized" in r["error"] and len(calls) == 1


def test_endpoint_previews_by_default(client, monkeypatch):
    assert client.post("/api/config/aurral/unmonitor").status_code == 400
    client.patch("/api/config", json={"aurral_url": "http://aurral", "aurral_key": "k", "aurral_unmonitor": True})
    _aurral_files(("rg-1", "rec-1"))
    puts = []
    fake(monkeypatch, _routes(puts, {"rg-1": [{"id": "11", "mbid": "rec-1", "title": "One", "monitored": True}]}))
    r = client.post("/api/config/aurral/unmonitor").json()
    assert r["unmonitored"] == 1 and puts == []
    assert client.get("/api/config").json()["aurral_unmonitor"] is True
    r = client.post("/api/config/aurral/unmonitor?dry_run=false").json()
    assert r["unmonitored"] == 1 and puts == [("11", {"monitored": False})]
    with db() as conn:
        assert conn.execute("SELECT status FROM aurral_unmonitored WHERE track_mbid='rec-1'").fetchone()[0] == "unmonitored"


def test_after_scan_only_when_turned_on(client, monkeypatch):
    started = []
    monkeypatch.setattr(integrations.threading, "Thread",
                        lambda target, **k: type("T", (), {"start": lambda self: started.append(target)})())
    client.patch("/api/config", json={"aurral_url": "http://aurral", "aurral_key": "k", "aurral_unmonitor": False})
    integrations.unmonitor_after_scan()
    assert started == []
    client.patch("/api/config", json={"aurral_unmonitor": True})
    integrations.unmonitor_after_scan()
    assert len(started) == 1


def test_unmonitored_list_keeps_what_it_was_and_where_it_is(client, monkeypatch):
    _insert(Path("/music/x/one.m4a"), title="One", artist="A", album="Al",
            aurral_ids=json.dumps({"albumMbid": "rg-1", "trackMbid": "rec-1"}))
    _insert(Path("/music/x/two.m4a"), title="Two", artist="A", album="Al",
            aurral_ids=json.dumps({"albumMbid": "rg-1", "trackMbid": "rec-2"}))
    fake(monkeypatch, _routes([], {"rg-1": [{"id": "11", "mbid": "rec-1", "title": "One", "monitored": True},
                                            {"id": "12", "mbid": "rec-2", "title": "Two", "monitored": False}]}))
    integrations.aurral_unmonitor("http://aurral", "k")
    with db() as conn:                                    # one file leaves the library
        conn.execute("DELETE FROM tracks WHERE path = '/music/x/two.m4a'")
    rows = {r["recording"]: r for r in client.get("/api/config/aurral/unmonitored").json()}
    assert rows["rec-1"]["status"] == "unmonitored" and rows["rec-1"]["aurral_id"] == "11"
    assert (rows["rec-1"]["title"], rows["rec-1"]["path"], rows["rec-1"]["now_path"]) == (
        "One", "/music/x/one.m4a", "/music/x/one.m4a")
    assert rows["rec-2"]["status"] == "already"
    assert (rows["rec-2"]["path"], rows["rec-2"]["now_path"]) == ("/music/x/two.m4a", None)


def test_a_file_scanned_in_again_is_asked_about_again(client, monkeypatch):
    _aurral_files(("rg-1", "rec-1"))
    puts = []
    listing = {"rg-1": [{"id": "11", "mbid": "rec-1", "title": "One", "monitored": True}]}
    fake(monkeypatch, _routes(puts, listing))
    integrations.aurral_unmonitor("http://aurral", "k")
    assert integrations.aurral_wanted() == {}
    # Aurral downloads it again and it is scanned in: asked about (and unmonitored) again.
    import time
    time.sleep(0.01)
    _insert(Path("/music/_ingest/one.m4a"), first_scanned_at=time.time(),
            aurral_ids=json.dumps({"albumMbid": "rg-1", "trackMbid": "rec-1"}))
    assert integrations.aurral_wanted() == {"rg-1": {"rec-1"}}
    assert integrations.aurral_unmonitor("http://aurral", "k")["unmonitored"] == 1 and len(puts) == 2
    assert integrations.aurral_wanted() == {}
