"""Workflows (core/workflows.py): schedule, validation, and a whole ingest run."""
import asyncio
import datetime
import subprocess

import pytest

from core import workflows as wf
from core.config import settings
from core.database import db
from core.tagger import read_tags
from tests.conftest import FFMPEG

needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="ffmpeg not available")


# ── schedule ─────────────────────────────────────────────────────────────────

def test_last_and_next_due():
    sched = {"time": "01:00", "days": [0, 2]}             # Mon, Wed
    wed_noon = datetime.datetime(2026, 12, 2, 12, 0)     # a Wednesday
    assert wf.last_due(sched, wed_noon) == datetime.datetime(2026, 12, 2, 1, 0)
    assert wf.next_due(sched, wed_noon) == datetime.datetime(2026, 12, 7, 1, 0)   # next Monday
    tue = datetime.datetime(2026, 12, 1, 23, 0)
    assert wf.last_due(sched, tue) == datetime.datetime(2026, 11, 30, 1, 0)
    assert wf.last_due(None, tue) is None and wf.next_due(None, tue) is None


def test_scheduler_runs_once_when_due(temp_db, monkeypatch):
    started = []
    monkeypatch.setattr(wf, "start", lambda w, trigger="manual", **k: started.append((w["id"], trigger)))
    with db() as conn:
        wid = conn.execute("INSERT INTO workflows (name, enabled, schedule, steps, last_due, created_at)"
                           " VALUES ('x', 1, ?, '[]', ?, 0)",
                           ('{"time": "01:00", "days": [0,1,2,3,4,5,6]}',
                            datetime.datetime(2026, 12, 1, 1, 0).timestamp())).lastrowid
    asyncio.run(wf._tick(datetime.datetime(2026, 12, 2, 1, 0, 20)))
    asyncio.run(wf._tick(datetime.datetime(2026, 12, 2, 1, 0, 50)))
    assert started == [(wid, "schedule")]
    # Missed by more than the grace period (tggr was down): recorded, not run.
    asyncio.run(wf._tick(datetime.datetime(2026, 12, 3, 9, 0)))
    assert started == [(wid, "schedule")]


def test_album_key_joins_disc_folders():
    assert wf.album_key("/in/Album/CD2", "/in") == "/in/Album"
    assert wf.album_key("/in/Album/Disc 1", "/in") == "/in/Album"
    assert wf.album_key("/in/Album", "/in") == "/in/Album"


# ── a whole run ──────────────────────────────────────────────────────────────

def _mp3(path, **tags):
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = [a for k, v in tags.items() for a in ("-metadata", f"{k}={v}")]
    subprocess.run([FFMPEG, "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "0.3",
                    "-c:a", "libmp3lame", *meta, "-y", str(path)], check=True, capture_output=True)
    return path


def _release(rid, album, artist, titles, rg):
    return {"mb_album_id": rid, "album": album, "album_artist": artist, "mb_album_artist_id": None,
            "date": "1999-05-01", "barcode": None, "original_year": "1999", "year": "1999",
            "country": "US", "rg_id": rg, "tag_list": [], "genre": "Rock", "discs": 1,
            "tracks": [{"key": f"1-{i}", "disc": 1, "position": i, "number": str(i), "title": t,
                        "artist": artist, "mb_artist_id": None, "mb_track_id": f"rec-{rid}-{i}",
                        "mb_release_track_id": f"trk-{rid}-{i}", "duration": 0.3, "composer": None}
                       for i, t in enumerate(titles, 1)]}


A_ID, B_ID = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
RELEASES = {
    A_ID: _release(A_ID, "Good Album", "Moon Band", ["One", "Two", "Three"], "rg-a"),
    # Album B's only candidate has two more tracks than the folder: staged for review.
    B_ID: _release(B_ID, "Long Album", "Other", ["Alpha", "Beta", "Gamma", "Delta", "Epsilon"], "rg-b"),
}


