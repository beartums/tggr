"""Album-level MusicBrainz match: pairing, the match endpoint, staged apply."""
import pytest

from core import albummatch
from core.providers import musicbrainz as mbp
from tests.test_staging import _insert, lib  # noqa: F401  (fixture)

REL_ID = "11111111-2222-3333-4444-555555555555"
RELEASE = {
    "mb_album_id": REL_ID, "album": "Abbey Road", "album_artist": "The Beatles",
    "mb_album_artist_id": "aa", "rg_id": "rg", "date": "2019-09-27", "year": "2019", "original_year": "1969",
    "country": "GB", "discs": 1,
    "tracks": [
        {"key": "1-1", "disc": 1, "position": 1, "number": "1", "title": "Come Together", "artist": "The Beatles",
         "mb_artist_id": "aa", "mb_track_id": "r1", "duration": 259.9},
        {"key": "1-2", "disc": 1, "position": 2, "number": "2", "title": "Something", "artist": "The Beatles",
         "mb_artist_id": "aa", "mb_track_id": "r2", "mb_release_track_id": "t2", "duration": 182.0},
        {"key": "1-3", "disc": 1, "position": 3, "number": "3", "title": "Maxwell's Silver Hammer",
         "artist": "The Beatles", "mb_artist_id": "aa", "mb_track_id": "r3", "duration": 207.0},
    ],
}


@pytest.fixture(autouse=True)
def _no_genre_lookup(monkeypatch):
    """No MusicBrainz call for the artist's genres: the release's own tags only."""
    monkeypatch.setattr(mbp.musicbrainzngs, "get_artist_by_id", lambda *a, **k: {"artist": {}})


def test_pairs_on_number_title_and_duration_best_first():
    local = [
        {"id": 1, "title": "Something (2019 Mix)", "track_number": "2", "duration": 182.5},
        {"id": 2, "title": "come together", "track_number": "1", "duration": 260},
        {"id": 3, "title": "Maxwells Silver Hammer", "track_number": "", "duration": 207},   # no number
        {"id": 4, "title": "Her Majesty", "track_number": "17", "duration": 23},           # not on it
    ]
    m = albummatch.match(local, RELEASE["tracks"])
    assert {k: v[0] for k, v in m.items()} == {1: "1-2", 2: "1-1", 3: "1-3", 4: None}
    assert m[2][1] > 0.9 and m[4][1] == 0.0


def test_tags_prefer_the_original_year():
    t = albummatch.tags_for(RELEASE, RELEASE["tracks"][1])
    assert t["year"] == "1969" and t["track_number"] == "2" and t["mb_album_id"] == REL_ID
    assert albummatch.tags_for(RELEASE, RELEASE["tracks"][1], original_year=False)["year"] == "2019"


def test_tags_carry_release_group_and_release_track_ids():
    t = albummatch.tags_for(RELEASE, RELEASE["tracks"][1])
    assert (t["mb_release_group_id"], t["mb_release_track_id"], t["mb_track_id"]) == ("rg", "t2", "r2")
    assert albummatch.tags_for(RELEASE, None)["mb_release_group_id"] == "rg"   # unpaired: album-level only


def test_musicbrainz_quality_groups(client, lib):
    d = lib / "Shared"
    _insert(d / "none" / "1.mp3")                                                     # no album ID
    _insert(d / "old" / "1.mp3", mb_album_id="A", mb_track_id="r")                   # no RG, no release track
    _insert(d / "full" / "1.mp3", mb_album_id="A", mb_release_group_id="g", mb_track_id="r", mb_release_track_id="t")
    _insert(d / "mixed" / "1.mp3", mb_album_id="A", mb_release_group_id="g", mb_track_id="r", mb_release_track_id="t")
    _insert(d / "mixed" / "2.mp3", mb_album_id="B", mb_release_group_id="g", mb_track_id="r", mb_release_track_id="t")
    i = client.get("/api/library/issues").json()
    assert [i[k]["tracks"] for k in ("mb_no_album", "mb_no_release_group", "mb_track_ids", "mb_mixed_album")] == [1, 1, 1, 2]
    assert i["mb_mixed_album"]["albums"] == 1 and i["mb_no_album"]["at"]


