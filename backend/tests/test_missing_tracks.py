import io
import random
from urllib.error import HTTPError

import musicbrainzngs
import pytest

from core import mbreleases
from core.database import db
from core.providers import mbpacer

R1 = "11111111-1111-1111-1111-111111111111"
R2 = "22222222-2222-2222-2222-222222222222"


def _rel(discs: dict[int, int], formats: dict[int, str] | None = None) -> dict:
    return {"album": "A", "tracks": [{"disc": d, "position": p, "title": f"T{d}-{p}", "duration": 100.0}
                                     for d, n in discs.items() for p in range(1, n + 1)],
            "media": [{"disc": d, "format": (formats or {}).get(d, "CD"), "tracks": n} for d, n in discs.items()]}


def _track(directory, n, disc=None, rid=R1, album="A"):
    with db() as conn:
        conn.execute(
            "INSERT INTO tracks (path, filename, directory, format, scanned_at, title, album, track_number,"
            " disc_number, mb_album_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (f"{directory}/{n}-{random.random()}.flac", f"{n}.flac", directory, "flac", 1.0, f"t{n}", album,
             None if n is None else str(n), disc, rid))


def _gaps():
    mbreleases._state = None
    with db() as conn:
        mbreleases.refresh(conn)
    return mbreleases._gaps


def test_missing_positions_are_listed(client):
    mbreleases.store(R1, _rel({1: 5}))
    for n in (1, 2, 4):
        _track("/m/A", n)
    g = _gaps()[("/m/A", "A")]
    assert g["expected"] == 5 and g["missing_count"] == 2
    assert [(m["disc"], m["position"], m["title"]) for m in g["missing"]] == [(1, 3, "T1-3"), (1, 5, "T1-5")]


def test_complete_album_is_not_short(client):
    mbreleases.store(R1, _rel({1: 3}))
    for n in (1, 2, 3):
        _track("/m/A", n)
    assert ("/m/A", "A") not in _gaps()


def test_folder_per_disc_is_not_short_but_an_unheld_disc_is(client):
    mbreleases.store(R1, _rel({1: 2, 2: 2, 3: 2}))
    _track("/m/A/CD1", 1, "1"); _track("/m/A/CD1", 2, "1")
    _track("/m/A/CD2", 1, "2"); _track("/m/A/CD2", 2, "2")
    g = _gaps()
    # Disc 3 is in no folder: both folders show it missing; neither misses the other's disc.
    assert [(m["disc"], m["position"]) for m in g[("/m/A/CD1", "A")]["missing"]] == [(3, 1), (3, 2)]
    assert g[("/m/A/CD2", "A")]["missing_count"] == 2


def test_box_set_numbered_straight_through(client):
    # Disc "1/3" on every file, tracks 1..7: release discs of 3, 2 and 2.
    mbreleases.store(R1, _rel({1: 3, 2: 2, 3: 2}))
    for n in (1, 2, 3, 4, 5, 6, 7):
        _track("/m/A", n, "1/3")
    assert ("/m/A", "A") not in _gaps()
    with db() as conn:
        assert mbreleases.expected(conn, {("/m/A", "A")}) == {("/m/A", "A"): 7}


def test_box_set_numbered_straight_through_lists_the_right_gap(client):
    mbreleases.store(R1, _rel({1: 3, 2: 2, 3: 2}))
    for n in (1, 2, 3, 4, 6, 7):
        _track("/m/A", n, "1")
    g = _gaps()[("/m/A", "A")]
    assert g["missing_count"] == 1 and [(m["disc"], m["position"]) for m in g["missing"]] == [(2, 2)]


def test_box_set_with_discs_tagged_but_numbers_running_on(client):
    mbreleases.store(R1, _rel({1: 3, 2: 2, 3: 2}))
    for d, n in ((1, 1), (1, 2), (1, 3), (2, 4), (2, 5), (3, 6), (3, 7)):
        _track("/m/A", n, f"{d}/3")
    assert ("/m/A", "A") not in _gaps()


def test_numbers_past_a_disc_that_disagree_with_its_tag_are_left_alone(client):
    # A bonus track 3 tagged disc 1 would run on into disc 2: not a straight-through set.
    mbreleases.store(R1, _rel({1: 2, 2: 3}))
    for d, n in ((1, 1), (1, 2), (1, 3), (2, 1)):
        _track("/m/A", n, str(d))
    g = _gaps()[("/m/A", "A")]
    assert [(m["disc"], m["position"]) for m in g["missing"]] == [(2, 2), (2, 3)]


