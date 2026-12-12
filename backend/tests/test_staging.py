"""Staged changes, library-root organize, and safe moves + undo."""
import errno
import os
import shutil
import subprocess

import pytest
from pathlib import Path

from core import fileops, staging
from core.config import settings
from core.database import db
from core.tagger import read_tags
from tests.conftest import FFMPEG

needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="ffmpeg not available")


def _mp3(path, **tags):
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = [a for k, v in tags.items() for a in ("-metadata", f"{k}={v}")]
    subprocess.run(
        [FFMPEG, "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "0.3",
         "-c:a", "libmp3lame", *meta, "-y", str(path)],
        check=True, capture_output=True,
    )
    return path


def _insert(path, **extra):
    cols = {"path": str(path), "filename": path.name, "directory": str(path.parent),
            "format": "mp3", "scanned_at": 1.0, **extra}
    with db() as conn:
        names = ", ".join(cols)
        ph = ", ".join("?" * len(cols))
        return conn.execute(f"INSERT INTO tracks ({names}) VALUES ({ph})", list(cols.values())).lastrowid


@pytest.fixture()
def lib(client, tmp_path, monkeypatch):
    """/music with a Shared root and per-library roots under Libraries/."""
    music = tmp_path / "music"
    (music / "Shared").mkdir(parents=True)
    (music / "Libraries" / "Music - Christmas").mkdir(parents=True)
    monkeypatch.setattr(settings, "music_dir", music)
    client.patch("/api/config", json={
        "library_roots": [str(music / "Shared"), str(music / "Libraries" / "*")],
        "rename_template": "{album_artist}/{album}/{track_number:02d} {title}",
    })
    return music


# ── staging ──────────────────────────────────────────────────────────────────

@needs_ffmpeg
def test_edit_is_staged_until_applied(client, lib):
    f = _mp3(lib / "Shared" / "a.mp3", title="Old")
    tid = _insert(f, title="Old")

    assert client.patch(f"/api/tags/{tid}", json={"title": "New"}).json()["staged"] is True
    assert read_tags(str(f))["title"] == "Old"          # file untouched
    t = client.get(f"/api/library/track/{tid}").json()
    assert t["title"] == "Old"                          # DB untouched
    assert t["staged"]["tags"] == {"title": "New"}      # overlay for the UI

    diff = client.get("/api/staged").json()
    assert diff["count"] == 1
    assert diff["tracks"][0]["changes"] == [{"field": "title", "old": "Old", "new": "New"}]

    res = client.post("/api/staged/apply", json={}).json()
    assert res["applied"] == 1 and res["errors"] == [] and res["change_id"]
    assert read_tags(str(f))["title"] == "New"
    assert client.get(f"/api/library/track/{tid}").json()["staged"] is None
    assert client.get("/api/staged/count").json()["count"] == 0

    client.post(f"/api/library/history/{res['change_id']}/undo")
    assert read_tags(str(f))["title"] == "Old"


def test_staging_the_current_value_is_not_a_change(client, lib):
    tid = _insert(lib / "Shared" / "a.mp3", title="Same", genre="")
    client.patch(f"/api/tags/{tid}", json={"title": "Same", "genre": ""})
    assert client.get("/api/staged/count").json()["count"] == 0

    client.patch(f"/api/tags/{tid}", json={"title": "Other"})
    client.patch(f"/api/tags/{tid}", json={"title": "Same"})  # edited back
    assert client.get("/api/staged/count").json()["count"] == 0


def test_discard_selected_and_all(client, lib):
    a = _insert(lib / "Shared" / "a.mp3", title="A")
    b = _insert(lib / "Shared" / "b.mp3", title="B")
    client.post("/api/tags/bulk", json={"track_ids": [a, b], "tags": {"genre": "Soundtrack"}})
    assert client.get("/api/staged/count").json()["count"] == 2
    assert client.post("/api/staged/discard", json={"track_ids": [a]}).json()["discarded"] == 1
    assert client.post("/api/staged/discard", json={}).json()["discarded"] == 1


@needs_ffmpeg
def test_staging_off_writes_immediately(client, lib):
    f = _mp3(lib / "Shared" / "a.mp3", title="Old")
    tid = _insert(f, title="Old")
    client.patch("/api/config", json={"stage_changes": False})
    res = client.patch(f"/api/tags/{tid}", json={"title": "New"}).json()
    assert res["staged"] is False and res["applied"] == 1
    assert read_tags(str(f))["title"] == "New"


def test_find_replace_builds_on_staged_value(client, lib):
    tid = _insert(lib / "Shared" / "a.mp3", artist="The Beatles")
    client.patch(f"/api/tags/{tid}", json={"artist": "The Beatles (UK)"})
    client.post("/api/tags/find-replace",
                json={"track_ids": [tid], "field": "artist", "find": "The ", "replace": ""})
    assert client.get(f"/api/library/track/{tid}").json()["staged"]["tags"]["artist"] == "Beatles (UK)"


def test_settings_patch_keeps_unsent_fields(client):
    client.patch("/api/config", json={"rename_on_save": True})
    client.patch("/api/config", json={"discogs_token": "x"})
    assert client.get("/api/config").json()["rename_on_save"] is True


# ── organize ─────────────────────────────────────────────────────────────────

@needs_ffmpeg
def test_organize_stays_inside_the_tracks_library(client, lib):
    src = _mp3(lib / "Libraries" / "Music - Christmas" / "loose" / "x.mp3")
    tid = _insert(src, title="Silent Night", album="Carols", album_artist="Choir", track_number="3")

    res = client.post("/api/tags/reorganize", json={"track_ids": [tid]}).json()
    assert res["planned"] == 1 and res["staged"] is True
    dest = lib / "Libraries" / "Music - Christmas" / "Choir" / "Carols" / "03 Silent Night.mp3"
    assert client.get("/api/staged").json()["tracks"][0]["new_path"] == str(dest)
    assert src.exists() and not dest.exists()  # nothing moved yet

    assert client.post("/api/staged/apply", json={}).json()["applied"] == 1
    assert dest.exists() and not src.exists()
    assert not (lib / "Libraries" / "Music - Christmas" / "loose").exists()  # emptied folder pruned
    assert (lib / "Libraries" / "Music - Christmas").is_dir()                # root kept
    assert not (lib / "Choir").exists()  # never the music dir itself


@needs_ffmpeg
def test_move_to_layout_preview_stages_nothing_and_apply_matches_it(client, lib):
    a = _insert(_mp3(lib / "Shared" / "a.mp3"), title="One", album="Al", album_artist="X", track_number="1")
    b = _insert(_mp3(lib / "Shared" / "b.mp3"), title="Two", album="Al", album_artist="X", track_number="2")
    c = _insert(_mp3(lib / "Shared" / "c.mp3"), title="Two", album="Al", album_artist="X", track_number="2")
    home = _mp3(lib / "Shared" / "X" / "Al" / "03 Three.mp3")
    d = _insert(home, title="Three", album="Al", album_artist="X", track_number="3")
    ids = [a, b, c, d]

    pv = client.post("/api/tags/reorganize", json={"track_ids": ids, "preview": True}).json()
    assert [m["id"] for m in pv["moves"]] == [a]
    assert pv["moves"][0]["to"] == str(lib / "Shared" / "X" / "Al" / "01 One.mp3")
    assert pv["in_place"] == 1
    assert {e["id"] for e in pv["errors"]} == {b, c} and "would land on" in pv["errors"][0]["error"]
    assert client.get("/api/staged/count").json()["count"] == 0

    res = client.post("/api/tags/reorganize", json={"track_ids": ids}).json()
    assert res["planned"] == 1
    assert [t["id"] for t in client.get("/api/staged").json()["tracks"]] == [a]