def test_quality_checks_turned_off_keep_their_last_result(client, lib):
    _insert(lib / "Shared" / "a" / "1.mp3")
    _insert(lib / "Shared" / "b" / "1.mp3")
    assert client.get("/api/library/issues").json()["mb_no_album"]["tracks"] == 2
    client.patch("/api/config", json={"quality_off": ["mb_no_album"]})
    _insert(lib / "Shared" / "c" / "1.mp3")
    i = client.get("/api/library/issues").json()
    assert i["mb_no_album"] == {**i["mb_no_album"], "tracks": 2, "albums": 2, "off": True}   # not re-run
    assert i["missing_title"]["off"] is False and i["missing_title"]["tracks"] == 3
    r = client.post("/api/library/issues/mb_no_album/check").json()
    assert (r["tracks"], r["albums"], r["off"]) == (3, 3, True)
    assert client.get("/api/library/issues?compute=false").json()["mb_no_album"]["tracks"] == 3
    assert client.post("/api/library/issues/nope/check").status_code == 404


def test_match_then_stage_chosen_fields(client, lib, monkeypatch):
    monkeypatch.setattr(mbp, "get_release", lambda _id: RELEASE)
    d = lib / "Shared" / "Beatles" / "Abbey Road"
    a = _insert(d / "01.mp3", title="Come Together", track_number="1", album="Abbey Road", duration=259.0)
    b = _insert(d / "02.mp3", title="Somthing", track_number="2", duration=181.0)
    r = client.post("/api/lookup/album/match", json={"track_ids": [a, b], "mb_album_id": REL_ID}).json()
    assert [(i["id"], i["key"]) for i in r["items"]] == [(a, "1-1"), (b, "1-2")]
    assert r["unmatched"] == ["1-3"] and r["release"]["album"] == "Abbey Road"

    res = client.post("/api/lookup/album/apply", json={
        "mb_album_id": REL_ID, "pairs": {str(a): "1-1", str(b): "1-2"},
        "fields": ["title", "album", "year", "mb_track_id"]}).json()
    assert res["changed"] == 2 and res["staged"] is True
    assert client.get(f"/api/library/track/{b}").json()["staged"]["tags"] == {
        "title": "Something", "album": "Abbey Road", "year": "1969", "mb_track_id": "r2"}
    assert client.get(f"/api/library/track/{a}").json()["staged"]["tags"] == {"year": "1969", "mb_track_id": "r1"}
    assert client.get("/api/staged/actions").json()["steps"][0]["summary"] == "MusicBrainz: Abbey Road (2 tracks)"
    assert client.post("/api/lookup/album/match", json={"track_ids": [a], "mb_album_id": "x"}).status_code == 400


def test_search_puts_the_tagged_release_first(client, lib, monkeypatch):
    monkeypatch.setattr(mbp, "get_release", lambda _id: RELEASE)
    monkeypatch.setattr(mbp, "search_releases", lambda album, artist, limit=15, offset=0: [
        {"mb_album_id": "x-other", "album": album, "artist": artist, "tracks": 17, "score": 1.0},
        {"mb_album_id": REL_ID, "album": album, "artist": artist, "tracks": 3, "score": 0.9}])
    a = _insert(lib / "Shared" / "x" / "1.mp3", album="Abbey Road", artist="The Beatles", mb_album_id=REL_ID)
    r = client.post("/api/lookup/album/search", json={"track_ids": [a], "source": "tags"}).json()
    assert [c["mb_album_id"] for c in r["candidates"]] == [REL_ID, "x-other"] and r["candidates"][0]["tagged"]
    assert (r["album"], r["artist"], r["local_tracks"]) == ("Abbey Road", "The Beatles", 1)


def test_quality_counts_unmatched_tracks_as_zero(client, lib, monkeypatch):
    local = [{"id": 1, "title": "Come Together", "track_number": "1", "duration": 259},
             {"id": 2, "title": "Something", "track_number": "2", "duration": 182}]
    full = albummatch.quality(local, RELEASE["tracks"])
    half = albummatch.quality(local, RELEASE["tracks"][:1])
    assert full["matched"] == 2 and half["matched"] == 1 and full["quality"] > half["quality"] > 0
    monkeypatch.setattr(mbp, "get_release", lambda _id: RELEASE)
    a = _insert(lib / "Shared" / "x" / "1.mp3", title="Come Together", track_number="1", duration=259.0)
    r = client.post("/api/lookup/album/score", json={"track_ids": [a], "mb_album_id": REL_ID}).json()
    assert (r["matched"], r["local"], r["release_tracks"]) == (1, 1, 3) and r["quality"] > 0.9