def test_video_media_never_count(client):
    mbreleases.store(R1, _rel({1: 2, 2: 4}, {2: "DVD-Video"}))
    _track("/m/A", 1, "1"); _track("/m/A", 2, "1")
    assert ("/m/A", "A") not in _gaps()


def test_unnumbered_tracks_count_but_list_nothing(client):
    mbreleases.store(R1, _rel({1: 4}))
    _track("/m/A", 1); _track("/m/A", None)
    g = _gaps()[("/m/A", "A")]
    assert g["missing_count"] == 2 and g["missing"] == []


def test_unknown_release_is_never_short(client):
    _track("/m/A", 1, rid=R2)
    assert _gaps() == {}


def test_check_album_list_and_placeholders(client):
    mbreleases.store(R1, _rel({1: 4}))
    for n in (1, 2):
        _track("/m/A", n)
    mbreleases._state = None
    r = client.post("/api/library/issues/missing_tracks/check").json()
    assert (r["tracks"], r["albums"]) == (2, 1)
    tracks = client.get("/api/library/tracks", params={"issue": "missing_tracks"}).json()
    assert tracks["total"] == 2
    row = client.get("/api/library/album-list").json()[0]
    assert (row["tracks"], row["expected"], row["expected_from"], row["missing"]) == (2, 4, "musicbrainz", 2)
    ph = client.get("/api/library/missing-tracks", params={"directories": '["/m/A"]'}).json()
    assert [(p["position"], p["title"]) for p in ph] == [(3, "T1-3"), (4, "T1-4")]


def test_store_keeps_release_sizes_and_targets(client):
    _track("/m/A", 1, rid=R1); _track("/m/B", 1, rid=R2); _track("/m/C", 1, rid="not-a-uuid")
    with db() as conn:
        assert mbreleases.targets(conn) == [R1, R2]
    mbreleases.store(R1, _rel({1: 3}))
    mbreleases.store(R2, None)
    with db() as conn:
        assert mbreleases.targets(conn) == []
        assert conn.execute("SELECT tracks FROM mb_release_sizes WHERE mb_album_id = ?", (R1,)).fetchone()[0] == 3


# ── The pacer ─────────────────────────────────────────────────────────────────

class _Opener:
    def __init__(self, codes):
        self.codes = list(codes)

    def open(self, req, body=None):
        code = self.codes.pop(0)
        if code == 200:
            return io.BytesIO(b"<ok/>")
        if code == "reset":
            from urllib.error import URLError
            raise URLError(ConnectionResetError(104, "Connection reset by peer"))
        if code in ("busy", "limit"):
            msg = {"busy": b'{"error": "The MusicBrainz web server is currently busy. Please try again later."}',
                   "limit": b'{"error": "Your requests are exceeding the allowable rate limit."}'}[code]
            raise HTTPError("http://mb", 503, "Service Unavailable", {}, io.BytesIO(msg))
        raise HTTPError("http://mb", code, "busy", {"Retry-After": "0"} if code == 503 else {}, None)


@pytest.fixture()
def pacer(monkeypatch):
    p = mbpacer.Pacer()
    monkeypatch.setattr(mbpacer, "PACER", p)
    monkeypatch.setattr(mbpacer.time, "sleep", lambda s: None)
    return p


def test_503s_back_off_then_recover(pacer):
    # A 503 without MusicBrainz's "busy" message: maybe our rate, so it backs off.
    assert mbpacer.read(_Opener([503, 503, 200]), None) == b"<ok/>"
    assert pacer.gap == pytest.approx(4.0 * mbpacer.DOWN)      # 1 -> 2 -> 4, then one success
    for _ in range(30):
        pacer.ok()
    assert pacer.gap == mbpacer.FLOOR and pacer.busy_streak == 0


def test_busy_for_everyone_is_retried_at_the_normal_pace(pacer):
    assert mbpacer.read(_Opener(["busy", "busy", 200]), None) == b"<ok/>"
    assert pacer.gap == mbpacer.FLOOR


