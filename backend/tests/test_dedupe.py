"""Duplicates: by cleaned-up tags + length, by sound (fingerprints), and albums."""
import json
import random

from core import duplicates, fingerprintjob
from core.database import db


def _insert(title, artist, *, duration=200.0, fmt="mp3", bitrate=320, size=100, directory="/m/A", album=None,
            album_artist=None, mtime=1.0):
    with db() as conn:
        return conn.execute(
            "INSERT INTO tracks (path, filename, directory, format, scanned_at, title, artist, duration, bitrate, "
            "size, album, album_artist, mtime) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"{directory}/{title}-{random.random()}.{fmt}", f"{title}.{fmt}", directory, fmt, 1.0, title, artist,
             duration, bitrate, size, album, album_artist, mtime)).lastrowid


def _groups(client):
    return [[t["id"] for t in g["tracks"]] for g in client.get("/api/library/duplicates").json()["groups"]]


def test_cleaned_up_names_match_and_lossless_is_kept(client):
    mp3 = _insert("Come Together", "The Beatles", bitrate=320)
    flac = _insert("Come Together - Remastered 2009", "Beatles", fmt="flac", bitrate=900)
    feat = _insert("Come Together (feat. Billy Preston)", "The Beatles feat. Billy Preston", bitrate=128)
    _insert("Something", "The Beatles")
    assert _groups(client) == [[flac, mp3, feat]]


def test_lengths_must_be_close(client):
    studio = _insert("Wait For It", "Leslie Odom Jr.", duration=193.0)
    copy = _insert("Wait For It", "Leslie Odom Jr.", duration=194.5)
    _insert("Wait For It", "Leslie Odom Jr.", duration=240.0)                # a live take
    assert sorted(_groups(client)[0]) == sorted([studio, copy]) and len(_groups(client)) == 1


def test_issue_counts_and_view_follow_the_groups(client):
    a = _insert("Song", "Artist")
    b = _insert("Song", "artist")
    _insert("Other", "Artist")
    assert client.get("/api/library/issues").json()["duplicate_tracks"]["tracks"] == 2
    got = [t["id"] for t in client.get("/api/library/tracks", params={"issue": "duplicate_tracks"}).json()["tracks"]]
    assert sorted(got) == sorted([a, b])
    c = _insert("Song", "ARTIST")                                           # the cache notices new tracks
    assert client.get("/api/library/issues").json()["duplicate_tracks"]["tracks"] == 3 and c


def test_duplicate_albums_by_folder(client):
    for d in ("/m/Beatles/Abbey Road", "/m/Beatles/Abbey Road (Remaster)"):
        _insert("Come Together", "The Beatles", directory=d, album="Abbey Road" if "Rem" not in d else "Abbey Road (Remastered)",
                album_artist="The Beatles")
    _insert("X", "Y", directory="/m/Y/Solo", album="Solo")
    assert client.get("/api/library/issues").json()["duplicate_albums"]["tracks"] == 2
    rows = client.get("/api/library/album-list", params={"issue": "duplicate_albums"}).json()
    assert sorted(r["directory"] for r in rows) == ["/m/Beatles/Abbey Road", "/m/Beatles/Abbey Road (Remaster)"]


def test_sound_matches_copies_whose_tags_disagree(client):
    rnd = random.Random(1)
    fp = [rnd.getrandbits(32) for _ in range(240)]
    near = [x ^ (1 << rnd.randrange(12)) if i % 3 == 0 else x for i, x in enumerate(fp)]   # a re-encode: low bits flip
    other = [rnd.getrandbits(32) for _ in range(240)]
    a = _insert("Track 01", "Unknown Artist", duration=200)
    b = _insert("Wait For It", "Leslie Odom Jr.", duration=201)
    c = _insert("Something else", "Someone", duration=200)
    with db() as conn:
        conn.executemany("INSERT INTO fingerprints (track_id, mtime, fp) VALUES (?, 1.0, ?)",
                         [(a, json.dumps(fp)), (b, json.dumps(near)), (c, json.dumps(other))])
    assert [sorted(g) for g in _groups(client)] == [sorted([a, b])]