def test_number_and_length_alone_never_pair_without_a_title_match():
    local = [{"id": 1, "title": "Her Majesty", "track_number": "1", "duration": 259.9},   # #1 + Come Together's length
             {"id": 2, "title": "", "filename": "02 - Somthing.mp3", "track_number": "", "duration": None}]
    m = albummatch.match(local, RELEASE["tracks"])
    assert m[1] == (None, 0.0)          # right number and length, wrong song
    assert m[2][0] == "1-2"             # untitled: compared by file name


def test_search_by_artist_and_by_track(client, lib, monkeypatch):
    calls = []
    monkeypatch.setattr(mbp, "search_releases", lambda album, artist, limit=15, offset=0: calls.append(("rel", album, artist)) or
                        [{"mb_album_id": "a", "album": "X", "artist": artist, "tracks": 3, "score": 1.0}])
    monkeypatch.setattr(mbp, "releases_with_recording", lambda title, artist: calls.append(("rec", title, artist)) or
                        [{"mb_album_id": "b", "album": "Y", "artist": artist, "tracks": 9, "score": 0.9}])
    a = _insert(lib / "Shared" / "x" / "1.mp3", title="Something", artist="The Beatles", album="Abbey Road")
    r = client.post("/api/lookup/album/search", json={"track_ids": [a], "by": "artist", "source": "tags"}).json()
    assert r["by"] == "artist" and calls[-1] == ("rec", "Something", "The Beatles")   # by your titles
    assert r["candidates"][0]["titles_found"] == 1
    r = client.post("/api/lookup/album/search", json={"track_ids": [a], "by": "track", "track": "Something", "source": "tags"}).json()
    assert r["by"] == "track" and r["track"] == "Something" and calls[-1] == ("rec", "Something", "The Beatles")
    assert client.post("/api/lookup/album/search", json={"track_ids": [a], "by": "track"}).status_code == 400


def test_names_from_path(tmp_path):
    root = tmp_path / "CD Rips"
    f = albummatch.names_from_path
    assert f(str(root / "Leslie Fish" / "Sea of Dreams" / "01 Tam Lin.flac"), root) == ("Sea of Dreams", "Leslie Fish")
    assert f(str(root / "Leslie Fish" / "Sea of Dreams (1990) [FLAC]" / "Disc 2" / "01 x.flac"), root) == ("Sea of Dreams", "Leslie Fish")
    assert f(str(root / "Leslie Fish - Sea of Dreams" / "01 x.flac"), root) == ("Sea of Dreams", "Leslie Fish")
    assert f(str(root / "01 x.flac"), root) == (None, None)
    assert albummatch.is_placeholder("Unknown Album") and albummatch.is_placeholder("Track 3")
    assert not albummatch.is_placeholder("Unknown Pleasures")
    assert albummatch.local_title({"title": "Track 1", "filename": "01 Tam Lin.flac"}) == "Tam Lin"


def test_search_uses_folder_names_for_unknown_tags(client, lib, monkeypatch):
    calls = []
    monkeypatch.setattr(mbp, "search_releases", lambda album, artist, limit=15, offset=0: calls.append((album, artist)) or [])
    d = lib / "Shared" / "Leslie Fish" / "Sea of Dreams"
    a = _insert(d / "01 Tam Lin.flac", title="Track 1", album="Unknown Album", artist="Unknown Artist")
    r = client.post("/api/lookup/album/search", json={"track_ids": [a]}).json()
    assert (r["album"], r["artist"], r["source"]) == ("Sea of Dreams", "Leslie Fish", "auto")    # Unknown -> folders
    b = _insert(d / "02 Bonnie.flac", album="Real Album", artist="Unknown Artist")
    r = client.post("/api/lookup/album/search", json={"track_ids": [b]}).json()
    assert (r["album"], r["artist"]) == ("Real Album", "Leslie Fish")                            # real tag kept
    r = client.post("/api/lookup/album/search", json={"track_ids": [a], "source": "tags"})
    assert r.status_code == 400 and "folder names" in r.json()["detail"]     # placeholders aren't a name