def test_busy_streak_past_free_backs_off(pacer):
    for _ in range(mbpacer.FREE_BUSY):
        pacer.busy(ours=False)
    assert pacer.gap == mbpacer.FLOOR
    pacer.busy(ours=False)
    assert pacer.gap == mbpacer.FLOOR * mbpacer.UP


def test_our_rate_limit_backs_off_at_once(pacer):
    assert mbpacer.read(_Opener(["limit", 200]), None) == b"<ok/>"
    assert pacer.gap == mbpacer.FLOOR          # 2 s after the refusal, halved by the success
    p = mbpacer.Pacer()
    assert p.busy(ours=True) == 2.0


def test_a_third_refused_at_random_stays_near_the_floor(pacer):
    import random as r
    rng = r.Random(1)
    for _ in range(2000):
        if rng.random() < 0.33:
            pacer.busy(ours=False)
        else:
            pacer.ok()
    assert pacer.gap < 3.0          # was pinned at CEIL (60 s) under the old backoff


def test_connection_reset_backs_off_and_retries(pacer):
    assert mbpacer.read(_Opener(["reset", "reset", 200]), None) == b"<ok/>"
    assert pacer.gap > mbpacer.FLOOR


def test_gap_is_capped_and_retry_after_wins(pacer):
    for _ in range(10):
        pacer.busy()
    assert pacer.gap == mbpacer.CEIL
    p = mbpacer.Pacer()
    assert p.busy(30.0) == 30.0


def test_gives_up_as_network_error_and_404_is_a_response_error(pacer):
    with pytest.raises(musicbrainzngs.NetworkError):
        mbpacer.read(_Opener([503] * mbpacer.ATTEMPTS), None)
    assert pacer.busy_streak == mbpacer.ATTEMPTS
    with pytest.raises(musicbrainzngs.ResponseError):
        mbpacer.read(_Opener([404]), None)


def test_uncaught_attribute_noise_is_dropped():
    import logging
    f = mbpacer._DropUncaught()
    mk = lambda m: logging.LogRecord("musicbrainzngs", logging.INFO, "", 0, m, None, None)  # noqa: E731
    assert not f.filter(mk("in <ws2:artist>, uncaught attribute type-id"))
    assert f.filter(mk("HTTP error 503"))


def _ids(directory):
    with db() as conn:
        return {r["track_number"]: r["id"] for r in conn.execute(
            "SELECT id, track_number FROM tracks WHERE directory = ?", (directory,))}


def test_box_numbers_preview_then_stage(client):
    mbreleases.store(R1, _rel({1: 3, 2: 2}))
    for d, n in ((1, 1), (1, 2), (1, 3), (2, 4), (2, 5)):
        _track("/m/Box", n, f"{d}/2")
    _track("/m/Fine", 1, "1"); _track("/m/Fine", 2, "1")
    albums = client.post("/api/tags/box-numbers", json={}).json()["albums"]
    assert [a["directory"] for a in albums] == ["/m/Box"]
    box = albums[0]
    # Disc 1 changes too: its numbers gain totals.
    assert [(t["track_number"], t["new_disc"], t["new_track"]) for t in box["tracks"]] == [
        ("1", "1/2", "1/3"), ("2", "1/2", "2/3"), ("3", "1/2", "3/3"), ("4", "2/2", "1/2"), ("5", "2/2", "2/2")]
    ids = _ids("/m/Box")
    assert client.get(f"/api/library/track/{ids['4']}").json()["staged"] is None
    res = client.post("/api/tags/box-numbers", json={"preview": False}).json()
    assert res["tracks"] == 5 and res["staged"] is True
    assert client.get(f"/api/library/track/{ids['5']}").json()["staged"]["tags"] == \
        {"track_number": "2/2"}     # disc 2/2 was already right
    # Staged values count: nothing left to renumber.
    assert client.post("/api/tags/box-numbers", json={}).json()["albums"] == []


def test_box_numbers_skips_albums_left_out(client):
    mbreleases.store(R1, _rel({1: 1, 2: 1}))
    _track("/m/Box", 1, "1"); _track("/m/Box", 2, "1")
    res = client.post("/api/tags/box-numbers", json={"preview": False, "skip": [["/m/Box", "A"]]}).json()
    assert res["tracks"] == 0 and len(res["albums"]) == 1
