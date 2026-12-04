"""
Workflows (Settings → Workflows): a saved list of steps, run on a schedule
(days + a time) or by hand, with a report of what happened to each album.

v1 has one shape, an ingest: its steps are always these, in this order, each
with its own settings (stored as a list so later versions can reorder them):

  scan    scan a folder; each album folder (Disc/CD subfolders joined) is one
          album. Folders changed in the last settle_minutes are left for the
          next run (still copying), and folders a run already handled are
          skipped until their files change.
  match   MusicBrainz, like Match albums: the album's candidates scored track
          by track. Its tags are staged at stage_at or better; at apply_at or
          better -- with every track paired, the same track count, and no
          close runner-up from a different album -- the album goes on through
          the steps below and is written. Staged-only albums wait in Review.
  lyrics  LRCLIB for the matched tracks (after the tags, so the lookup asks
          with the right artist and title).
  move    to a library, where its layout puts each file.
  notify  a report through Apprise: the workflow's own targets, else the
          default targets (Settings → Workflows → Notifications).

Everything for the albums that go through is staged first and written in one
go at the end, so the whole run is one History entry (one undo). A dry run
does the lookups and reports what would happen, changing nothing.
"""
from __future__ import annotations

import asyncio
import datetime
import hashlib
import json
import logging
import os
import re
import time
import uuid
from pathlib import Path

from core.database import db

logger = logging.getLogger("tggr.workflows")

STEP_TYPES = ("scan", "match", "lyrics", "move", "notify")
DEFAULT_STEPS = [
    {"type": "scan", "folder": "", "settle_minutes": 15},
    {"type": "match", "stage_at": 0.95, "apply_at": 0.98, "margin": 0.02, "tries": 6, "original_year": True},
    {"type": "lyrics", "enabled": True, "prefer": "synced"},
    {"type": "move", "enabled": True, "library": ""},
    {"type": "notify", "enabled": True, "when": "always", "urls": ""},   # urls: sealed, never sent out
]
GRACE = 3 * 3600          # a scheduled run missed (tggr down) still runs this long after
TICK = 30                 # scheduler wake-up, seconds
SCAN_WAIT = 30 * 60       # how long to wait for another scan to finish
KEEP = ("genre", "composer")   # filled only where empty, as Match albums does
DISC_DIR = re.compile(r"^(cd|disc|disk)\s*\d+$", re.I)

# Outcomes per album, best to worst.
FILED, TAGGED, REVIEW, NO_MATCH, HELD, ERROR, WAITING = (
    "filed", "tagged", "review", "no_match", "held", "error", "waiting")

_RUN: dict = {"id": None, "cancel": False}
_TASKS: set = set()       # keep running tasks referenced


class WorkflowError(ValueError):
    pass


# ─── Definitions ────────────────────────────────────────────────────────────

def _step(steps: list[dict], kind: str) -> dict:
    return next(s for s in steps if s["type"] == kind)


def check(name: str, schedule: dict | None, steps: list[dict]) -> tuple[dict | None, list[dict]]:
    """Validate and normalise a workflow; raise WorkflowError saying what's wrong."""
    if not (name or "").strip():
        raise WorkflowError("Give the workflow a name")
    if schedule is not None:
        t = str(schedule.get("time") or "")
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t):
            raise WorkflowError("Schedule time: HH:MM, 24-hour")
        days = sorted({int(d) for d in schedule.get("days") or [] if 0 <= int(d) <= 6})
        if not days:
            raise WorkflowError("Schedule: pick at least one day, or run it by hand only")
        schedule = {"time": t, "days": days}
    by_type = {s.get("type"): s for s in steps}
    out = []
    for default in DEFAULT_STEPS:
        s = {**default, **by_type.get(default["type"], {})}
        s = {k: s[k] for k in default}           # only known settings
        out.append(s)
    scan, match, lyrics, move, notify = (_step(out, k) for k in STEP_TYPES)
    folder = os.path.normpath(str(scan["folder"]).strip()) if str(scan["folder"]).strip() else ""
    if not folder:
        raise WorkflowError("Pick the folder to scan")
    from api.jobs import _under_music_dir
    if not _under_music_dir(folder):
        raise WorkflowError("The folder to scan must be inside a music directory (Settings → Libraries)")
    scan["folder"] = folder
    scan["settle_minutes"] = max(0, min(24 * 60, int(scan["settle_minutes"])))
    stage_at, apply_at = float(match["stage_at"]), float(match["apply_at"])
    if not 0.5 <= stage_at <= 1 or not 0.5 <= apply_at <= 1:
        raise WorkflowError("Match thresholds: 50% to 100%")
    if apply_at < stage_at:
        raise WorkflowError("Write at must be at least Stage at")
    match.update(stage_at=round(stage_at, 3), apply_at=round(apply_at, 3),
                 margin=round(max(0.0, min(0.5, float(match["margin"]))), 3),
                 tries=max(1, min(20, int(match["tries"]))), original_year=bool(match["original_year"]))
    lyrics["enabled"] = bool(lyrics["enabled"])
    if lyrics["prefer"] not in ("synced", "plain"):
        raise WorkflowError("Lyrics: prefer synced or plain")
    move["enabled"] = bool(move["enabled"])
    if move["enabled"]:
        from api.config import get_library_roots
        lib = os.path.normpath(str(move["library"]).strip()) if str(move["library"]).strip() else ""
        if lib not in {str(r) for r in get_library_roots()}:
            raise WorkflowError("Move to: pick a library")
        move["library"] = lib
    notify["enabled"] = bool(notify["enabled"])
    if notify["when"] not in ("always", "changes", "problems"):
        raise WorkflowError("Notify: always, changes or problems")
    notify["urls"] = str(notify.get("urls") or "")
    return schedule, out