@pytest.fixture()
def ingest(client, tmp_path, monkeypatch):
    music = tmp_path / "music"
    (music / "Shared").mkdir(parents=True)
    monkeypatch.setattr(settings, "music_dir", music)
    client.patch("/api/config", json={
        "library_roots": [str(music / "Shared")],
        "rename_template": "{album_artist}/{album}/{track_number:02d} {title}",
    })
    inbox = music / "Ingest"
    for i, t in enumerate(["One", "Two", "Three"], 1):
        _mp3(inbox / "good" / f"0{i} {t}.mp3", title=t, artist="Moon Band", album="Good Album", track=str(i))
    for i, t in enumerate(["Alpha", "Beta", "Gamma"], 1):
        _mp3(inbox / "long" / f"0{i} {t}.mp3", title=t, artist="Other", album="Long Album", track=str(i))
    _mp3(inbox / "nothing" / "01 x.mp3", title="x", artist="Nobody", album="Unknown Thing", track="1")

    from api import lookup

    async def fake_search(req):
        with db() as conn:
            album = conn.execute(f"SELECT album FROM tracks WHERE id = {req.track_ids[0]}").fetchone()[0]
        ids = {"Good Album": [A_ID], "Long Album": [B_ID]}.get(album, [])
        return {"candidates": [{"mb_album_id": i} for i in ids]}
    monkeypatch.setattr(lookup, "_album_search", fake_search)
    from core.providers import musicbrainz as mbp
    monkeypatch.setattr(mbp, "get_release", lambda rid: RELEASES.get(rid))
    monkeypatch.setattr(mbp, "release_genre", lambda rel: rel.get("genre"))
    from core import lyricsgroups
    monkeypatch.setattr(lyricsgroups, "look_up", lambda t, g, prefer="synced":
                        {"status": "synced", "lyrics": f"[00:00.00] {t['title']}", "query": None})
    sent = []
    monkeypatch.setattr(wf, "send", lambda urls, title, body: (sent.append((title, body, urls)), (1, None))[1])
    return {"music": music, "inbox": inbox, "sent": sent}


def _workflow(client, ingest, steps=None, **notify):
    steps = steps or [
        {"type": "scan", "folder": str(ingest["inbox"]), "settle_minutes": 0},
        {"type": "match"}, {"type": "lyrics"},
        {"type": "move", "library": str(ingest["music"] / "Shared")},
        {"type": "notify", "when": "always", "urls": "json://wf.example/hook", **notify}]
    r = client.post("/api/workflows", json={"name": "Ingest", "schedule": {"time": "01:00", "days": [0, 1, 2, 3, 4, 5, 6]},
                                            "steps": steps})
    assert r.status_code == 200, r.text
    return r.json()


def _run(w, **kw):
    async def go():
        rid = wf.start(w, "manual", **kw)
        await asyncio.gather(*wf._TASKS)
        return rid
    return wf.get_run(asyncio.run(go()))


@needs_ffmpeg
def test_ingest_run(client, ingest):
    w = _workflow(client, ingest)
    run = _run(w)
    assert run["status"] == "done", run
    by = {a["album"]: a for a in run["albums"]}
    assert by["Good Album"]["outcome"] == "filed"
    assert by["Long Album"]["outcome"] == "review"
    assert "it has 5 tracks, you have 3" in by["Long Album"]["reasons"]
    assert by["Unknown Thing"]["outcome"] == "no_match"

    # Filed: tags, lyrics and the move written, in one History entry.
    dest = ingest["music"] / "Shared" / "Moon Band" / "Good Album"
    files = sorted(p.name for p in dest.iterdir())
    assert files == ["01 One.mp3", "02 Two.mp3", "03 Three.mp3"]
    tags = read_tags(str(dest / "02 Two.mp3"))
    assert tags["album"] == "Good Album" and tags["year"] == "1999" and tags["mb_album_id"] == A_ID
    assert tags["lyrics"].endswith("Two")
    assert not (ingest["inbox"] / "good").exists()
    hist = client.get("/api/library/history").json()
    assert [h["summary"] for h in hist if "Workflow" in h["summary"]] == ["Workflow “Ingest”: 1 album"]
    assert run["change_id"]

    # Review: staged, not written; the files stay where they are.
    assert read_tags(str(ingest["inbox"] / "long" / "01 Alpha.mp3"))["album"] == "Long Album"
    assert client.get("/api/staged/count").json()["count"] == 3

    # The report went out.
    title, body, urls = ingest["sent"][0]
    assert urls == "json://wf.example/hook"
    assert "1 filed" in title and "1 to review" in title and "1 no match" in title
    assert "Good Album" in body

    # The next run leaves the handled folders alone.
    again = _run(w)
    assert again["albums"] == [] and again["counts"] == {"seen": 2}
    assert len(ingest["sent"]) == 2