def test_unnamed_tracks_pair_by_number_and_length():
    local = [{"id": 1, "title": "Track 1", "filename": "01 Track 1.flac", "track_number": "1", "duration": 260},
             {"id": 2, "title": "", "filename": "02.flac", "track_number": "", "duration": 181},     # number from the name
             {"id": 3, "title": "Track 3", "filename": "03 Track 3.flac", "track_number": "3", "duration": 150}]  # length off
    m = albummatch.match(local, RELEASE["tracks"])
    assert m[1][0] == "1-1" and m[2][0] == "1-2" and m[3] == (None, 0.0)
    assert albummatch.quality(local, RELEASE["tracks"])["matched"] == 2


def test_underscored_rips_are_unnamed_and_named_by_folder(tmp_path):
    root = tmp_path / "CD Rips"
    assert albummatch.names_from_path(str(root / "Heather_Dale" / "Angel_with_a_Sword" / "01_Track_1.flac"), root) \
        == ("Angel with a Sword", "Heather Dale")
    local = [{"id": 1, "title": "Track 1", "filename": "01_Track_1.flac", "track_number": "", "duration": 259},
             {"id": 2, "title": "", "filename": "02_Track02.flac", "track_number": None, "duration": 183},
             {"id": 3, "title": "Track 3", "filename": "track_03.flac", "track_number": "3", "duration": 207}]
    assert all(albummatch.unnamed(l) for l in local)
    m = albummatch.match(local, RELEASE["tracks"])
    assert m[1][0] == "1-1" and m[2][0] == "1-2" and m[3][0] == "1-3"


def test_cover_only_apply(client, lib, monkeypatch):
    import api.lookup as lk
    monkeypatch.setattr(mbp, "get_release", lambda _id: RELEASE)
    sizes = []
    monkeypatch.setattr(lk, "_fetch_caa", lambda _id, size=1200: sizes.append(size) or ("image/jpeg", b"jpg"))
    (lib / "Shared" / "x").mkdir()
    a = _insert(lib / "Shared" / "x" / "1.mp3", title="Come Together")
    body = {"mb_album_id": REL_ID, "pairs": {str(a): "1-1"}, "fields": []}
    assert client.post("/api/lookup/album/apply", json=body).status_code == 400
    r = client.post("/api/lookup/album/apply", json={**body, "cover": True}).json()     # default: the folder
    assert (r["folder_covers"], r["covers"], r["changed"]) == (1, 0, 0) and r["staged"] and sizes == [1200]
    assert not (lib / "Shared" / "x" / "cover.jpg").exists()                            # staged, not written
    assert client.post("/api/staged/apply", json={}).json()["folder_covers"] == 1
    assert (lib / "Shared" / "x" / "cover.jpg").read_bytes() == b"jpg"
    client.patch("/api/config", json={"cover_target": "both", "cover_embed_size": 500})
    r = client.post("/api/lookup/album/apply", json={**body, "cover": True}).json()
    assert (r["folder_covers"], r["covers"]) == (1, 1) and sizes[-2:] == [1200, 500]


def test_genre_and_composer_fill_empty_and_unpaired_get_album_tags(client, lib, monkeypatch):
    base = {k: v for k, v in RELEASE.items() if k != "genre"}      # other tests' matches cache one on it
    rel = {**base, "tag_list": [{"name": "rock", "count": "4"}, {"name": "pop", "count": "1"}],
           "tracks": [{**RELEASE["tracks"][0], "composer": "John Lennon"},
                      {**RELEASE["tracks"][1], "composer": "George Harrison"}]}
    monkeypatch.setattr(mbp, "get_release", lambda _id: rel)
    d = lib / "Shared" / "Beatles" / "Abbey Road"
    a = _insert(d / "01.mp3", title="Come Together", track_number="1", duration=259.0)
    b = _insert(d / "02.mp3", title="Something", track_number="2", duration=182.0, genre="Pop", composer="G.H.")
    c = _insert(d / "17.mp3", title="Her Majesty", track_number="17", duration=23.0)
    m = client.post("/api/lookup/album/match", json={"track_ids": [a, b, c], "mb_album_id": REL_ID}).json()
    assert m["release"]["genre"] == "Rock" and m["current"]["genre"] == "Pop"
    res = client.post("/api/lookup/album/apply", json={
        "mb_album_id": REL_ID, "pairs": {str(a): "1-1", str(b): "1-2"}, "unpaired": [c],
        "fields": ["album", "genre", "composer"], "keep": ["genre", "composer"]}).json()
    assert res["changed"] == 3
    tags = lambda i: client.get(f"/api/library/track/{i}").json()["staged"]["tags"]
    assert tags(a) == {"album": "Abbey Road", "genre": "Rock", "composer": "John Lennon"}
    assert tags(b) == {"album": "Abbey Road"}                       # its own genre and composer kept
    assert tags(c) == {"album": "Abbey Road", "genre": "Rock"}      # on no release track: album tags only