def public(w: dict | None) -> dict | None:
    """A workflow as the API shows it: its notification URLs only as set or not."""
    if w is None:
        return None
    steps = []
    for s in w["steps"]:
        if s["type"] == "notify":
            s = {k: v for k, v in s.items() if k != "urls"} | {"urls_set": bool(s.get("urls"))}
        steps.append(s)
    return {**w, "steps": steps}


def _row(r) -> dict:
    d = dict(r)
    d["enabled"] = bool(d["enabled"])
    d["schedule"] = json.loads(d["schedule"]) if d["schedule"] else None
    d["steps"] = json.loads(d["steps"])
    return d


def list_all() -> list[dict]:
    with db() as conn:
        rows = [public(_row(r)) for r in conn.execute("SELECT * FROM workflows ORDER BY name COLLATE NOCASE")]
        for w in rows:
            last = conn.execute("SELECT id, status, started_at, finished_at, counts, dry_run, trigger FROM workflow_runs"
                                " WHERE workflow_id = ? ORDER BY started_at DESC LIMIT 1", (w["id"],)).fetchone()
            w["last_run"] = {**dict(last), "counts": json.loads(last["counts"] or "{}")} if last else None
            nxt = next_due(w["schedule"], datetime.datetime.now()) if w["enabled"] else None
            w["next_run"] = nxt.timestamp() if nxt else None
    return rows


def get(wid: int) -> dict | None:
    with db() as conn:
        r = conn.execute("SELECT * FROM workflows WHERE id = ?", (wid,)).fetchone()
    return _row(r) if r else None


def save(wid: int | None, name: str, enabled: bool, schedule: dict | None, steps: list[dict]) -> dict:
    """Save a workflow. Its notify step's urls: absent/None keeps the saved ones,
    "" removes them, anything else replaces them (stored sealed, core/secrets.py)."""
    from core import secrets
    sent = next((s for s in steps if s.get("type") == "notify"), {})
    old = get(wid) if wid is not None else None
    keep = next((s.get("urls", "") for s in (old or {}).get("steps", []) if s["type"] == "notify"), "")
    urls = keep if sent.get("urls") is None else secrets.seal(str(sent["urls"]).strip())
    steps = [{**s, "urls": ""} if s.get("type") == "notify" else s for s in steps]
    schedule, steps = check(name, schedule, steps)
    _step(steps, "notify")["urls"] = urls
    # Due times already past don't fire on save: the first run is the next one.
    due = last_due(schedule, datetime.datetime.now())
    stamp = due.timestamp() if due else None
    with db() as conn:
        if wid is None:
            wid = conn.execute("INSERT INTO workflows (name, enabled, schedule, steps, last_due, created_at)"
                               " VALUES (?, ?, ?, ?, ?, ?)",
                               (name.strip(), int(enabled), json.dumps(schedule) if schedule else None,
                                json.dumps(steps), stamp, time.time())).lastrowid
        else:
            n = conn.execute("UPDATE workflows SET name = ?, enabled = ?, schedule = ?, steps = ?, last_due = ?"
                             " WHERE id = ?", (name.strip(), int(enabled), json.dumps(schedule) if schedule else None,
                                               json.dumps(steps), stamp, wid)).rowcount
            if not n:
                raise WorkflowError("No such workflow")
    return public(get(wid))