@needs_ffmpeg
def test_dry_run_changes_nothing(client, ingest):
    w = _workflow(client, ingest)
    run = _run(w, dry_run=True)
    by = {a["album"]: a for a in run["albums"]}
    assert by["Good Album"]["outcome"] == "filed"
    assert by["Good Album"]["dest"] == str(ingest["music"] / "Shared" / "Moon Band" / "Good Album")
    assert (ingest["inbox"] / "good" / "01 One.mp3").exists()
    assert client.get("/api/staged/count").json()["count"] == 0
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM workflow_seen").fetchone()[0] == 0
    assert "dry run" in ingest["sent"][0][0]


@needs_ffmpeg
def test_destination_taken_holds_the_move(client, ingest):
    taken = _mp3(ingest["music"] / "Shared" / "Moon Band" / "Good Album" / "02 Two.mp3", title="Two")
    w = _workflow(client, ingest)
    run = _run(w)
    good = next(a for a in run["albums"] if a["album"] == "Good Album")
    assert good["outcome"] == "held"
    assert any("already in" in r for r in good["reasons"])
    # Tags written in place; nothing overwritten.
    assert read_tags(str(ingest["inbox"] / "good" / "02 Two.mp3"))["mb_album_id"] == A_ID
    assert read_tags(str(taken)).get("mb_album_id") in (None, "")


def test_validation(client, tmp_path, monkeypatch):
    music = tmp_path / "music"
    (music / "In").mkdir(parents=True)
    monkeypatch.setattr(settings, "music_dir", music)
    post = lambda steps, **kw: client.post("/api/workflows", json={"name": "x", "steps": steps, **kw})
    scan = {"type": "scan", "folder": str(music / "In")}
    bad = post([{"type": "scan", "folder": "/etc"}])
    assert bad.status_code == 400 and "music directory" in bad.json()["detail"]
    bad = post([scan, {"type": "match", "stage_at": 0.99, "apply_at": 0.95}])
    assert bad.status_code == 400 and "at least Stage at" in bad.json()["detail"]
    bad = post([scan], schedule={"time": "25:00", "days": [1]})
    assert bad.status_code == 400
    bad = post([{"type": "match"}])
    assert bad.status_code == 400 and "starts with Scan" in bad.json()["detail"]
    bad = post([scan, {"type": "notify"}, {"type": "lyrics"}])
    assert bad.status_code == 400 and "has to come before" in bad.json()["detail"]
    bad = post([scan, {"type": "move", "library": ""}, {"type": "move_folder", "folder": str(music / "Done")}])
    assert bad.status_code == 400 and "Only one Move step" in bad.json()["detail"]
    bad = post([scan, {"type": "move_folder", "folder": str(music / "In" / "done")}])
    assert bad.status_code == 400 and "not inside the scanned folder" in bad.json()["detail"]
    bad = post([scan, {"type": "set_tags", "tags": [{"field": "path", "value": "x"}]}])
    assert bad.status_code == 400 and "can't set path" in bad.json()["detail"]
    bad = post([scan, {"type": "move_folder", "folder": str(music / "Done")},
                {"type": "set_tags", "tags": [{"field": "genre", "value": "x"}]}])
    assert bad.status_code == 400 and "before the move" in bad.json()["detail"]
    bad = post([scan, {"type": "frobnicate"}])
    assert bad.status_code == 400 and "no such action" in bad.json()["detail"]
    ok = post([scan, {"type": "filter", "formats": ["flac", "nope"]}])
    assert ok.status_code == 200 and ok.json()["schedule"] is None
    assert ok.json()["steps"][1] == {"type": "filter", "min_tracks": 0, "formats": ["flac"], "require_tags": [],
                                     "skip_in_library": False}