def test_release_tags_give_album_artist_genre_and_composer(client, monkeypatch):
    rel = {**{k: v for k, v in RELEASE.items() if k != "genre"}, "tag_list": [{"name": "rock", "count": "2"}],
           "tracks": [{**RELEASE["tracks"][1], "composer": "George Harrison"}]}
    monkeypatch.setattr(mbp, "get_release", lambda _id: rel)
    r = client.get(f"/api/lookup/release-tags/{REL_ID}?mb_track_id=r2").json()
    assert r == {"album": "Abbey Road", "album_artist": "The Beatles", "mb_album_artist_id": "aa",
                 "mb_release_group_id": "rg", "year": "1969",
                 "genre": "Rock", "composer": "George Harrison", "track_number": "2", "disc_number": "1",
                 "mb_release_track_id": "t2"}
    assert client.get(f"/api/lookup/release-tags/{REL_ID}?mb_track_id=zz").json()["composer"] is None


def test_apply_genre_override_writes_only_the_kept_genres(client, lib, monkeypatch):
    rel = {**{k: v for k, v in RELEASE.items() if k != "genre"}, "tag_list": [{"name": "rock", "count": "2"}, {"name": "pop", "count": "2"}]}
    monkeypatch.setattr(mbp, "get_release", lambda _id: rel)
    a = _insert(lib / "Shared" / "B" / "A" / "01.mp3", title="Come Together", track_number="1")
    body = {"mb_album_id": REL_ID, "pairs": {str(a): "1-1"}, "fields": ["genre"]}
    client.post("/api/lookup/album/apply", json={**body, "genre": "Rock"})
    assert client.get(f"/api/library/track/{a}").json()["staged"]["tags"] == {"genre": "Rock"}
    assert client.post("/api/lookup/album/apply", json={**body, "genre": ""}).json()["changed"] == 0


def test_pick_release_prefers_the_files_album_then_official_albums():
    rels = [
        {"id": "c", "title": "Greatest Hits", "date": "1990", "release-group": {"primary-type": "Album", "secondary-type-list": ["Compilation"]}},
        {"id": "s", "title": "Something", "date": "1969-10", "release-group": {"primary-type": "Single"}},
        {"id": "a2", "title": "Abbey Road", "date": "2019", "release-group": {"primary-type": "Album"}},
        {"id": "a1", "title": "Abbey Road", "date": "1969", "release-group": {"primary-type": "Album"}},
        {"id": "b", "title": "Bootleg Road", "date": "1968", "status": "Bootleg", "release-group": {"primary-type": "Album"}},
    ]
    assert mbp.pick_release(rels, "Greatest Hits")["id"] == "c"
    assert mbp.pick_release(rels, None)["id"] == "a1"
    assert mbp.pick_release(rels, "Not On Any")["id"] == "a1"
    assert mbp.pick_release([], None) == {}


def test_rows_flag_a_folder_cover_and_album_artist_is_a_check(client, lib):
    from core.database import db
    _insert(lib / "Shared" / "a" / "1.mp3", album_artist="X")
    _insert(lib / "Shared" / "b" / "1.mp3")
    with db() as conn:
        conn.execute("INSERT INTO folder_covers (directory, name) VALUES (?, 'cover.jpg')", (str(lib / "Shared" / "a"),))
    rows = {t["directory"].rsplit("/", 1)[1]: t for t in client.get("/api/library/tracks").json()["tracks"]}
    assert rows["a"]["folder_cover"] is True and rows["b"]["folder_cover"] is False
    assert client.get("/api/library/issues").json()["missing_album_artist"]["tracks"] == 1