def delete(wid: int) -> bool:
    with db() as conn:
        conn.execute("DELETE FROM workflow_seen WHERE workflow_id = ?", (wid,))
        return conn.execute("DELETE FROM workflows WHERE id = ?", (wid,)).rowcount > 0


def forget_seen(wid: int) -> int:
    """Let the next run look at every album folder again."""
    with db() as conn:
        return conn.execute("DELETE FROM workflow_seen WHERE workflow_id = ?", (wid,)).rowcount


# ─── Schedule ───────────────────────────────────────────────────────────────

def _at(day: datetime.date, hhmm: str) -> datetime.datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    return datetime.datetime.combine(day, datetime.time(h, m))


def last_due(schedule: dict | None, now: datetime.datetime) -> datetime.datetime | None:
    """The latest scheduled time at or before now (local time), within a week."""
    if not schedule:
        return None
    for back in range(0, 8):
        day = (now - datetime.timedelta(days=back)).date()
        t = _at(day, schedule["time"])
        if day.weekday() in schedule["days"] and t <= now:
            return t
    return None


def next_due(schedule: dict | None, now: datetime.datetime) -> datetime.datetime | None:
    if not schedule:
        return None
    for ahead in range(0, 8):
        day = (now + datetime.timedelta(days=ahead)).date()
        t = _at(day, schedule["time"])
        if day.weekday() in schedule["days"] and t > now:
            return t
    return None


async def scheduler_loop() -> None:
    """Start each enabled workflow's run when it falls due (one run at a time)."""
    while True:
        await asyncio.sleep(TICK)
        try:
            await _tick(datetime.datetime.now())
        except Exception:  # noqa: BLE001 -- keep the loop alive
            logger.exception("workflow scheduler")