def test_old_workflows_keep_the_steps_that_were_on():
    old = [{"type": "scan", "folder": "/m/In", "settle_minutes": 5},
           {"type": "match", "stage_at": 0.9, "apply_at": 0.98, "margin": 0.02, "tries": 6, "original_year": True},
           {"type": "lyrics", "enabled": False, "prefer": "synced"},
           {"type": "move", "enabled": True, "library": "/m/Shared"},
           {"type": "notify", "enabled": True, "when": "always", "urls": ""}]
    assert [s["type"] for s in wf.upgrade(old)] == ["scan", "match", "move", "notify"]
    assert all("enabled" not in s for s in wf.upgrade(old))


def test_notify_test_needs_a_target(client):
    r = client.post("/api/workflows/notify/test", json={})
    assert r.status_code == 400 and "No notification targets" in r.json()["detail"]


def test_notify_targets_are_per_workflow_and_hidden(client, tmp_path, monkeypatch):
    music = tmp_path / "music"
    (music / "In").mkdir(parents=True)
    monkeypatch.setattr(settings, "music_dir", music)
    client.patch("/api/config", json={"notify_urls": "json://default.example/x"})
    steps = [{"type": "scan", "folder": str(music / "In")},
             {"type": "notify", "when": "always", "urls": "json://own.example/secret"}]
    w = client.post("/api/workflows", json={"name": "x", "steps": steps}).json()
    note = next(s for s in w["steps"] if s["type"] == "notify")
    assert note["urls_set"] is True and "urls" not in note            # never sent back
    assert "secret" not in client.get("/api/workflows").text
    assert wf.targets(wf.get(w["id"])) == "json://own.example/secret"
    # Saving without urls keeps them; "" removes them and the default applies.
    steps[1] = {"type": "notify", "when": "changes"}
    client.put(f"/api/workflows/{w['id']}", json={"name": "x", "steps": steps})
    assert wf.targets(wf.get(w["id"])) == "json://own.example/secret"
    steps[1]["urls"] = ""
    w = client.put(f"/api/workflows/{w['id']}", json={"name": "x", "steps": steps}).json()
    assert next(s for s in w["steps"] if s["type"] == "notify")["urls_set"] is False
    assert wf.targets(wf.get(w["id"])) == "json://default.example/x"


@needs_ffmpeg
def test_chosen_steps_filter_set_tags_move_folder_cleanup(client, ingest):
    done = ingest["music"] / "Done"
    done.mkdir()
    (ingest["inbox"] / "good" / "notes.txt").write_text("x")
    (ingest["inbox"] / "old rip" / "Scans").mkdir(parents=True)       # no audio left in it
    (ingest["inbox"] / "old rip" / "Scans" / "back.jpg").write_bytes(b"x")
    steps = [{"type": "scan", "folder": str(ingest["inbox"]), "settle_minutes": 0},
             {"type": "filter", "min_tracks": 2},
             {"type": "set_tags", "tags": [{"field": "genre", "value": "Ingested"},
                                           {"field": "artist", "value": "Nope"}], "only_empty": True},
             {"type": "move_folder", "folder": str(done)},
             {"type": "cleanup"}]
    w = _workflow(client, ingest, steps=steps)
    run = _run(w)
    assert run["status"] == "done", run
    by = {a["album"]: a for a in run["albums"]}
    assert by["Unknown Thing"]["outcome"] == "skipped"
    assert "1 tracks (at least 2)" in by["Unknown Thing"]["reasons"][0]
    assert by["Good Album"]["outcome"] == by["Long Album"]["outcome"] == "filed"
    # Folder moved as it is (names kept), genre set where empty, artist left alone.
    t = read_tags(str(done / "good" / "01 One.mp3"))
    assert t["genre"] == "Ingested" and t["artist"] == "Moon Band"
    assert (done / "long" / "03 Gamma.mp3").exists()
    # The emptied folders went to the trash; the skipped album stayed.
    assert not (ingest["inbox"] / "good").exists() and not (ingest["inbox"] / "long").exists()
    assert (done / "good" / "notes.txt").exists()                     # moved with its album
    assert not (ingest["inbox"] / "old rip").exists()
    assert (ingest["inbox"] / "nothing" / "01 x.mp3").exists()
    assert any("emptied folder" in n for n in run["notes"])
    assert not ingest["sent"]                 # no notify step: no report