def test_fingerprint_job_stores_and_resumes(client, monkeypatch):
    a = _insert("A", "X")
    b = _insert("B", "X")
    monkeypatch.setattr(fingerprintjob, "available", lambda: True)
    monkeypatch.setattr(fingerprintjob, "fingerprint", lambda path: [1, 2, 3] if path.startswith("/m/A/A-") else [])
    r = client.post("/api/library/fingerprints").json()
    assert r["tracks"] == 2
    job = client.get(f"/api/jobs/{r['job_id']}").json()
    assert (job["kind"], job["status"], job["scanned"], job["changed"]) == ("fingerprint", "done", 2, 1)
    assert client.get("/api/library/fingerprints").json()["fingerprinted"] == 2   # a failure counts as done
    assert client.post("/api/library/fingerprints").json() == {"job_id": None, "tracks": 0}
    with db() as conn:
        conn.execute("UPDATE tracks SET mtime = 2.0 WHERE id = ?", (a,))
    assert client.post("/api/library/fingerprints").json()["tracks"] == 1          # changed file: again
    assert b


def test_normalizing():
    assert duplicates.norm_title('Let It Go (From "Frozen")') == "let it go"
    assert duplicates.norm_artist("The Pogues; Kirsty MacColl") == "pogues"


def _mbid(tid, rec):
    with db() as conn:
        conn.execute("UPDATE tracks SET mb_track_id = ? WHERE id = ?", (rec, tid))


def test_same_musicbrainz_recording_matches_whatever_the_tags(client):
    a = _insert("Track 01", "Unknown", duration=200)
    b = _insert("Wait For It", "Leslie Odom Jr.", duration=260)
    _mbid(a, "11111111-1111-1111-1111-111111111111")
    _mbid(b, "11111111-1111-1111-1111-111111111111")
    g = client.get("/api/library/duplicates").json()["groups"]
    assert [sorted(t["id"] for t in x["tracks"]) for x in g] == [sorted([a, b])]
    assert g[0]["likelihood"] == 97 and g[0]["tracks"][0]["evidence"] == {"musicbrainz": 97}


def test_different_recordings_with_the_same_name_are_unlikely(client):
    a = _insert("Intro", "Artist", duration=60)
    b = _insert("Intro", "Artist", duration=60)
    _mbid(a, "11111111-1111-1111-1111-111111111111")
    _mbid(b, "22222222-2222-2222-2222-222222222222")
    assert _groups(client) == []


def test_threshold_setting_and_likelihoods(client):
    a = _insert("Song", "Artist", duration=200, album="One")
    b = _insert("Song", "Artist", duration=200, album="One")       # 80 + same album = 90
    c = _insert("Song", "Artist", duration=202, album="Other")     # 70 with each
    g = client.get("/api/library/duplicates").json()
    assert g["min_likelihood"] == 60 and len(g["groups"]) == 1
    by = {t["id"]: t["likelihood"] for t in g["groups"][0]["tracks"]}
    assert by == {a: 90, b: 90, c: 70}
    client.patch("/api/config", json={"duplicate_min_likelihood": 85})
    assert [sorted(x) for x in _groups(client)] == [sorted([a, b])]
    client.patch("/api/config", json={"duplicate_min_likelihood": 95})
    assert _groups(client) == []


def test_list_rows_carry_the_duplicate_mark(client):
    mp3 = _insert("Song", "Artist", fmt="mp3", bitrate=320)
    flac = _insert("Song", "Artist", fmt="flac", bitrate=900)
    _insert("Other", "Artist")
    rows = {t["id"]: t for t in client.get("/api/library/tracks").json()["tracks"]}
    m = rows[mp3]["duplicate"]
    assert (m["pct"], m["keeper"], [o["id"] for o in m["others"]], m["others"][0]["format"]) == (80, False, [flac], "flac")
    assert rows[flac]["duplicate"]["keeper"] is True
    assert all(t["duplicate"] is None for i, t in rows.items() if i not in (mp3, flac))
    client.patch("/api/config", json={"quality_off": ["duplicate_tracks"]})
    assert all(t["duplicate"] is None for t in client.get("/api/library/tracks").json()["tracks"])