async def _tick(now: datetime.datetime) -> None:
    with db() as conn:
        rows = [_row(r) for r in conn.execute("SELECT * FROM workflows WHERE enabled = 1 AND schedule IS NOT NULL")]
    for w in rows:
        due = last_due(w["schedule"], now)
        if not due or (w["last_due"] is not None and due.timestamp() <= w["last_due"]):
            continue
        if _RUN["id"]:
            continue          # another run is going: try again next tick
        with db() as conn:
            conn.execute("UPDATE workflows SET last_due = ? WHERE id = ?", (due.timestamp(), w["id"]))
        if (now - due).total_seconds() > GRACE:
            logger.info("workflow %s: skipped the run due %s (more than %d h late)", w["name"], due, GRACE // 3600)
            continue
        start(w, trigger="schedule")


# ─── Runs ───────────────────────────────────────────────────────────────────

def running() -> str | None:
    return _RUN["id"]


def start(w: dict, trigger: str = "manual", dry_run: bool = False, retry_seen: bool = False) -> str:
    """Start a run in the background; returns its id."""
    if _RUN["id"]:
        raise WorkflowError("A workflow is already running")
    from api.library import _UNDO
    if _UNDO["running"]:
        raise WorkflowError("An undo is running: try again when it finishes")
    run_id = uuid.uuid4().hex[:12]
    with db() as conn:
        conn.execute("INSERT INTO workflow_runs (id, workflow_id, name, trigger, dry_run, status, phase, started_at)"
                     " VALUES (?, ?, ?, ?, ?, 'running', 'starting', ?)",
                     (run_id, w["id"], w["name"], trigger, int(dry_run), time.time()))
    _RUN.update(id=run_id, cancel=False)
    task = asyncio.get_running_loop().create_task(_execute(run_id, w, dry_run, retry_seen))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return run_id


def cancel(run_id: str) -> bool:
    if _RUN["id"] != run_id:
        return False
    _RUN["cancel"] = True
    return True


def mark_interrupted() -> int:
    """At startup: runs left 'running' belong to a process that died."""
    with db() as conn:
        return conn.execute("UPDATE workflow_runs SET status = 'interrupted', phase = NULL, finished_at = ?"
                            " WHERE status = 'running'", (time.time(),)).rowcount


def _runrow(r) -> dict:
    d = dict(r)
    for k in ("counts", "albums", "notes"):
        d[k] = json.loads(d[k]) if d[k] else ({} if k == "counts" else [])
    d["dry_run"] = bool(d["dry_run"])
    return d


def runs(wid: int | None = None, limit: int = 20) -> list[dict]:
    q = "SELECT id, workflow_id, name, trigger, dry_run, status, phase, done, total, started_at, finished_at," \
        " counts, NULL AS albums, notes, change_id, error FROM workflow_runs"
    args: list = []
    if wid is not None:
        q += " WHERE workflow_id = ?"
        args.append(wid)
    with db() as conn:
        return [_runrow(r) for r in conn.execute(q + " ORDER BY started_at DESC LIMIT ?", (*args, limit))]


def get_run(run_id: str) -> dict | None:
    with db() as conn:
        r = conn.execute("SELECT * FROM workflow_runs WHERE id = ?", (run_id,)).fetchone()
    return _runrow(r) if r else None


def _update(run_id: str, **kw) -> None:
    for k in ("counts", "albums", "notes"):
        if k in kw:
            kw[k] = json.dumps(kw[k])
    with db() as conn:
        conn.execute(f"UPDATE workflow_runs SET {', '.join(f'{k} = ?' for k in kw)} WHERE id = ?",
                     (*kw.values(), run_id))


class Cancelled(Exception):
    pass


async def _execute(run_id: str, w: dict, dry_run: bool, retry_seen: bool) -> None:
    run = Run(run_id, w, dry_run, retry_seen)
    try:
        await run.go()
        status = "cancelled" if run.cancelled else "done"
        _update(run_id, status=status, phase=None, finished_at=time.time(), counts=run.counts(),
                albums=run.albums, notes=run.notes, change_id=run.change_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception("workflow run %s failed", run_id)
        run.notes.append(f"Stopped: {exc}")
        _update(run_id, status="error", phase=None, finished_at=time.time(), error=str(exc),
                counts=run.counts(), albums=run.albums, notes=run.notes, change_id=run.change_id)
    finally:
        _RUN.update(id=None, cancel=False)
    try:
        await asyncio.to_thread(notify_run, get_run(run_id), w)
    except Exception:  # noqa: BLE001
        logger.exception("workflow run %s: notification failed", run_id)


def album_key(directory: str, folder: str) -> str:
    """The album folder a track's folder belongs to: Disc 1/CD2 subfolders join their parent."""
    p = Path(directory)
    if p != Path(folder) and DISC_DIR.match(p.name):
        return str(p.parent)
    return directory


def _signature(paths: list[str]) -> tuple[str, float]:
    """A hash of the album's files (path, size, mtime), and the newest mtime."""
    h = hashlib.sha1()
    newest = 0.0
    for p in sorted(paths):
        try:
            st = os.stat(p)
        except OSError:
            continue
        h.update(f"{p}\0{st.st_size}\0{int(st.st_mtime)}\n".encode())
        newest = max(newest, st.st_mtime)
    return h.hexdigest(), newest


class Run:
    def __init__(self, run_id: str, w: dict, dry_run: bool, retry_seen: bool):
        self.id, self.w, self.dry, self.retry = run_id, w, dry_run, retry_seen
        self.steps = {s["type"]: s for s in w["steps"]}
        self.albums: list[dict] = []
        self.notes: list[str] = []
        self.change_id: int | None = None
        self.cancelled = False
        self.skipped_seen = 0

    def counts(self) -> dict:
        c: dict = {}
        for a in self.albums:
            c[a["outcome"]] = c.get(a["outcome"], 0) + 1
        if self.skipped_seen:
            c["seen"] = self.skipped_seen
        return c

    def phase(self, name: str, done: int = 0, total: int = 0) -> None:
        if _RUN["cancel"]:
            self.cancelled = True
            raise Cancelled()
        _update(self.id, phase=name, done=done, total=total, albums=self.albums)

    async def go(self) -> None:
        try:
            found = await self.scan()
            await self.match(found)
            going = [a for a in self.albums if a["outcome"] == FILED]
            if going and self.steps["lyrics"]["enabled"]:
                await self.lyrics(going)
            if going and self.steps["move"]["enabled"]:
                await asyncio.to_thread(self.move, going)
            if not self.dry:
                await asyncio.to_thread(self.write)
                await asyncio.to_thread(self.remember)
        except Cancelled:
            self.notes.append("Cancelled: nothing was written. What was staged stays in Review.")

    # 1. scan ---------------------------------------------------------------
    async def scan(self) -> list[dict]:
        from core.tasks import active_scan, create_scan_job, get_job, run_scan_job
        folder = self.steps["scan"]["folder"]
        if not os.path.isdir(folder):
            raise WorkflowError(f"The folder to scan isn't there: {folder}")
        self.phase("waiting for another scan")
        waited = 0
        while active_scan():
            if waited >= SCAN_WAIT:
                raise WorkflowError("Another scan ran for over 30 minutes: try again later")
            await asyncio.sleep(10)
            waited += 10
            self.phase("waiting for another scan")
        self.phase("scanning")
        job = create_scan_job(folder)
        await run_scan_job(job, folder)
        st = get_job(job) or {}
        if st.get("status") != "done":
            raise WorkflowError(f"The scan of {folder} didn't finish ({st.get('status')}: {st.get('error') or ''})")
        n = len(folder) + 1
        with db() as conn:
            rows = conn.execute("SELECT id, path, directory, album, album_artist, artist FROM tracks"
                                " WHERE directory = ? OR substr(directory, 1, ?) = ?"
                                " ORDER BY directory, disc_number, track_number, filename",
                                (folder, n, folder + "/")).fetchall()
            seen = {r["directory"]: r["signature"] for r in conn.execute(
                "SELECT directory, signature FROM workflow_seen WHERE workflow_id = ?", (self.w["id"],))}
        groups: dict[str, list] = {}
        for r in rows:
            groups.setdefault(album_key(r["directory"], folder), []).append(r)
        settle = self.steps["scan"]["settle_minutes"] * 60
        out = []
        for d, tracks in groups.items():
            sig, newest = _signature([t["path"] for t in tracks])
            album = _common(tracks, "album") or Path(d).name
            artist = _common(tracks, "album_artist") or _common(tracks, "artist")
            entry = {"directory": d, "album": album, "artist": artist, "tracks": len(tracks),
                     "ids": [t["id"] for t in tracks], "signature": sig}
            if settle and time.time() - newest < settle:
                self.albums.append({**entry, "outcome": WAITING,
                                    "reasons": [f"changed in the last {settle // 60} minutes: next run"]})
                continue
            if not self.retry and seen.get(d) == sig:
                self.skipped_seen += 1
                continue
            out.append(entry)
        if not out and not self.albums:
            self.notes.append("Nothing new in " + folder)
        return out

    # 2. match --------------------------------------------------------------
    async def match(self, found: list[dict]) -> None:
        for i, a in enumerate(found):
            self.phase(f"matching {a['album']}", i, len(found))
            try:
                await self._match_one(a)
            except Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001 -- one album's failure isn't the run's
                logger.exception("workflow match %s", a["directory"])
                a.update(outcome=ERROR, error=str(exc))
            self.albums.append(a)

    async def _match_one(self, a: dict) -> None:
        from fastapi import HTTPException
        from api.lookup import AlbumSearch, _album_search, _selection, release_changes
        from core import albummatch, mblookups, staging
        from core.providers import musicbrainz as mbp
        m = self.steps["match"]
        try:
            res = await _album_search(AlbumSearch(track_ids=a["ids"]))
        except HTTPException as exc:
            a.update(outcome=NO_MATCH, reasons=[str(exc.detail)])
            return
        cands = res["candidates"]
        if not cands:
            if not self.dry:
                with db() as conn:
                    mblookups.record(conn, a["ids"])
            a.update(outcome=NO_MATCH, reasons=["MusicBrainz has no release by that name"])
            return
        with db() as conn:
            tracks = _selection(conn, a["ids"])
        scored = []
        for c in cands[:m["tries"]]:
            rel = await asyncio.to_thread(mbp.get_release, c["mb_album_id"])
            if not rel:
                continue
            q = albummatch.quality(tracks, rel["tracks"])
            scored.append((q, rel, c))
            if q["quality"] >= 0.995 and q["matched"] == q["local"] == q["release_tracks"]:
                break
        if not scored:
            a.update(outcome=NO_MATCH, reasons=["MusicBrainz didn't return the releases"])
            return
        scored.sort(key=lambda x: -x[0]["quality"])
        q, rel, c = scored[0]
        a["release"] = {"id": rel["mb_album_id"] if "mb_album_id" in rel else c["mb_album_id"],
                        "album": rel.get("album"), "artist": rel.get("album_artist"),
                        "date": rel.get("date"), "country": rel.get("country"),
                        "tracks": q["release_tracks"], "by_disc_id": bool(c.get("by_disc_id"))}
        a["quality"] = q["quality"]
        reasons = []
        if q["matched"] < q["local"]:
            reasons.append(f"{q['local'] - q['matched']} of your tracks pair with none of its tracks")
        if q["release_tracks"] != q["local"]:
            reasons.append(f"it has {q['release_tracks']} tracks, you have {q['local']}")
        # Another edition of the same album (same release group) scoring alike is
        # no doubt about the tags; a different album close behind is.
        other = next((s for s in scored[1:] if s[1].get("rg_id") != rel.get("rg_id")), None)
        if other and not c.get("by_disc_id") and q["quality"] - other[0]["quality"] < m["margin"]:
            reasons.append(f"close second: {other[1].get('album')} by {other[1].get('album_artist')}"
                           f" ({round(other[0]['quality'] * 100)}%)")
        if q["quality"] < m["stage_at"]:
            a.update(outcome=NO_MATCH, reasons=[f"best fit {round(q['quality'] * 100)}%"
                                                f" (stage at {round(m['stage_at'] * 100)}%)"] + reasons)
            return
        writes = q["quality"] >= m["apply_at"] and not reasons
        if q["quality"] < m["apply_at"]:
            reasons.insert(0, f"fit {round(q['quality'] * 100)}% (write at {round(m['apply_at'] * 100)}%)")
        a.update(outcome=FILED if writes else REVIEW, reasons=reasons)
        pairs_all = albummatch.match(tracks, rel["tracks"])
        pairs = {tid: key for tid, (key, _) in pairs_all.items() if key}
        unpaired = [tid for tid, (key, _) in pairs_all.items() if not key]
        await asyncio.to_thread(mbp.release_genre, rel)
        with db() as conn:
            rows, todo, errors = release_changes(conn, rel, pairs, unpaired, albummatch.FIELDS,
                                                 m["original_year"], KEEP)
            a["changes"] = len(todo)
            a["_tags"] = {r["id"]: ch for r, ch in todo}      # for a dry run's planned paths
            if todo and not self.dry:
                step = staging.Step(conn, f"Workflow “{self.w['name']}”: MusicBrainz {rel['album']}"
                                          f" ({len(todo)} tracks)")
                for row, change in todo:
                    staging.stage_edit(conn, row, change, step)
                step.save()
        if errors:
            a.setdefault("reasons", []).append(f"{len(errors)} tracks couldn't be paired")

    # 3. lyrics -------------------------------------------------------------
    async def lyrics(self, going: list[dict]) -> None:
        from api.tags import _rows
        from core import lyricsgroups, staging
        from core.lyrics import RateLimited
        prefer = self.steps["lyrics"]["prefer"]
        ids = [i for a in going for i in a["ids"]]
        if self.dry:
            self.notes.append(f"Lyrics: would look up {len(ids)} tracks")
            return
        with db() as conn:
            rows = _rows(conn, ids)
            entries = staging.load(conn, ids)
        eff = {r["id"]: staging.effective(r, entries.get(r["id"])) for r in rows}
        want = [i for i in ids if i in eff and lyricsgroups.kind(eff[i].get("lyrics")) != "synced"]
        hits: dict[int, str] = {}
        statuses: dict[int, str] = {}
        stopped = None
        for n, tid in enumerate(want):
            self.phase("lyrics", n, len(want))
            try:
                res = await asyncio.to_thread(lyricsgroups.look_up, eff[tid], lyricsgroups.LOOKUP, prefer)
                res = lyricsgroups.upgrade(eff[tid].get("lyrics"), res)
            except RateLimited as exc:
                stopped = str(exc)
                break
            except Exception as exc:  # noqa: BLE001
                statuses[tid] = "error"
                logger.warning("workflow lyrics %s: %s", tid, exc)
                continue
            statuses[tid] = res["status"]
            if res["lyrics"]:
                hits[tid] = res["lyrics"]
        now = time.time()
        with db() as conn:
            for tid, st in statuses.items():
                if st != "error":
                    lyricsgroups.record(conn, tid, st, now)
            if hits:
                step = staging.Step(conn, f"Workflow “{self.w['name']}”: lyrics for {len(hits)} tracks")
                by_id = {r["id"]: r for r in _rows(conn, list(hits))}
                for tid, text in hits.items():
                    staging.stage_edit(conn, by_id[tid], {"lyrics": text}, step)
                step.save()
        for a in going:
            a["lyrics"] = sum(1 for i in a["ids"] if i in hits)
        if stopped:
            self.notes.append(f"Lyrics stopped by LRCLIB's rate limit after {len(statuses)} tracks: {stopped}")

    # 4. move ---------------------------------------------------------------
    def move(self, going: list[dict]) -> None:
        from api.tags import _in_library, _rows
        from core import groups as grp, staging
        from core.layout import Layouts
        self.phase("planning moves")
        layouts = Layouts()
        target = next((r for r in layouts.roots if str(r) == self.steps["move"]["library"]), None)
        if target is None:
            raise WorkflowError("Move to: that library isn't a library root any more")
        with db() as conn:
            plans: list[tuple] = []
            for a in going:
                rows = _rows(conn, a["ids"])
                entries = staging.load(conn, a["ids"])
                assigned = grp.members(conn, a["ids"])
                dests, problem = [], None
                for row in rows:
                    tags = staging.effective(row, entries.get(row["id"]))
                    if self.dry:
                        tags = {**tags, **a.get("_tags", {}).get(row["id"], {})}
                    try:
                        dest = _in_library(row, target, "layout", layouts.roots, layouts, tags,
                                           assigned.get(row["id"], []))
                    except (staging.PlanError, grp.LayoutConflict) as exc:
                        problem = f"{row['filename']}: {exc}"
                        break
                    if Path(dest).exists() and not staging._same(row["path"], dest):
                        problem = f"{Path(dest).name} is already in {Path(dest).parent}"
                        break
                    dests.append((row, dest))
                if not problem and len({d for _, d in dests}) < len(dests):
                    problem = "two of its tracks would land on the same file"
                if problem:
                    # Tags are still written; the album stays where it is.
                    a.update(outcome=HELD, reasons=[*a.get("reasons", []), f"not moved: {problem}"])
                    continue
                a["dest"] = str(Path(dests[0][1]).parent) if dests else None
                plans.append((a, dests))
            if plans and not self.dry:
                step = staging.Step(conn, f"Workflow “{self.w['name']}”: move {len(plans)} albums"
                                          f" to {target.name}")
                for _, dests in plans:
                    for row, dest in dests:
                        staging.stage(conn, row, new_path=dest if dest != row["path"] else None, step=step)
                step.save()

    # 5. write --------------------------------------------------------------
    def write(self) -> None:
        from core import staging
        going = [a for a in self.albums if a["outcome"] in (FILED, HELD)]
        if not going:
            return
        self.phase("writing")
        ids = [i for a in going for i in a["ids"]]
        n = len(going)
        summary = f"Workflow “{self.w['name']}”: {n} album{'s' if n != 1 else ''}"

        def progress(done, total, name):
            _update(self.id, phase=f"writing {name}"[:200], done=done, total=total)

        with db() as conn:
            res = staging.apply(conn, ids, summary, progress=progress)
        self.change_id = res.get("change_id")
        bad = {e["id"]: e["error"] for e in res["errors"] if e.get("id") is not None}
        for a in going:
            errs = [bad[i] for i in a["ids"] if i in bad]
            if errs:
                a.update(outcome=ERROR, error=f"{len(errs)} tracks not written: {errs[0]}")
            elif a["outcome"] == HELD:
                a["outcome"] = TAGGED if not self.steps["move"]["enabled"] else HELD
        if not self.steps["move"]["enabled"]:
            for a in going:
                if a["outcome"] == FILED:
                    a["outcome"] = TAGGED

    # 6. remember -----------------------------------------------------------
    def remember(self) -> None:
        """Album folders handled (any outcome but waiting/error) are skipped until their files change."""
        now = time.time()
        with db() as conn:
            for a in self.albums:
                if a["outcome"] in (WAITING, ERROR):
                    continue
                # Files written or moved changed; note them as they are now.
                paths = [r[0] for r in conn.execute(
                    f"SELECT path FROM tracks WHERE id IN ({','.join('?' * len(a['ids']))})", a["ids"])]
                sig, _ = _signature(paths)
                conn.execute("INSERT INTO workflow_seen (workflow_id, directory, signature, outcome, at)"
                             " VALUES (?, ?, ?, ?, ?) ON CONFLICT(workflow_id, directory) DO UPDATE SET"
                             " signature = excluded.signature, outcome = excluded.outcome, at = excluded.at",
                             (self.w["id"], a["directory"], sig, a["outcome"], now))
        for a in self.albums:
            a.pop("_tags", None)


def _common(rows, field: str) -> str | None:
    vals = [r[field] for r in rows if r[field]]
    return max(set(vals), key=vals.count) if vals else None


# ─── Notifications ──────────────────────────────────────────────────────────

LABELS = {FILED: "filed", TAGGED: "tagged", REVIEW: "to review", NO_MATCH: "no match",
          HELD: "tagged, not moved", ERROR: "failed", WAITING: "still copying", "seen": "seen before"}


def summary_line(counts: dict) -> str:
    parts = [f"{counts[k]} {LABELS[k]}" for k in (FILED, TAGGED, REVIEW, HELD, NO_MATCH, ERROR, WAITING)
             if counts.get(k)]
    return ", ".join(parts) or "nothing new"


def report_text(run: dict, public_url: str = "") -> tuple[str, str]:
    """(title, body) for a run's notification."""
    counts = run["counts"] or {}
    status = {"done": "", "cancelled": " (cancelled)", "error": " (failed)"}.get(run["status"], f" ({run['status']})")
    dry = " — dry run" if run["dry_run"] else ""
    title = f"tggr {run['name']}{dry}: {summary_line(counts)}{status}"
    lines = []
    for a in run["albums"]:
        if a["outcome"] == WAITING:
            continue
        who = f"{a.get('artist') or '?'} — {a.get('album') or Path(a['directory']).name}"
        line = f"• {LABELS.get(a['outcome'], a['outcome'])}: {who}"
        if a.get("quality") is not None:
            line += f" ({round(a['quality'] * 100)}%)"
        if a.get("dest"):
            line += f" → {a['dest']}"
        why = a.get("error") or "; ".join(a.get("reasons") or [])
        if why and a["outcome"] != FILED:
            line += f"\n   {why}"
        lines.append(line)
    lines += run.get("notes") or []
    if run.get("error"):
        lines.append(f"Error: {run['error']}")
    if public_url:
        lines.append(f"{public_url.rstrip('/')}/#workflows")
    return title, "\n".join(lines) or "Nothing to do."


def wants(when: str, run: dict) -> bool:
    c = run["counts"] or {}
    if run["status"] in ("error", "interrupted"):
        return True
    if when == "changes":
        return any(c.get(k) for k in (FILED, TAGGED, REVIEW, HELD, ERROR))
    if when == "problems":
        return any(c.get(k) for k in (REVIEW, NO_MATCH, HELD, ERROR))
    return True


def targets(w: dict | None) -> str:
    """A workflow's notification URLs (unsealed), else the default targets."""
    from core import secrets
    from api.config import _load
    own = ""
    if w:
        own = next((s.get("urls", "") for s in w["steps"] if s["type"] == "notify"), "")
        own = secrets.unseal(own, "workflow notify urls") if own else ""
    return own or _load().notify_urls


def send(urls_text: str, title: str, body: str) -> tuple[int, str | None]:
    """Send through each Apprise URL in urls_text (one per line): (targets, error or None)."""
    urls = [u.strip() for u in (urls_text or "").splitlines() if u.strip() and not u.strip().startswith("#")]
    if not urls:
        return 0, "No notification targets: add some to the workflow, or default ones under Settings → Workflows"
    import apprise
    ap = apprise.Apprise()
    bad = [u.split("://")[0] + "://…" for u in urls if not ap.add(u)]
    if bad:
        return len(urls), f"Not a notification URL Apprise knows: {', '.join(bad)}"
    ok = ap.notify(title=title, body=body)
    return len(urls), None if ok else "Apprise couldn't deliver to at least one target (see tggr's log)"


def notify_run(run: dict | None, w: dict) -> None:
    step = next((s for s in w["steps"] if s["type"] == "notify"), None)
    if not run or not step or not step["enabled"] or not wants(step["when"], run):
        return
    from api.config import _load
    title, body = report_text(run, _load().public_url)
    _, err = send(targets(get(w["id"]) or w), title, body)   # as saved: w may be the public copy
    if err:
        logger.warning("workflow %s notification: %s", w["name"], err)
        with db() as conn:
            notes = run["notes"] + [f"Notification not sent: {err}"]
            conn.execute("UPDATE workflow_runs SET notes = ? WHERE id = ?", (json.dumps(notes), run["id"]))