def test_organize_refuses_tracks_outside_every_root(client, lib):
    tid = _insert(lib / "Elsewhere" / "x.mp3", title="T")
    res = client.post("/api/tags/reorganize", json={"track_ids": [tid]}).json()
    assert res["planned"] == 0
    assert "library root" in res["errors"][0]["error"]
    assert client.get("/api/staged/count").json()["count"] == 0


@needs_ffmpeg
def test_organize_uses_staged_tags(client, lib):
    src = _mp3(lib / "Shared" / "x.mp3")
    tid = _insert(src, title="T", album="Old", album_artist="A", track_number="1")
    client.patch(f"/api/tags/{tid}", json={"album": "New"})
    client.post("/api/tags/reorganize", json={"track_ids": [tid]})
    client.post("/api/staged/apply", json={})
    moved = lib / "Shared" / "A" / "New" / "01 T.mp3"
    assert moved.exists() and read_tags(str(moved))["album"] == "New"


@needs_ffmpeg
def test_rename_on_save_stages_the_move(client, lib):
    src = _mp3(lib / "Shared" / "x.mp3")
    tid = _insert(src, title="T", album="Alb", album_artist="A", track_number="2")
    client.patch("/api/config", json={"rename_on_save": True})
    client.patch(f"/api/tags/{tid}", json={"title": "U"})
    staged = client.get(f"/api/library/track/{tid}").json()["staged"]
    assert staged["new_path"] == str(lib / "Shared" / "A" / "Alb" / "02 U.mp3")


@needs_ffmpeg
def test_apply_refuses_colliding_or_existing_destinations(client, lib):
    a = _insert(_mp3(lib / "Shared" / "a.mp3"), title="Same", album="Al", album_artist="X", track_number="1")
    b = _insert(_mp3(lib / "Shared" / "b.mp3"), title="Same", album="Al", album_artist="X", track_number="1")
    # Separately, so each plan is clean; together, Move to layout refuses both.
    client.post("/api/tags/reorganize", json={"track_ids": [a]})
    client.post("/api/tags/reorganize", json={"track_ids": [b]})
    res = client.post("/api/staged/apply", json={}).json()
    assert res["applied"] == 0 and len(res["errors"]) == 2
    assert client.get("/api/staged/count").json()["count"] == 2  # still staged

    client.post("/api/staged/discard", json={"track_ids": [b]})
    _mp3(lib / "Shared" / "X" / "Al" / "01 Same.mp3")  # occupied
    res = client.post("/api/staged/apply", json={}).json()
    assert "already exists" in res["errors"][0]["error"]
    assert (lib / "Shared" / "a.mp3").exists()


@needs_ffmpeg
def test_apply_refuses_a_move_off_the_filesystem(client, lib, monkeypatch):
    src = _mp3(lib / "Shared" / "x.mp3")
    tid = _insert(src, title="T", album="Al", album_artist="A", track_number="1")
    client.post("/api/tags/reorganize", json={"track_ids": [tid]})
    monkeypatch.setattr(staging, "same_filesystem", lambda a, b: False)
    res = client.post("/api/staged/apply", json={}).json()
    assert res["applied"] == 0 and "different filesystem" in res["errors"][0]["error"]
    assert src.exists()


# ── moves + undo ─────────────────────────────────────────────────────────────

@needs_ffmpeg
def test_undo_moves_back_across_filesystems(client, lib, monkeypatch):
    """The 2026-11-01 bug: undo used Path.rename, which fails with EXDEV."""
    src = _mp3(lib / "Shared" / "orig" / "x.mp3")
    tid = _insert(src, title="T", album="Al", album_artist="A", track_number="1")
    client.post("/api/tags/reorganize", json={"track_ids": [tid]})
    cid = client.post("/api/staged/apply", json={}).json()["change_id"]

    real_rename = os.rename

    def cross_device(a, b, *args, **kw):
        if os.path.dirname(a) != os.path.dirname(b):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real_rename(a, b, *args, **kw)

    monkeypatch.setattr(os, "rename", cross_device)
    res = client.post(f"/api/library/history/{cid}/undo").json()
    assert res["errors"] == [] and res["restored"] == 1
    assert src.exists()
    assert not (lib / "Shared" / "A").exists()


@needs_ffmpeg
def test_failed_undo_is_retryable(client, lib):
    src = _mp3(lib / "Shared" / "x.mp3")
    tid = _insert(src, title="T", album="Al", album_artist="A", track_number="1")
    client.post("/api/tags/reorganize", json={"track_ids": [tid]})
    cid = client.post("/api/staged/apply", json={}).json()["change_id"]

    blocker = _mp3(src)  # something new now sits at the original path
    res = client.post(f"/api/library/history/{cid}/undo").json()
    assert res["errors"] and "already exists" in res["errors"][0]["error"]
    assert client.get("/api/library/history").json()[0]["undone"] == 0

    blocker.unlink()
    res = client.post(f"/api/library/history/{cid}/undo").json()
    assert res["errors"] == [] and src.exists()


@needs_ffmpeg
def test_undo_must_go_newest_first_per_track(client, lib):
    tid = _insert(_mp3(lib / "Shared" / "x.mp3"), title="A")
    other = _insert(_mp3(lib / "Shared" / "y.mp3"), title="Y")
    client.patch("/api/config", json={"stage_changes": False})
    first = client.patch(f"/api/tags/{tid}", json={"title": "B"})
    client.patch(f"/api/tags/{tid}", json={"title": "C"})
    client.patch(f"/api/tags/{other}", json={"title": "Z"})
    assert first.status_code == 200
    hist = client.get("/api/library/history").json()
    oldest = hist[-1]["id"]
    r = client.post(f"/api/library/history/{oldest}/undo")
    assert r.status_code == 400 and "later change first" in r.json()["detail"]
    # an unrelated track's change can be undone out of order
    assert client.post(f"/api/library/history/{hist[0]['id']}/undo").status_code == 200
    assert hist[0]["count"] == 1


# ── move_file ────────────────────────────────────────────────────────────────