def test_keep_order_beats_quality(client, tmp_path):
    sh, sd = str(tmp_path / "Shared"), str(tmp_path / "Side")
    (tmp_path / "Shared").mkdir(); (tmp_path / "Side").mkdir()
    client.patch("/api/config", json={"library_roots": [sh, sd], "duplicate_keep_libraries": [sh]})
    side = _insert("Song", "Artist", fmt="flac", bitrate=900, directory=sd + "/A")
    shared = _insert("Song", "Artist", fmt="mp3", bitrate=320, directory=sh + "/A")
    g = client.get("/api/library/duplicates").json()
    assert g["keep_libraries"] == [sh] and _groups(client) == [[shared, side]]
    assert {t["id"]: t["library"] for t in g["groups"][0]["tracks"]} == {shared: sh, side: sd}
    client.patch("/api/config", json={"duplicate_keep_libraries": []})
    assert _groups(client) == [[side, shared]]


def test_fuller_album_is_kept_and_mates_counted(client):
    full = [_insert(t, "Artist", directory="/m/Full", album="LP") for t in ("Song", "Two", "Three")]
    loose = _insert("Song", "Artist", fmt="flac", bitrate=900, directory="/m/Loose")
    g = client.get("/api/library/duplicates").json()["groups"]
    assert [[t["id"] for t in x["tracks"]] for x in g] == [[full[0], loose]]
    by = {t["id"]: t for t in g[0]["tracks"]}
    assert (by[full[0]]["album_mates"], by[loose]["album_mates"], by[loose]["album_key"]) == (3, 1, "")


def test_duplicate_albums_compared_side_by_side(client):
    lp = [_insert(t, "Artist", directory="/m/LP", album="LP") for t in ("One", "Two", "Three")]
    ep = [_insert(t, "Artist", fmt="flac", bitrate=900, directory="/m/EP", album="EP") for t in ("One", "Two")]
    _insert("Solo", "Other", directory="/m/Solo", album="Solo")
    s = client.get("/api/library/duplicate-albums").json()["sets"]
    assert len(s) == 1
    lp_a, ep_a = s[0]["albums"]                                             # more tracks ranks first
    assert sorted(t["id"] for t in lp_a["tracks"]) == lp and sorted(lp_a["shared"]) == sorted(lp[:2])
    assert sorted(ep_a["shared"]) == sorted(ep) and ep_a["release_tracks"] is None


def test_a_song_or_two_on_a_compilation_does_not_join_albums(client):
    for t in ("One", "Two", "Three", "Four"):
        _insert(t, "Artist", directory="/m/LP", album="LP")
    _insert("One", "Artist", directory="/m/Hits", album="Hits")
    for t in ("Five", "Six", "Seven"):
        _insert(t, "Other", directory="/m/Hits", album="Hits")
    assert client.get("/api/library/duplicate-albums").json()["sets"] == []


def test_albums_kept_as_both_stop_counting(client):
    a = [_insert(t, "Artist", directory="/m/A", album="LP") for t in ("One", "Two")]
    b = [_insert(t, "Artist", directory="/m/B", album="LP (Deluxe)") for t in ("One", "Two")]
    s = client.get("/api/library/duplicate-albums").json()["sets"]
    assert len(s) == 1 and sorted(s[0]["albums"][0]["folder_tracks"] + s[0]["albums"][1]["folder_tracks"]) == sorted(a + b)
    assert client.post("/api/library/duplicate-albums/keep-both", json={"directories": ["/m/A", "/m/B"]}).status_code == 200
    assert client.get("/api/library/duplicate-albums").json()["sets"] == []
    assert _groups(client) == []
    assert client.patch("/api/config", json={"duplicate_keep_both": []}).status_code == 200
    assert len(_groups(client)) == 2