def test_albums_count_tracks_failing_each_dot_check(client, lib):
    _insert(lib / "Shared" / "a" / "1.mp3", album="A", artist="X", title="t", album_artist="X")
    _insert(lib / "Shared" / "a" / "2.mp3", album="A", artist="X", album_artist="X")            # no title
    rows = client.get("/api/library/album-list").json()
    q = next(r for r in rows if r["album"] == "A")["quality"]
    assert q["missing_title"] == 1 and q["missing_genre"] == 2 and "missing_album_artist" not in q
    tile = next(a for a in client.get("/api/library/albums").json() if a["album"] == "A")
    assert tile["quality"]["missing_title"] == 1 and tile["track_count"] == 2


def test_prefer_close_orders_likely_releases_first():
    from core.albummatch import prefer_close
    cands = [
        {"mb_album_id": "best-of", "album": "The Very Best of Tracy Chapman", "tracks": 18},
        {"mb_album_id": "live", "album": "Tracy Chapman Live", "tracks": 14},
        {"mb_album_id": "deluxe", "album": "Tracy Chapman (Deluxe Edition)", "tracks": 22},
        {"mb_album_id": "orig", "album": "Tracy Chapman", "tracks": 11},
        {"mb_album_id": "orig-12", "album": "Tracy Chapman", "tracks": 12},
        {"mb_album_id": "unknown", "album": "Tracy Chapman", "tracks": None},
    ]
    order = [c["mb_album_id"] for c in prefer_close(cands, "Tracy Chapman", 11)]
    assert order[:2] == ["orig", "orig-12"]           # close name, nearest track count first
    assert order.index("deluxe") < order.index("best-of")   # brackets ignored: same name, more tracks
    assert order.index("unknown") > order.index("orig-12")  # no track count: not "close"
    assert prefer_close(cands, None, 11)[0]["mb_album_id"] in {"orig"}   # no album name: track fit only


def test_search_pages_with_the_configured_fetch(client, lib, monkeypatch):
    calls = []

    def fake(album, artist, limit=15, offset=0):
        calls.append((limit, offset))
        return [{"mb_album_id": f"r{offset + i}", "album": album, "artist": artist, "tracks": 2} for i in range(limit)]
    monkeypatch.setattr(mbp, "search_releases", fake)
    client.patch("/api/config", json={"album_search_fetch": 10, "album_search_score": 4})
    ids = [_insert(lib / "Shared" / "x" / "1.mp3", album="X", artist="Y")]
    r = client.post("/api/lookup/album/search", json={"track_ids": ids, "album": "X", "artist": "Y"}).json()
    assert calls[-1] == (10, 0) and len(r["candidates"]) == 10
    assert r["fetch"] == 10 and r["more"] is True and r["score_first"] == 4
    more = client.post("/api/lookup/album/search", json={"track_ids": ids, "album": "X", "artist": "Y", "offset": 10}).json()
    assert calls[-1] == (10, 10) and more["candidates"][0]["mb_album_id"] == "r10" and more["offset"] == 10
    assert client.patch("/api/config", json={"album_search_fetch": 500}).status_code == 400
    assert client.patch("/api/config", json={"album_search_score": 0}).status_code == 400


def test_apply_sets_the_disc_number_when_the_file_has_none(client, lib, monkeypatch):
    monkeypatch.setattr(mbp, "get_release", lambda _id: RELEASE)
    d = lib / "Shared" / "Beatles" / "Abbey Road D"
    a = _insert(d / "01.mp3", title="Come Together", track_number="1")
    res = client.post("/api/lookup/album/apply", json={
        "mb_album_id": REL_ID, "pairs": {str(a): "1-1"}, "fields": ["disc_number", "track_number"]}).json()
    assert res["changed"] == 1, res
    assert client.get(f"/api/library/track/{a}").json()["staged"]["tags"] == {"disc_number": "1"}


def test_apply_writes_track_titles_artists_and_numbers(client, lib, monkeypatch):
    monkeypatch.setattr(mbp, "get_release", lambda _id: RELEASE)
    d = lib / "Shared" / "Beatles" / "Abbey Road T"
    a = _insert(d / "02.mp3", title="Somthing", artist="Beatles", track_number="7")
    res = client.post("/api/lookup/album/apply", json={
        "mb_album_id": REL_ID, "pairs": {str(a): "1-2"}, "fields": ["title", "artist", "track_number"]}).json()
    assert res["changed"] == 1, res
    staged = client.get(f"/api/library/track/{a}").json()["staged"]["tags"]
    assert staged == {"title": "Something", "artist": "The Beatles", "track_number": "2"}