def test_move_file_never_overwrites(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text("a")
    b.write_text("b")
    with pytest.raises(fileops.MoveError):
        fileops.move_file(a, b)
    assert b.read_text() == "b"


def test_move_file_case_only_rename(tmp_path):
    a = tmp_path / "song.mp3"
    a.write_text("x")
    fileops.move_file(a, tmp_path / "Song.mp3")
    assert [p.name for p in tmp_path.iterdir()] == ["Song.mp3"]


def test_root_for_picks_the_deepest(tmp_path):
    (tmp_path / "Libraries" / "Kids").mkdir(parents=True)
    roots = fileops.expand_roots([str(tmp_path), str(tmp_path / "Libraries" / "*")])
    assert fileops.root_for(tmp_path / "Libraries" / "Kids" / "a" / "b.mp3", roots) == tmp_path / "Libraries" / "Kids"
    assert fileops.root_for(tmp_path / "x.mp3", roots) == tmp_path
    assert fileops.root_for("/nowhere/x.mp3", roots) is None


def test_rename_preview_for_a_track_shows_its_root(client, lib):
    tid = _insert(lib / "Libraries" / "Music - Christmas" / "x.mp3",
                  title="T", album="Al", album_artist="A", track_number="1")
    r = client.post("/api/config/rename-preview", json={
        "template": "{album_artist}/{album}/{track_number:02d} {title}",
        "track_id": tid, "tags": {"title": "New"},
    }).json()
    assert r["ok"] and r["preview"] == "Libraries/Music - Christmas/A/Al/01 New.mp3"


# ── staging undo steps ───────────────────────────────────────────────────────

def _staged(client, tid):
    return client.get(f"/api/library/track/{tid}").json()["staged"]


def test_undo_staged_steps_newest_first(client, lib):
    a = _insert(lib / "Shared" / "a.mp3", title="A", genre="Rock", album="Al", album_artist="X", track_number="1")
    b = _insert(lib / "Shared" / "b.mp3", title="B", genre="Rock")
    client.patch(f"/api/tags/{a}", json={"genre": "Folk"})                       # step 1
    client.post("/api/tags/bulk", json={"track_ids": [a, b], "tags": {"genre": "Soundtrack"}})  # step 2
    client.post("/api/tags/reorganize", json={"track_ids": [a]})                  # step 3

    c = client.get("/api/staged/count").json()
    assert c["steps"] == 3 and c["last_step"]["summary"].startswith("Move 1 file to the layout")

    assert client.post("/api/staged/undo").json()["restored"] == 1
    assert _staged(client, a) == {"tags": {"genre": "Soundtrack"}, "new_path": None}
    client.post("/api/staged/undo")                                              # bulk
    assert _staged(client, a)["tags"] == {"genre": "Folk"}
    assert _staged(client, b) is None
    client.post("/api/staged/undo")                                              # first edit
    assert _staged(client, a) is None
    assert client.post("/api/staged/undo").status_code == 400


def test_no_op_staging_is_not_a_step(client, lib):
    a = _insert(lib / "Shared" / "a.mp3", title="A")
    client.patch(f"/api/tags/{a}", json={"title": "A"})
    assert client.get("/api/staged/count").json()["steps"] == 0


def test_discard_drops_tracks_from_steps(client, lib):
    a = _insert(lib / "Shared" / "a.mp3", title="A")
    b = _insert(lib / "Shared" / "b.mp3", title="B")
    client.patch(f"/api/tags/{a}", json={"title": "A2"})
    client.post("/api/tags/bulk", json={"track_ids": [a, b], "tags": {"genre": "G"}})
    client.post("/api/staged/discard", json={"track_ids": [a]})
    c = client.get("/api/staged/count").json()
    assert c["steps"] == 1 and c["last_step"]["count"] == 1   # step 1 emptied and gone
    client.post("/api/staged/undo")
    assert _staged(client, a) is None and _staged(client, b) is None


@needs_ffmpeg
def test_writing_clears_the_step_stack(client, lib):
    a = _insert(_mp3(lib / "Shared" / "a.mp3"), title="A")
    client.patch(f"/api/tags/{a}", json={"title": "A2"})
    client.post("/api/staged/apply", json={})
    assert client.get("/api/staged/count").json()["steps"] == 0


# ── browsing ─────────────────────────────────────────────────────────────────

def test_tag_values_and_tag_filter(client, lib):
    _insert(lib / "Shared" / "a.mp3", genre="Soundtrack")
    _insert(lib / "Shared" / "b.mp3", genre="Soundtrack")
    _insert(lib / "Shared" / "c.mp3")
    vals = client.get("/api/library/tag-values?field=genre").json()
    assert {v["value"]: v["track_count"] for v in vals} == {"": 1, "Soundtrack": 2}
    assert client.get("/api/library/tracks?tag=genre&value=Soundtrack").json()["total"] == 2
    assert client.get("/api/library/tracks?tag=genre&value=").json()["total"] == 1
    assert client.get("/api/library/tag-values?field=path").status_code == 400
    # an unknown tag is ignored, never interpolated
    assert client.get("/api/library/tracks?tag=path&value=x").json()["total"] == 3


def test_tree_reports_subfolders(client, lib):
    (lib / "Libraries" / "Music - Christmas" / "Album").mkdir()
    tree = client.get(f"/api/fs/tree?path={lib / 'Libraries'}").json()
    xmas = next(d for d in tree["dirs"] if d["name"] == "Music - Christmas")
    assert xmas["has_dirs"] is True
    inner = client.get(f"/api/fs/tree?path={lib / 'Libraries' / 'Music - Christmas'}").json()
    assert inner["dirs"][0]["has_dirs"] is False


def test_step_label_names_the_changed_fields(client, lib):
    a = _insert(lib / "Shared" / "a.mp3", title="A", genre="Rock", year="1999")
    b = _insert(lib / "Shared" / "b.mp3", title="B", genre="Rock", year="1999")
    # the editor sends every field; only genre actually changes
    client.post("/api/tags/bulk", json={"track_ids": [a, b], "tags": {"genre": "Folk", "year": "1999"}})
    assert client.get("/api/staged/count").json()["last_step"]["summary"] == "Set genre on 2 tracks"
    client.patch(f"/api/tags/{a}", json={"title": "A2", "album_artist": "X"})
    assert client.get("/api/staged/count").json()["last_step"]["summary"] == "Edited album artist, title — A"


# ── Review grouped by action ─────────────────────────────────────────────────

def test_actions_group_lines_by_step_newest_first(client, lib):
    a = _insert(lib / "Shared" / "a.mp3", title="A", genre="Rock", album="Al", album_artist="X", track_number="1")
    b = _insert(lib / "Shared" / "b.mp3", title="B", genre="Rock")
    client.post("/api/tags/bulk", json={"track_ids": [a, b], "tags": {"genre": "Folk"}})
    client.patch(f"/api/tags/{a}", json={"genre": "Jazz", "year": "2001"})
    client.post("/api/tags/reorganize", json={"track_ids": [a]})
    r = client.get("/api/staged/actions").json()
    assert [s["summary"] for s in r["steps"]] == ["Move 1 file to the layout", "Edited genre, year — A", "Set genre on 2 tracks"]
    org, edit, bulk = r["steps"]
    assert [l["kind"] for l in org["lines"]] == ["path"] and org["lines"][0]["new"].endswith("/X/Al/01 A.mp3")
    assert {(l["field"], l["old"], l["new"]) for l in edit["lines"]} == {("genre", "Folk", "Jazz"), ("year", None, "2001")}
    assert {(l["name"], l["old"], l["new"]) for l in bulk["lines"]} == {("A", "Rock", "Folk"), ("B", "Rock", "Folk")}
    assert r["other"] == [] and r["count"] == 2


def test_actions_track_discards_and_undo(client, lib):
    a = _insert(lib / "Shared" / "a.mp3", title="A")
    b = _insert(lib / "Shared" / "b.mp3", title="B")
    client.post("/api/tags/bulk", json={"track_ids": [a, b], "tags": {"genre": "G"}})
    client.post("/api/staged/discard", json={"track_ids": [a]})
    s = client.get("/api/staged/actions").json()["steps"]
    assert len(s) == 1 and [l["name"] for l in s[0]["lines"]] == ["B"]
    client.post("/api/staged/undo")
    assert client.get("/api/staged/actions").json() == {"count": 0, "steps": [], "other": []}


def test_actions_show_folder_moves_and_untracked_changes(client, lib):
    (lib / "Shared" / "A").mkdir()
    client.post("/api/fs/move", json={"src": str(lib / "Shared" / "A"), "dst": str(lib / "Shared" / "B")})
    line = client.get("/api/staged/actions").json()["steps"][0]["lines"][0]
    assert line["kind"] == "folder" and line["old"] is None and line["new"].endswith("/Shared/B")
    # a staged entry with no step (e.g. a move left over from a failed write)
    t = _insert(lib / "Shared" / "c.mp3", title="C")
    from core.database import db
    with db() as conn:
        conn.execute("INSERT INTO staged (track_id, tags, new_path, staged_at) VALUES (?, '{}', ?, 1)",
                     (t, str(lib / "Shared" / "d.mp3")))
    other = client.get("/api/staged/actions").json()["other"]
    assert [(l["kind"], l["name"]) for l in other] == [("path", "C")]


def test_steps_from_before_details_still_list_and_undo(client, lib):
    a = _insert(lib / "Shared" / "a.mp3", title="A")
    client.patch(f"/api/tags/{a}", json={"title": "B"})
    from core.database import db
    with db() as conn:
        conn.execute("UPDATE staged_steps SET after = NULL")
    s = client.get("/api/staged/actions").json()["steps"][0]
    assert s["details"] is False and s["lines"] == [] and s["count"] == 1
    client.post("/api/staged/undo")
    assert client.get("/api/staged/count").json()["count"] == 0


def test_migration_adds_after_to_an_existing_steps_table(tmp_path, monkeypatch):
    import sqlite3
    from core.database import init_db
    monkeypatch.setattr(settings, "config_dir", tmp_path)
    con = sqlite3.connect(tmp_path / "library.db")
    con.execute("CREATE TABLE staged_steps (id INTEGER PRIMARY KEY, ts REAL, summary TEXT, data TEXT)")
    con.execute("INSERT INTO staged_steps (ts, summary, data) VALUES (1, 'old', '{}')")
    con.commit(); con.close()
    init_db()
    con = sqlite3.connect(tmp_path / "library.db")
    assert "after" in {r[1] for r in con.execute("PRAGMA table_info(staged_steps)")}
    assert con.execute("SELECT summary, after FROM staged_steps").fetchall() == [("old", None)]


# ── files must exist: write and undo check the disk, not just the DB ─────────

@needs_ffmpeg
def test_write_refuses_everything_when_a_file_is_missing(client, lib):
    here = _insert(_mp3(lib / "Shared" / "here.mp3", title="Old"), title="Old")
    gone = _insert(lib / "Shared" / "gone.mp3", title="Gone")
    client.patch(f"/api/tags/{here}", json={"title": "New"})
    client.patch(f"/api/tags/{gone}", json={"title": "New"})
    res = client.post("/api/staged/apply", json={}).json()
    assert res["applied"] == 0 and res["missing"] == 1
    assert res["errors"] == [{"id": gone, "name": "Gone", "error": "file missing"}]
    assert read_tags(str(lib / "Shared" / "here.mp3"))["title"] == "Old"   # nothing written
    assert client.get("/api/staged/count").json()["count"] == 2              # all still staged


@needs_ffmpeg
def test_undo_with_the_file_gone_stays_not_undone(client, lib):
    src = _mp3(lib / "Shared" / "x.mp3")
    tid = _insert(src, title="T", album="Al", album_artist="A", track_number="1")
    client.post("/api/tags/reorganize", json={"track_ids": [tid]})
    cid = client.post("/api/staged/apply", json={}).json()["change_id"]
    moved = lib / "Shared" / "A" / "Al" / "01 T.mp3"
    moved.unlink()   # deleted behind tggr's back

    res = client.post(f"/api/library/history/{cid}/undo").json()
    assert res["restored"] == 0 and res["errors"][0]["error"] == f"file missing: {moved}"
    assert client.get(f"/api/library/track/{tid}").json()["path"] == str(moved)   # row untouched
    assert client.get("/api/library/history").json()[0]["undone"] == 0


# ── library layouts ──────────────────────────────────────────────────────────

def _layout(client, lib, template="{album_artist_the}/{album} ({year})/{track_number:02d} {title}"):
    """Check Shared against a layout: its own override of the standard one."""
    r = client.patch("/api/config", json={"layout_libraries": [str(lib / "Shared")],
                                          "library_templates": {str(lib / "Shared"): template}})
    assert r.status_code == 200
    return r


def test_not_in_layout_lists_misfiled_tracks_with_their_layout_path(client, lib):
    _layout(client, lib)
    good = _insert(lib / "Shared" / "Pogues, The" / "Rum (1985)" / "01 Sally.mp3",
                   title="Sally", album="Rum", album_artist="The Pogues", year="1985", track_number="1")
    bad = _insert(lib / "Shared" / "The Pogues" / "Rum" / "Sally 2.mp3",
                  title="Sally 2", album="Rum", album_artist="The Pogues", year="1985", track_number="2")
    xmas = _insert(lib / "Libraries" / "Music - Christmas" / "anywhere.mp3", title="X")   # no layout: not checked
    assert client.get("/api/library/issues").json()["not_in_layout"]["tracks"] == 1
    tracks = client.get("/api/library/tracks", params={"issue": "not_in_layout"}).json()["tracks"]
    assert [t["id"] for t in tracks] == [bad]
    assert tracks[0]["layout_path"] == str(lib / "Shared" / "Pogues, The" / "Rum (1985)" / "02 Sally 2.mp3")
    by = {t["id"]: t["layout_path"] for t in client.get("/api/library/tracks").json()["tracks"]}
    assert by[good] is None and by[xmas] is None


def test_multi_disc_layout_counts_the_discs_in_the_folder(client, lib):
    _layout(client, lib, "{album}/{multi_disc}-{track_number:02d} {title}")
    two = lib / "Shared" / "Set"
    d1 = _insert(two / "a.mp3", title="A", album="Set", track_number="1", disc_number="1")
    d2 = _insert(two / "b.mp3", title="B", album="Set", track_number="1", disc_number="2")
    one = _insert(lib / "Shared" / "Single" / "c.mp3", title="C", album="Single", track_number="1", disc_number="1")
    cd2 = _insert(lib / "Shared" / "Split" / "d.mp3", title="D", album="Split", track_number="1", disc_number="2")
    by = {t["id"]: t["layout_path"] for t in client.get("/api/library/tracks").json()["tracks"]}
    assert by[d1] == str(lib / "Shared" / "Set" / "1-01 A.mp3")
    assert by[d2] == str(lib / "Shared" / "Set" / "2-01 B.mp3")
    assert by[one] == str(lib / "Shared" / "Single" / "01 C.mp3")
    assert by[cd2] == str(lib / "Shared" / "Split" / "01 D.mp3")      # alone in its folder


@needs_ffmpeg
def test_moving_cd2_beside_cd1_counts_the_discs_where_it_lands(client, lib):
    _layout(client, lib, "{album}/{multi_disc}-{track_number:02d} {title}")
    home = lib / "Shared" / "Set"
    cd1 = _mp3(home / "1-06 Song.mp3")
    _insert(cd1, title="Song", album="Set", track_number="6", disc_number="1")
    src = _mp3(lib / "Shared" / "loose" / "Song.mp3")                     # CD 2, alone in its folder
    tid = _insert(src, title="Song", album="Set", track_number="6", disc_number="2")
    res = client.post("/api/tags/reorganize", json={"track_ids": [tid], "preview": True}).json()
    assert res["errors"] == []
    assert [m["to"] for m in res["moves"]] == [str(home / "2-06 Song.mp3")]


def _clash(lib):
    """Song.mp3 already filed; a loose copy whose layout path is the same file."""
    _layout_only = lib / "Shared" / "Set"
    there = _mp3(_layout_only / "06 Song.mp3")
    there_id = _insert(there, title="Song", album="Set", track_number="6", disc_number="1")
    src = _mp3(lib / "Shared" / "loose" / "Song.mp3")
    tid = _insert(src, title="Song", album="Set", track_number="6", disc_number="1")
    return there, there_id, src, tid


@needs_ffmpeg
@pytest.mark.parametrize("on_clash", ["leave", "replace", "remove"])
def test_a_file_already_at_the_destination(client, lib, on_clash):
    _layout(client, lib, "{album}/{track_number:02d} {title}")
    client.patch("/api/config", json={"stage_changes": False})
    there, there_id, src, tid = _clash(lib)
    pre = client.post("/api/tags/reorganize", json={"track_ids": [tid], "preview": True}).json()
    assert pre["moves"] == [] and pre["errors"] == []
    assert [(c["id"], c["to"]) for c in pre["clashes"]] == [(tid, str(there))]
    res = client.post("/api/tags/reorganize", json={"track_ids": [tid], "on_clash": on_clash}).json()
    ids = {t["id"] for t in client.get("/api/library/tracks").json()["tracks"]}
    if on_clash == "leave":
        assert res["errors"][0]["error"] == "destination already exists"
        assert src.exists() and there.exists() and ids == {there_id, tid}
    elif on_clash == "replace":
        assert res["moved"] == 1 and res["trashed"] == 1
        assert not src.exists() and there.exists() and ids == {tid}     # ours took its place
    else:
        assert res["trashed"] == 1 and res["moved"] == 0
        assert not src.exists() and there.exists() and ids == {there_id}
    if on_clash != "leave":                                # the trashed file comes back with undo
        gone = there if on_clash == "replace" else src
        trashed = next(c for c in client.get("/api/library/history").json() if c["kind"] == "delete_files")
        if on_clash == "replace":                          # ours has to move out of the way first
            moved = next(c for c in client.get("/api/library/history").json() if c["id"] != trashed["id"]
                         and c["kind"] != "delete_files")
            client.post(f"/api/library/history/{moved['id']}/undo")
        client.post(f"/api/library/history/{trashed['id']}/undo")
        assert gone.exists()


@needs_ffmpeg
def test_remove_left_overs_clears_a_folder_left_with_no_tracks(client, lib):
    _layout(client, lib, "{album}/{track_number:02d} {title}")
    client.patch("/api/config", json={"stage_changes": False})
    there, there_id, src, tid = _clash(lib)
    (src.parent / "Song.lrc").write_text("[00:01]la")
    (src.parent / "cover.jpg").write_bytes(b"jpg")
    res = client.post("/api/tags/reorganize", json={"track_ids": [tid], "on_clash": "remove"}).json()
    assert res["trashed"] == 3
    assert not src.parent.exists()                                    # folder gone with its .lrc and cover
    cid = next(c for c in client.get("/api/library/history").json() if c["kind"] == "delete_files")["id"]
    client.post(f"/api/library/history/{cid}/undo")
    assert src.exists() and (src.parent / "Song.lrc").exists() and (src.parent / "cover.jpg").exists()


def test_layouts_are_listed_per_library_and_validated(client, lib):
    _layout(client, lib, "{album}/{title}")
    libs = {l["name"]: (l["layout"], l["template"]) for l in client.get("/api/config/libraries").json()}
    assert libs == {"Shared": (True, "{album}/{title}"), "Music - Christmas": (False, "")}
    r = client.patch("/api/config", json={"library_templates": {str(lib / "Shared"): "{nope}"}})
    assert r.status_code == 400 and "Shared" in r.json()["detail"]
    assert client.get("/api/config").json()["library_templates"] == {str(lib / "Shared"): "{album}/{title}"}


@needs_ffmpeg
def test_refile_stages_the_move_to_the_layout(client, lib):
    _layout(client, lib)
    src = _mp3(lib / "Shared" / "loose.mp3")
    tid = _insert(src, title="Sally", album="Rum", album_artist="The Pogues", year="1985", track_number="1")
    res = client.post("/api/tags/reorganize", json={"track_ids": [tid]}).json()
    assert res["planned"] == 1 and res["staged"] is True
    dest = lib / "Shared" / "Pogues, The" / "Rum (1985)" / "01 Sally.mp3"
    assert client.get("/api/staged").json()["tracks"][0]["new_path"] == str(dest)
    assert src.exists()                                   # nothing moves until written
    client.post("/api/staged/apply", json={})
    assert dest.exists()
    assert client.get("/api/library/issues").json()["not_in_layout"]["tracks"] == 0


@needs_ffmpeg
def test_rename_on_save_follows_the_library_layout(client, lib):
    _layout(client, lib, "{artist_the}/{title}")
    tid = _insert(_mp3(lib / "Shared" / "x.mp3"), title="T", artist="The Band")
    client.patch("/api/config", json={"rename_on_save": True})
    client.patch(f"/api/tags/{tid}", json={"title": "U"})
    assert client.get(f"/api/library/track/{tid}").json()["staged"]["new_path"] == str(lib / "Shared" / "Band, The" / "U.mp3")


def test_checked_library_uses_the_standard_layout_unless_overridden(client, lib):
    xmas = lib / "Libraries" / "Music - Christmas"
    client.patch("/api/config", json={"rename_template": "{album}/{title}",
                                      "layout_libraries": [str(xmas)]})
    tid = _insert(xmas / "loose.mp3", title="T", album="A")
    shared = _insert(lib / "Shared" / "loose.mp3", title="S", album="A")   # unchecked
    tracks = client.get("/api/library/tracks", params={"issue": "not_in_layout"}).json()["tracks"]
    assert [t["id"] for t in tracks] == [tid] and tracks[0]["layout_path"] == str(xmas / "A" / "T.mp3")

    client.patch("/api/config", json={"library_templates": {str(xmas): "{title}"}})
    assert client.get(f"/api/library/track/{tid}").json()["path"] == str(xmas / "loose.mp3")
    tracks = client.get("/api/library/tracks", params={"issue": "not_in_layout"}).json()["tracks"]
    assert tracks[0]["layout_path"] == str(xmas / "T.mp3")

    # an override on an unchecked library isn't compared
    client.patch("/api/config", json={"library_templates": {str(lib / "Shared"): "{title}"}})
    assert client.get("/api/library/issues").json()["not_in_layout"]["tracks"] == 1
    assert shared


def test_the_old_default_layout_follows_the_new_one(client):
    from api.config import _OLD_DEFAULT_TEMPLATE
    assert client.get("/api/config").json()["rename_template"] == "{album_artist_the}/{album_the}/{track_number:02d} {title}"
    client.patch("/api/config", json={"rename_template": _OLD_DEFAULT_TEMPLATE})
    assert client.get("/api/config").json()["rename_template"].startswith("{album_artist_the}/{album_the}/")
    client.patch("/api/config", json={"rename_template": "{album}/{title}"})        # a real choice stays
    assert client.get("/api/config").json()["rename_template"] == "{album}/{title}"


def test_group_layout_beats_library_and_standard(client, lib):
    shared = lib / "Shared"
    client.patch("/api/config", json={"rename_template": "{album}/{title}", "layout_libraries": [str(shared)],
                                      "library_templates": {str(shared): "{artist}/{title}"},
                                      "groups": [{"name": "Cast album", "layout": "Cast/{album}/{title}"},
                                                 {"name": "Live", "layout": "Live/{title}"},
                                                 {"name": "Favourites"}]})
    a = _insert(shared / "loose1.mp3", title="T", artist="X", album="A")
    b = _insert(shared / "loose2.mp3", title="U", artist="X", album="A")
    c = _insert(shared / "loose3.mp3", title="V", artist="X", album="A")
    for tid, g in ((a, "cast-album"), (a, "favourites"), (c, "cast-album"), (c, "live")):
        client.post("/api/groups/members", json={"track_ids": [tid], "group_id": g})
    by = {t["id"]: t["layout_path"] for t in client.get("/api/library/tracks", params={"issue": "not_in_layout"}).json()["tracks"]}
    assert by == {a: str(shared / "Cast" / "A" / "T.mp3"), b: str(shared / "X" / "U.mp3")}   # c: no layout
    clash = client.get("/api/library/tracks", params={"issue": "group_layout_conflict"}).json()["tracks"]
    assert [t["id"] for t in clash] == [c]
    r = client.post("/api/tags/reorganize", json={"track_ids": [c]}).json()
    assert "different layouts: Cast album, Live" in r["errors"][0]["error"]
    bad = {"name": "Live", "layout": "{nope}"}
    r = client.patch("/api/config", json={"groups": [bad]})
    assert r.status_code == 400 and "group Live" in r.json()["detail"]


@needs_ffmpeg
def test_cover_art_left_in_an_emptied_folder_follows_or_goes_to_trash(client, lib):
    old = lib / "Shared" / "old"
    src = _mp3(old / "x.mp3")
    (old / "cover.jpg").write_bytes(b"c")
    tid = _insert(src, title="T", album="Al", album_artist="A", track_number="1")
    client.post("/api/tags/reorganize", json={"track_ids": [tid]})
    cid = client.post("/api/staged/apply", json={}).json()["change_id"]
    new = lib / "Shared" / "A" / "Al"
    assert (new / "cover.jpg").read_bytes() == b"c" and not old.exists()   # followed; folder pruned

    res = client.post(f"/api/library/history/{cid}/undo").json()
    assert res["errors"] == [] and (old / "cover.jpg").exists() and src.exists()
    assert not (lib / "Shared" / "A").exists()

    (new).mkdir(parents=True)
    (new / "cover.jpg").write_bytes(b"theirs")                            # the destination has its own
    client.post("/api/tags/reorganize", json={"track_ids": [tid]})
    client.post("/api/staged/apply", json={})
    assert (new / "cover.jpg").read_bytes() == b"theirs" and not old.exists()
    assert [p.name.endswith("_cover.jpg") for p in __import__("core.trash", fromlist=["x"]).trash_dir().iterdir()] == [True]




@needs_ffmpeg
def test_cover_art_left_in_an_emptied_folder_follows_or_goes_to_trash(client, lib):
    old = lib / "Shared" / "old"
    src = _mp3(old / "x.mp3")
    (old / "cover.jpg").write_bytes(b"c")
    tid = _insert(src, title="T", album="Al", album_artist="A", track_number="1")
    client.post("/api/tags/reorganize", json={"track_ids": [tid]})
    cid = client.post("/api/staged/apply", json={}).json()["change_id"]
    new = lib / "Shared" / "A" / "Al"
    assert (new / "cover.jpg").read_bytes() == b"c" and not old.exists()   # followed; folder pruned

    res = client.post(f"/api/library/history/{cid}/undo").json()
    assert res["errors"] == [] and (old / "cover.jpg").exists() and src.exists()
    assert not (lib / "Shared" / "A").exists()

    new.mkdir(parents=True)
    (new / "cover.jpg").write_bytes(b"theirs")                            # the destination has its own
    client.post("/api/tags/reorganize", json={"track_ids": [tid]})
    client.post("/api/staged/apply", json={})
    assert (new / "cover.jpg").read_bytes() == b"theirs" and not old.exists()
    assert [p.name.endswith("_cover.jpg") for p in __import__("core.trash", fromlist=["x"]).trash_dir().iterdir()] == [True]


@needs_ffmpeg
def test_a_whole_album_brings_everything_and_the_old_folder_goes(client, lib):
    old = lib / "Shared" / "old"
    src = _mp3(old / "x.mp3")
    (old / "cover.jpg").write_bytes(b"c")
    (old / "rip.log").write_text("eac")
    (old / "x.lrc").write_text("[00:01]la")
    (old / "Scans").mkdir(); (old / "Scans" / "back.png").write_bytes(b"b")
    tid = _insert(src, title="T", album="Al", album_artist="A", track_number="1")
    pv = client.post("/api/tags/reorganize", json={"track_ids": [tid], "preview": True}).json()
    f = pv["folders"][0]
    assert f["whole"] and f["bring"] and f["files"] == 4
    client.post("/api/tags/reorganize", json={"track_ids": [tid]})
    res = client.post("/api/staged/apply", json={}).json()
    new = lib / "Shared" / "A" / "Al"
    assert (new / "cover.jpg").exists() and (new / "rip.log").exists() and (new / "Scans" / "back.png").exists()
    assert (new / "01 T.lrc").read_text() == "[00:01]la"          # sidecar renamed with its track
    assert not old.exists()
    client.post(f"/api/library/history/{res['change_id']}/undo")
    assert (old / "rip.log").exists() and (old / "Scans" / "back.png").exists() and (old / "x.lrc").exists()


@needs_ffmpeg
def test_extras_left_when_turned_off_or_partial(client, lib):
    old = lib / "Shared" / "old"
    a = _insert(_mp3(old / "a.mp3"), title="A", album="Al", album_artist="X", track_number="1")
    b = _insert(_mp3(old / "b.mp3"), title="B", album="Al", album_artist="X", track_number="2")
    (old / "rip.log").write_text("eac")
    pv = client.post("/api/tags/reorganize", json={"track_ids": [a], "preview": True}).json()
    assert pv["folders"][0]["whole"] is False and pv["folders"][0]["bring"] is False
    client.post("/api/tags/reorganize", json={"track_ids": [a, b], "extras": {str(old): False}})
    client.post("/api/staged/apply", json={})
    assert (old / "rip.log").exists() and (lib / "Shared" / "X" / "Al" / "02 B.mp3").exists()


@needs_ffmpeg
def test_disc_folders_bring_the_parents_files(client, lib):
    album = lib / "Shared" / "in" / "Box"
    a = _insert(_mp3(album / "CD1" / "a.mp3"), title="A", album="Box", album_artist="X", track_number="1", disc_number="1")
    b = _insert(_mp3(album / "CD2" / "b.mp3"), title="B", album="Box", album_artist="X", track_number="1", disc_number="2")
    (album / "booklet.pdf").write_bytes(b"p")
    client.post("/api/tags/reorganize", json={"track_ids": [a, b]})
    client.post("/api/staged/apply", json={})
    assert (lib / "Shared" / "X" / "Box" / "booklet.pdf").exists() and not album.exists()


def test_find_replace_regex_captures_and_preview(client, lib):
    a = _insert(lib / "Shared" / "a.mp3", title="Track 01 - Intro")
    b = _insert(lib / "Shared" / "b.mp3", title="Track 02 - Overture")
    c = _insert(lib / "Shared" / "c.mp3", title="Finale")
    body = {"track_ids": [a, b, c], "field": "title", "find": r"^Track (\d+) - (.+)$", "replace": "$2 ($1)",
            "regex": True}
    prev = client.post("/api/tags/find-replace", json={**body, "preview": True}).json()
    assert prev["changed"] == 2 and [x["after"] for x in prev["changes"]] == ["Intro (01)", "Overture (02)"]
    assert client.get(f"/api/library/track/{a}").json()["staged"] is None            # preview stages nothing
    client.post("/api/tags/find-replace", json=body)
    assert client.get(f"/api/library/track/{b}").json()["staged"]["tags"]["title"] == "Overture (02)"
    bad = client.post("/api/tags/find-replace", json={**body, "find": "(", "preview": True})
    assert bad.status_code == 400


def test_find_replace_plain_is_literal_and_case_option(client, lib):
    a = _insert(lib / "Shared" / "a.mp3", artist="the beatles")
    req = {"track_ids": [a], "field": "artist", "find": "The", "replace": "$1."}
    assert client.post("/api/tags/find-replace", json={**req, "preview": True}).json()["changed"] == 0
    after = client.post("/api/tags/find-replace", json={**req, "case_sensitive": False, "preview": True}).json()
    assert after["changes"][0]["after"] == "$1. beatles"


@needs_ffmpeg
def test_background_write_reports_progress(client, lib):
    import time
    ids = [_insert(_mp3(lib / "Shared" / f"{n}.mp3", title="Old"), title="Old") for n in "abc"]
    for tid in ids:
        client.patch(f"/api/tags/{tid}", json={"title": "New"})
    wid = client.post("/api/staged/apply/start", json={}).json()["id"]
    for _ in range(100):
        w = client.get(f"/api/staged/apply/{wid}").json()
        if w["result"] or w["error"]:
            break
        time.sleep(0.05)
    assert w["error"] is None and w["result"]["applied"] == 3
    assert w["done"] == w["total"] == 3
    assert read_tags(str(lib / "Shared" / "b.mp3"))["title"] == "New"
    assert client.get("/api/staged/apply/nope").status_code == 404


@needs_ffmpeg
def test_deleting_a_whole_album_can_take_its_files_and_folder(client, lib):
    old = lib / "Shared" / "A" / "Al"
    a = _insert(_mp3(old / "a.mp3"), title="A")
    b = _insert(_mp3(old / "b.mp3"), title="B")
    (old / "cover.jpg").write_bytes(b"c")
    (old / "Scans").mkdir(); (old / "Scans" / "back.png").write_bytes(b"b")
    pv = client.post("/api/library/delete-files", json={"track_ids": [a, b], "preview": True}).json()
    f = pv["folders"][0]
    assert f["whole"] and f["files_on"] and f["folder_on"] and f["files"] == 2
    part = client.post("/api/library/delete-files", json={"track_ids": [a], "preview": True}).json()
    assert part["folders"][0]["whole"] is False and part["folders"][0]["files_on"] is False

    res = client.post("/api/library/delete-files", json={"track_ids": [a, b], "folders": {
        str(old): {"files": True, "folder": True}}}).json()
    assert res == {"deleted": 2, "other_files": 2, "folders_removed": 1}
    assert not old.exists() and not (lib / "Shared" / "A").exists() and (lib / "Shared").is_dir()
    cid = client.get("/api/library/history").json()[0]["id"]
    client.post(f"/api/library/history/{cid}/undo")
    assert (old / "a.mp3").exists() and (old / "cover.jpg").exists() and (old / "Scans" / "back.png").exists()


@needs_ffmpeg
def test_deleting_without_folder_options_leaves_the_rest(client, lib):
    old = lib / "Shared" / "Al"
    a = _insert(_mp3(old / "a.mp3"), title="A")
    (old / "rip.log").write_text("eac")
    assert client.post("/api/library/delete-files", json=[a]).json()["deleted"] == 1
    assert (old / "rip.log").exists()


@needs_ffmpeg
def test_an_album_staged_in_two_batches_still_brings_its_files(client, lib):
    """Tarzan, 2026-11-18: the first batch looked partial; the folder's files stayed behind."""
    old = lib / "Shared" / "old"
    a = _insert(_mp3(old / "a.mp3"), title="A", album="Al", album_artist="X", track_number="1")
    b = _insert(_mp3(old / "b.mp3"), title="B", album="Al", album_artist="X", track_number="2")
    (old / "info.nfo").write_text("n")
    client.post("/api/tags/reorganize", json={"track_ids": [a]})
    client.post("/api/tags/reorganize", json={"track_ids": [b]})
    client.post("/api/staged/apply", json={})
    assert (lib / "Shared" / "X" / "Al" / "info.nfo").exists() and not old.exists()


@needs_ffmpeg
def test_empty_folders_listed_top_most_deleted_and_undone(client, lib):
    keep = lib / "Shared" / "Real" / "Album"
    _mp3(keep / "01.mp3")
    left = lib / "Shared" / "Gone"
    (left / "Album" / "Scans").mkdir(parents=True)
    (left / "Album" / "cover.jpg").write_bytes(b"c")
    (left / "Album" / "Scans" / "b.png").write_bytes(b"b")
    bare = lib / "Shared" / "Bare"
    bare.mkdir()
    (keep / "Scans").mkdir(); (keep / "Scans" / "x.png").write_bytes(b"x")   # part of the album: not listed
    found = client.post("/api/library/empty-folders", json={}).json()["folders"]
    got = {f["dir"]: f for f in found}
    assert set(got) == {str(left), str(bare)}                   # top-most only; Real has audio
    assert got[str(left)]["count"] == 2 and "Album/cover.jpg" in got[str(left)]["files"]
    assert got[str(bare)]["count"] == 0

    res = client.post("/api/library/empty-folders", json={"delete": [str(left), str(bare)]}).json()
    assert res["deleted"] == 2 and not left.exists() and not bare.exists() and keep.exists()
    cid = client.get("/api/library/history").json()[0]["id"]
    client.post(f"/api/library/history/{cid}/undo")
    assert (left / "Album" / "Scans" / "b.png").exists() and bare.is_dir()


def test_empty_folders_refuses_one_that_has_audio_now(client, lib):
    d = lib / "Shared" / "Late"
    d.mkdir()
    (d / "x.flac").write_bytes(b"f")
    res = client.post("/api/library/empty-folders", json={"delete": [str(d)]}).json()
    assert res["deleted"] == 0 and "audio" in res["errors"][0]["error"] and d.exists()


def test_wav_and_m4p_count_as_audio(client, lib):
    d = lib / "Shared" / "Lossless"
    d.mkdir()
    (d / "01.wav").write_bytes(b"w")
    (lib / "Shared" / "Old").mkdir()
    (lib / "Shared" / "Old" / "song.m4p").write_bytes(b"p")
    found = {f["dir"] for f in client.post("/api/library/empty-folders", json={}).json()["folders"]}
    assert str(d) not in found and str(lib / "Shared" / "Old") not in found
    res = client.post("/api/library/empty-folders", json={"delete": [str(d)]}).json()
    assert res["deleted"] == 0 and (d / "01.wav").exists()


@needs_ffmpeg
def test_deleting_tracks_never_trashes_other_audio(client, lib):
    old = lib / "Shared" / "Al"
    a = _insert(_mp3(old / "a.mp3"), title="A")
    (old / "a.wav").write_bytes(b"w")
    (old / "cover.jpg").write_bytes(b"c")
    pv = client.post("/api/library/delete-files", json={"track_ids": [a], "preview": True}).json()
    assert [i["name"] for i in pv["folders"][0]["items"]] == ["cover.jpg"]


@needs_ffmpeg
def test_convert_wav_to_flac_scans_it_and_undo_puts_it_back(client, lib):
    import subprocess, time
    from tests.conftest import FFMPEG
    d = lib / "Shared" / "Wavs"
    d.mkdir()
    wav = d / "01 Song.wav"
    subprocess.run([FFMPEG, "-f", "lavfi", "-i", "sine=f=440:d=2", "-metadata", "title=Song",
                    "-metadata", "encoded_by=Pro Tools", "-y", str(wav)],
                   check=True, capture_output=True)
    (d / "02 Locked.m4p").write_bytes(b"drm")
    found = client.post("/api/library/convert", json={}).json()["folders"]
    files = {f["name"]: f for f in found[0]["files"]}
    assert files["01 Song.wav"]["to"] == "01 Song.flac" and files["02 Locked.m4p"]["protected"]
    job = client.post("/api/library/convert", json={"paths": [str(wav)]}).json()["job_id"]
    for _ in range(100):
        st = client.get(f"/api/jobs/{job}").json()
        if st["status"] not in ("pending", "running"):
            break
        time.sleep(0.1)
    assert st["status"] == "done" and st["changed"] == 1
    flac = d / "01 Song.flac"
    assert flac.exists() and not wav.exists()
    tracks = client.get("/api/library/tracks").json()["tracks"]
    assert [t["title"] for t in tracks if t["path"] == str(flac)] == ["Song"]   # tags carried, scanned in
    from mutagen.flac import FLAC
    assert "encoded_by" not in {k.lower() for k in FLAC(str(flac)).keys()}       # recording metadata dropped
    cid = client.get("/api/library/history").json()[0]["id"]
    client.post(f"/api/library/history/{cid}/undo")
    assert wav.exists() and not flac.exists()
    assert not [t for t in client.get("/api/library/tracks").json()["tracks"] if t["path"] == str(flac)]


@needs_ffmpeg
def test_convert_wma_to_mp3_and_refuse_protected(client, lib):
    import subprocess
    from core import convert
    from tests.conftest import FFMPEG
    d = lib / "Shared" / "Old"
    d.mkdir()
    wma = d / "a.wma"
    subprocess.run([FFMPEG, "-f", "lavfi", "-i", "sine=f=440:d=2", "-c:a", "wmav2", "-y", str(wma)],
                   check=True, capture_output=True)
    new, trashed = convert.convert_one(str(wma))
    assert new.endswith("a.mp3") and Path(new).exists() and Path(trashed).exists() and not wma.exists()
    (d / "b.m4p").write_bytes(b"x")
    with pytest.raises(convert.ConvertError, match="protected"):
        convert.convert_one(str(d / "b.m4p"))


def test_undo_runs_in_the_background_one_at_a_time(client, lib, monkeypatch):
    import threading, time
    import api.library as libapi
    gate = threading.Event()
    real = libapi.undo_change
    def slow(conn, cid):
        gate.wait(5)
        return {"restored": 0, "kind": "tag_edit", "errors": []}
    monkeypatch.setattr(libapi, "undo_change", slow)
    r = client.post("/api/library/history/1/undo?background=1")
    assert r.status_code == 200 and r.json()["started"] is True
    st = client.get("/api/library/history/undo-status").json()
    assert st["running"] is True and st["change_id"] == 1
    assert client.post("/api/library/history/1/undo").status_code == 409, "another undo meanwhile is refused"
    assert client.post("/api/staged/undo").status_code == 409
    r = client.post("/api/staged/apply/start", json={"track_ids": [1]})
    assert r.status_code == 409 and "undo is still running" in r.json()["detail"], "no other change meanwhile"
    assert client.get("/api/library/history").status_code == 200, "reading goes on"
    gate.set()
    for _ in range(50):
        st = client.get("/api/library/history/undo-status").json()
        if not st["running"]:
            break
        time.sleep(0.05)
    assert st["running"] is False and st["result"]["kind"] == "tag_edit" and st["error"] is None
    monkeypatch.setattr(libapi, "undo_change", real)


def test_an_undo_waits_for_a_running_write_or_scan(client, lib, monkeypatch):
    import api.staged as st
    st._writes.clear()
    st._writes["x"] = {"done": 0, "total": 5, "current": "", "result": None, "error": None}
    r = client.post("/api/library/history/1/undo?background=1")
    assert r.status_code == 409 and "a write" in r.json()["detail"]
    st._writes.clear()
    from core.tasks import create_scan_job
    create_scan_job(None)
    r = client.post("/api/library/history/1/undo?background=1")
    assert r.status_code == 409 and "scan" in r.json()["detail"]


@needs_ffmpeg
def test_the_folder_cover_is_noted_where_it_moves_and_back(client, lib):
    from core import covers
    from core.database import get_conn

    def noted():
        c = get_conn()
        try:
            return {r[0]: r[1] for r in c.execute("SELECT directory, name FROM folder_covers")}
        finally:
            c.close()

    old = lib / "Shared" / "old"
    src = _mp3(old / "x.mp3")
    (old / "cover.jpg").write_bytes(b"c")
    tid = _insert(src, title="T", album="Al", album_artist="A", track_number="1")
    c = get_conn(); covers.record_folder(c, str(old), "cover.jpg"); c.commit(); c.close()
    client.post("/api/tags/reorganize", json={"track_ids": [tid]})
    cid = client.post("/api/staged/apply", json={}).json()["change_id"]
    new = lib / "Shared" / "A" / "Al"
    assert noted() == {str(new): "cover.jpg"}          # moved with it; the old row is gone

    client.post(f"/api/library/history/{cid}/undo")
    assert noted() == {str(old): "cover.jpg"}


def test_reconcile_drops_gone_folders_and_notes_missed_covers(lib):
    from core import covers
    from core.database import get_conn

    d = lib / "Shared" / "B" / "Al"
    _insert(_mp3(d / "x.mp3"), title="T")
    (d / "Front.jpg").write_bytes(b"f")
    c = get_conn()
    covers.record_folder(c, str(lib / "Shared" / "gone"), "cover.jpg", b"x")
    c.commit()
    covers.reconcile_folders(c)
    assert {r[0]: r[1] for r in c.execute("SELECT directory, name FROM folder_covers")} == {str(d): "Front.jpg"}
    c.close()