@needs_ffmpeg
def test_nothing_to_change_is_unchanged(client, ingest):
    steps = [{"type": "scan", "folder": str(ingest["inbox"]), "settle_minutes": 0},
             {"type": "set_tags", "tags": [{"field": "artist", "value": "X"}], "only_empty": True}]
    run = _run(_workflow(client, ingest, steps=steps))
    assert {a["outcome"] for a in run["albums"]} == {"unchanged"} and not run["change_id"]


def test_catalog_lists_every_action(client):
    acts = client.get("/api/workflows").json()["actions"]
    assert [a["type"] for a in acts][:2] == ["scan", "filter"]
    assert {a["type"] for a in acts} == set(wf.ACTIONS)
    assert all("fields" in a and "phase" in a for a in acts)


@needs_ffmpeg
def test_cover_art_for_matched_albums(client, ingest, monkeypatch):
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), "red").save(buf, "JPEG")
    from api import lookup
    asked = []
    monkeypatch.setattr(lookup, "_fetch_caa", lambda rid, size=1200: (asked.append(rid), ("image/jpeg", buf.getvalue()))[1])
    steps = [{"type": "scan", "folder": str(ingest["inbox"]), "settle_minutes": 0},
             {"type": "match"}, {"type": "move", "library": str(ingest["music"] / "Shared")},
             {"type": "covers", "where": "both"}]
    run = _run(_workflow(client, ingest, steps=steps))
    good = next(a for a in run["albums"] if a["album"] == "Good Album")
    assert good["outcome"] == "filed" and good["cover"] == "folder + embedded"
    assert asked == [A_ID]                       # only the album that went through
    dest = ingest["music"] / "Shared" / "Moon Band" / "Good Album"
    assert (dest / "cover.jpg").exists()
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM tracks WHERE directory = ? AND has_cover = 1",
                            (str(dest),)).fetchone()[0] == 3


def _gen(client):
    return client.get("/api/home/generation").json()


@needs_ffmpeg
def test_generation_follows_scan_staging_and_runs(client, ingest):
    """An open page polls /api/home/generation: it moves on a scan, a staged
    change, a write and a run finishing, and says which run finished last."""
    g0 = _gen(client)
    assert g0["staged"] == 0 and g0["last_run"] is None and g0["running"] is None
    w = _workflow(client, ingest)
    run = _run(w)
    g1 = _gen(client)
    assert g1["gen"] > g0["gen"]
    assert g1["staged"] == 3                                   # the review album's tracks
    assert g1["last_run"]["id"] == run["id"] and g1["last_run"]["counts"]["review"] == 1
    assert g1["last_run"]["name"] == "Ingest"
    # Nothing changed: the same generation.
    assert _gen(client)["gen"] == g1["gen"]
    # Discarding staged changes counts.
    client.post("/api/staged/discard", json={})
    g2 = _gen(client)
    assert g2["gen"] > g1["gen"] and g2["staged"] == 0
    # A scan that adds a track counts.
    _mp3(ingest["music"] / "Shared" / "New" / "01 n.mp3", title="n", artist="N", album="New", track="1")
    from core.scanner import scan_library
    scan_library(music_dirs=[str(ingest["music"])])
    assert _gen(client)["gen"] > g2["gen"]


def test_generation_ignores_run_progress(temp_db):
    from core import database
    with db() as conn:
        conn.execute("INSERT INTO workflow_runs (id, name, trigger, status, started_at) VALUES ('r', 'x', 'manual',"
                     " 'running', 0)")
        g = database.generation(conn)
        conn.execute("UPDATE workflow_runs SET done = 5, phase = 'matching' WHERE id = 'r'")
        assert database.generation(conn) == g
        conn.execute("UPDATE workflow_runs SET status = 'done' WHERE id = 'r'")
        assert database.generation(conn) == g + 1


@needs_ffmpeg
def test_run_report_and_review_ids(client, ingest):
    """The report (GET /runs/{id}) has every album with its outcome, reasons,
    release and the track ids Review filters to; the email links to it."""
    client.patch("/api/config", json={"public_url": "https://tggr.example.com/"})
    w = _workflow(client, ingest)
    run = _run(w)
    r = client.get(f"/api/workflows/runs/{run['id']}").json()
    by = {a["album"]: a for a in r["albums"]}
    assert set(by) == {"Good Album", "Long Album", "Unknown Thing"}
    rev = by["Long Album"]
    assert rev["outcome"] == "review" and rev["reasons"] and rev["release"]["id"] == B_ID
    assert rev["changes"] > 0 and len(rev["ids"]) == 3
    staged = {t["id"] for t in client.get("/api/staged").json()["tracks"]}
    assert set(rev["ids"]) == staged
    assert by["Good Album"]["dest"] and by["Good Album"]["quality"] >= 0.98
    title, body, _ = ingest["sent"][0]
    assert f"Report: https://tggr.example.com/#run={run['id']}" in body
    assert "to review: Other — Long Album" in body and "no match: Nobody — Unknown Thing" in body
    assert client.get("/api/workflows/runs/nope").status_code == 404


def test_enabled_toggle(client, tmp_path, monkeypatch):
    music = tmp_path / "music"
    (music / "In").mkdir(parents=True)
    monkeypatch.setattr(settings, "music_dir", music)
    w = client.post("/api/workflows", json={"name": "x", "schedule": {"time": "01:00", "days": [0, 1, 2, 3, 4, 5, 6]},
                                            "steps": [{"type": "scan", "folder": str(music / "In")}]}).json()
    g = _gen(client)["gen"]
    r = client.put(f"/api/workflows/{w['id']}/enabled", json={"enabled": False})
    assert r.status_code == 200 and r.json()["enabled"] is False and r.json()["next_run"] is None
    assert wf.get(w["id"])["steps"] == w["steps"] and wf.get(w["id"])["schedule"] == w["schedule"]
    assert _gen(client)["gen"] > g
    # On again: a due time already past doesn't fire, the next one does.
    with db() as conn:
        conn.execute("UPDATE workflows SET last_due = NULL WHERE id = ?", (w["id"],))
    on = client.put(f"/api/workflows/{w['id']}/enabled", json={"enabled": True}).json()
    assert on["enabled"] is True and on["next_run"]
    due = wf.last_due(w["schedule"], datetime.datetime.now())
    assert wf.get(w["id"])["last_due"] == due.timestamp()
    assert client.put("/api/workflows/999/enabled", json={"enabled": True}).status_code == 404


def test_send_rejects_an_unescaped_at_in_the_password():
    n, err = wf.send("mailtos://me:p@ss@example.com", "t", "b")
    assert n == 1 and "%40" in err and "p@ss" not in err


def test_follow_changes_is_off_by_default(client):
    assert client.get("/api/config").json()["follow_changes"] is False
    assert client.patch("/api/config", json={"follow_changes": True}).json()["follow_changes"] is True
