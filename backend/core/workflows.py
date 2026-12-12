"""
Workflows (Settings → Workflows): a saved list of steps, run on a schedule
(days + a time) or by hand, with a report of what happened to each album.

A workflow starts with a source (Scan a folder: each album folder, Disc/CD
subfolders joined, is one album) and then any of the actions in ACTIONS, each
with its own settings, in the order given. Steps work on the albums still
going: Match and Only albums that… can take an album out (to Review, or left
as it was), and the rest carry on.

Actions run in phases, and a workflow's steps keep that order:

  source  scan
  stage   filter, match, lyrics, replaygain, set_tags: changes are STAGED
  move    move / move_folder: planned from the tags as they'll be, staged too;
          then everything is written in one go, so the run is one History
          entry (one undo)
  after   covers, cleanup: on the albums as written (not in the run's undo:
          a replaced cover and removed folders go to the trash)
  report  notify: through Apprise, the workflow's own targets, else the
          default ones (Settings → Workflows → Notifications)

A dry run does the lookups and reports what would happen, changing nothing.
Workflows saved before steps were choosable (every type, each with
`enabled`) are read as the steps that were on.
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

SOURCE, STAGE, MOVE, AFTER, REPORT = 0, 1, 2, 3, 4
PHASE_NAMES = {SOURCE: "the source", STAGE: "the steps that change tags", MOVE: "the move",
               AFTER: "the steps after writing", REPORT: "the report"}
FORMATS = ["flac", "mp3", "m4a", "ogg", "opus", "wav", "aiff", "wma"]
REQUIRED_TAGS = ["artist", "album", "title", "track_number"]
SET_FIELDS = ["genre", "comment", "label", "album_artist", "artist", "composer", "year", "compilation"]


def _f(key, kind, label, default, **kw) -> dict:
    return {"key": key, "kind": kind, "label": label, "default": default, **kw}


# Every action a step can be. `fields` drive both validation (check) and the
# editor (frontend/src/workflows.ts draws each kind). `group`: at most `max`
# steps of the same group per workflow.
ACTIONS: dict[str, dict] = {
    "scan": {
        "label": "Scan a folder", "phase": SOURCE, "max": 1,
        "desc": "Each album folder in it is one album (Disc/CD subfolders joined). Folders a run already "
                "handled are skipped until their files change.",
        "fields": [_f("folder", "folder", "Folder", ""),
                   _f("settle_minutes", "int", "Leave folders changed in the last", 15, min=0, max=1440,
                      unit="minutes", hint="still copying: the next run looks again")]},
    "filter": {
        "label": "Only albums that…", "phase": STAGE, "max": None,
        "desc": "Albums that don't qualify are left as they are (and skipped next time until they change).",
        "fields": [_f("min_tracks", "int", "Have at least", 0, min=0, max=200, unit="tracks", hint="0: any"),
                   _f("formats", "multi", "Are all", [], choices=[[x, x.upper(), f"Every file is {x.upper()}"]
                                                                  for x in FORMATS], hint="none pressed: any format"),
                   _f("require_tags", "multi", "Have", [], choices=[
                       ["artist", "Artist", "Every track has an artist"], ["album", "Album", "Every track has an album"],
                       ["title", "Title", "Every track has a title"],
                       ["track_number", "Track #", "Every track has a track number"]], hint="on every track"),
                   _f("skip_in_library", "bool", "Aren't in a library already", False,
                      tip="Same MusicBrainz release, else the same album and artist, found in a library outside "
                          "the scanned folder")]},
    "match": {
        "label": "Match on MusicBrainz", "phase": STAGE, "max": 1,
        "desc": "Each album's candidates scored track by track, like Match albums. Close matches carry on; "
                "weaker ones are staged for Review and stop here.",
        "fields": [_f("stage_at", "percent", "Stage at", 0.95, min=0.5, max=1,
                      hint="tags staged for Review; below this the album is left alone"),
                   _f("apply_at", "percent", "Carry on at", 0.98, min=0.5, max=1,
                      hint="and every track paired, the same track count, no close runner-up"),
                   _f("margin", "percent", "Runner-up margin", 0.02, min=0, max=0.5,
                      hint="a different album this close behind sends it to Review"),
                   _f("tries", "int", "Releases scored per album", 6, min=1, max=20, hint="about a second each"),
                   _f("original_year", "bool", "Original year", True,
                      tip="The album's first release year, not this edition's")]},
    "lyrics": {
        "label": "Look up lyrics", "phase": STAGE, "max": 1,
        "desc": "LRCLIB, for tracks without synced lyrics.",
        "fields": [_f("prefer", "choice", "Prefer", "synced", choices=[
            ["synced", "Synced", "Timed lyrics when there are any"],
            ["plain", "Plain", "Plain text even when timed exist"]])]},
    "replaygain": {
        "label": "ReplayGain", "phase": STAGE, "max": 1,
        "desc": "Measure loudness with rsgain and stage the ReplayGain tags (slow: it reads every file).",
        "fields": [_f("album_gain", "bool", "Album gain too", True,
                      tip="Album and track gain; off: track gain only")]},
    "set_tags": {
        "label": "Set tags", "phase": STAGE, "max": None,
        "desc": "Fixed values on every track of the album.",
        "fields": [_f("tags", "tagset", "Set", [], choices=SET_FIELDS),
                   _f("only_empty", "bool", "Only where empty", True,
                      tip="Leave a value that's already there; off: replace it")]},
    "move": {
        "label": "Move into a library", "phase": MOVE, "max": 1, "group": "move",
        "desc": "Where the library's layout puts each file. An album whose files would land on others is "
                "written where it is instead.",
        "fields": [_f("library", "library", "Library", "")]},
    "move_folder": {
        "label": "Move to a folder", "phase": MOVE, "max": 1, "group": "move",
        "desc": "The album folder as it is, names kept, into another folder (e.g. a 'done' folder).",
        "fields": [_f("folder", "folder", "Into", "")]},
    "covers": {
        "label": "Cover art", "phase": AFTER, "max": 1,
        "desc": "The Cover Art Archive's front cover for albums matched on MusicBrainz.",
        "fields": [_f("where", "choice", "Save it", "folder", choices=[
                       ["folder", "As the folder cover", "cover.jpg in the album folder"],
                       ["embed", "In the files", "Embedded in each track"],
                       ["both", "Both", "Folder cover and embedded"]]),
                   _f("only_missing", "bool", "Only where missing", True,
                      tip="Keep covers already there; off: replace them (the old folder cover goes to the trash)")]},
    "cleanup": {
        "label": "Remove emptied folders", "phase": AFTER, "max": 1,
        "desc": "Folders in the scanned folder with no audio left (what moving albums out leaves behind), "
                "with any leftover files, go to the trash.",
        "fields": []},
    "notify": {
        "label": "Send a report", "phase": REPORT, "max": 1,
        "desc": "To this workflow's targets, else the default ones.",
        "fields": [_f("when", "choice", "When", "always", choices=[
                       ["always", "Every run", "Even when there was nothing new"],
                       ["changes", "Something changed", "Something written, staged or failed"],
                       ["problems", "Only problems", "Something to review, unmatched, held or failed"]]),
                   _f("urls", "urls", "This workflow's targets", "")]},   # sealed, never sent out
}
STEP_TYPES = tuple(ACTIONS)
DEFAULT_STEPS = [
    {"type": "scan", "folder": "", "settle_minutes": 15},
    {"type": "match", "stage_at": 0.95, "apply_at": 0.98, "margin": 0.02, "tries": 6, "original_year": True},
    {"type": "lyrics", "prefer": "synced"},
    {"type": "move", "library": ""},
    {"type": "notify", "when": "always", "urls": ""},
]
GRACE = 3 * 3600          # a scheduled run missed (tggr down) still runs this long after
TICK = 30                 # scheduler wake-up, seconds
SCAN_WAIT = 30 * 60       # how long to wait for another scan to finish
KEEP = ("genre", "composer")   # filled only where empty, as Match albums does
DISC_DIR = re.compile(r"^(cd|disc|disk)\s*\d+$", re.I)

# Outcomes per album, best to worst.
FILED, TAGGED, UNCHANGED, REVIEW, SKIPPED, NO_MATCH, HELD, ERROR, WAITING = (
    "filed", "tagged", "unchanged", "review", "skipped", "no_match", "held", "error", "waiting")

_RUN: dict = {"id": None, "cancel": False}
_TASKS: set = set()       # keep running tasks referenced


class WorkflowError(ValueError):
    pass


# ─── Definitions ────────────────────────────────────────────────────────────

def catalog() -> list[dict]:
    """ACTIONS for the editor, in order."""
    return [{"type": t, **{k: v for k, v in a.items()}} for t, a in ACTIONS.items()]


def upgrade(steps: list[dict]) -> list[dict]:
    """A workflow saved before steps were choosable: keep the steps that were on."""
    if not any("enabled" in s for s in steps):
        return steps
    return [{k: v for k, v in s.items() if k != "enabled"} for s in steps if s.get("enabled", True)]


def _value(field: dict, v, label: str):
    kind, d = field["kind"], field["default"]
    if v is None:
        return d
    try:
        if kind == "int":
            return max(field["min"], min(field["max"], int(v)))
        if kind == "percent":
            x = round(float(v), 3)
            if not field["min"] <= x <= field["max"]:
                raise WorkflowError(f"{label} → {field['label']}: {round(field['min'] * 100)}% to "
                                    f"{round(field['max'] * 100)}%")
            return x
    except (TypeError, ValueError):
        raise WorkflowError(f"{label} → {field['label']}: a number")
    if kind == "bool":
        return bool(v)
    if kind == "choice":
        if v not in [c[0] for c in field["choices"]]:
            raise WorkflowError(f"{label} → {field['label']}: one of {', '.join(c[1] for c in field['choices'])}")
        return v
    if kind == "multi":
        ok = [c[0] for c in field["choices"]]
        return [x for x in ok if x in (v or [])]
    if kind == "tagset":
        out = []
        for t in v or []:
            f, val = str((t or {}).get("field") or ""), str((t or {}).get("value") or "")
            if not f:
                continue
            if f not in field["choices"]:
                raise WorkflowError(f"{label}: tggr can't set {f}")
            out.append({"field": f, "value": val})
        return out
    if kind in ("folder", "library"):
        return os.path.normpath(str(v).strip()) if str(v).strip() else ""
    return str(v)


def check(name: str, schedule: dict | None, steps: list[dict]) -> tuple[dict | None, list[dict]]:
    """Validate and normalise a workflow; raise WorkflowError saying what's wrong."""
    from api.jobs import _under_music_dir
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
    steps = upgrade(list(steps or []))
    if not steps or steps[0].get("type") != "scan":
        raise WorkflowError("A workflow starts with Scan a folder")
    out, used, phase = [], {}, SOURCE
    for i, raw in enumerate(steps, 1):
        a = ACTIONS.get(raw.get("type"))
        if a is None:
            raise WorkflowError(f"Step {i}: no such action {raw.get('type')!r}")
        label = f"Step {i} ({a['label']})"
        if a["phase"] < phase:
            raise WorkflowError(f"{label} has to come before {PHASE_NAMES[phase]}")
        phase = a["phase"]
        group = a.get("group", raw["type"])
        used[group] = used.get(group, 0) + 1
        if a["max"] and used[group] > a["max"]:
            what = "Move step" if group == "move" else f"{a['label']} step"
            raise WorkflowError(f"Only one {what} per workflow")
        s = {"type": raw["type"]}
        for f in a["fields"]:
            s[f["key"]] = _value(f, raw.get(f["key"]), label)
        out.append(s)
    scan = out[0]
    if not scan["folder"]:
        raise WorkflowError("Scan a folder: pick the folder")
    if not _under_music_dir(scan["folder"]):
        raise WorkflowError("The folder to scan must be inside a music directory (Settings → Libraries)")
    for i, s in enumerate(out, 1):
        t = s["type"]
        if t == "match" and s["apply_at"] < s["stage_at"]:
            raise WorkflowError("Match: Carry on at must be at least Stage at")
        if t == "move":
            from api.config import get_library_roots
            if s["library"] not in {str(r) for r in get_library_roots()}:
                raise WorkflowError("Move into a library: pick a library")
        if t == "move_folder":
            if not s["folder"]:
                raise WorkflowError("Move to a folder: pick the folder")
            if not _under_music_dir(s["folder"]):
                raise WorkflowError("Move to a folder: it must be inside a music directory")
            if _inside(s["folder"], scan["folder"]):
                raise WorkflowError("Move to a folder: not inside the scanned folder (the next run would "
                                    "pick the albums up again)")
        if t == "set_tags" and not s["tags"]:
            raise WorkflowError(f"Step {i} (Set tags): add a tag to set, or remove the step")
    return schedule, out


def _inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _notify(steps: list[dict]) -> dict | None:
    return next((s for s in steps if s["type"] == "notify"), None)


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
    d["steps"] = upgrade(json.loads(d["steps"]))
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
    keep = (_notify((old or {}).get("steps", [])) or {}).get("urls", "")
    urls = keep if sent.get("urls") is None else secrets.seal(str(sent["urls"]).strip())
    steps = [{**s, "urls": ""} if s.get("type") == "notify" else s for s in steps]
    schedule, steps = check(name, schedule, steps)
    if (n := _notify(steps)) is not None:
        n["urls"] = urls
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


def set_enabled(wid: int, enabled: bool) -> dict:
    """Turn scheduled runs on or off. Turned on, due times already past don't
    fire: the first run is the next one (as when saving)."""
    w = get(wid)
    if w is None:
        raise WorkflowError("No such workflow")
    due = last_due(w["schedule"], datetime.datetime.now()) if enabled else None
    with db() as conn:
        if enabled:
            conn.execute("UPDATE workflows SET enabled = 1, last_due = ? WHERE id = ?",
                         (due.timestamp() if due else None, wid))
        else:
            conn.execute("UPDATE workflows SET enabled = 0 WHERE id = ?", (wid,))
    return next(x for x in list_all() if x["id"] == wid)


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
    """One run: albums found by the source go through each step in order.
    An album's `outcome` stays None while it's still going."""

    def __init__(self, run_id: str, w: dict, dry_run: bool, retry_seen: bool):
        self.id, self.w, self.dry, self.retry = run_id, w, dry_run, retry_seen
        self.steps = w["steps"]
        self.albums: list[dict] = []
        self.notes: list[str] = []
        self.change_id: int | None = None
        self.cancelled = False
        self.skipped_seen = 0
        self.folder = self.steps[0]["folder"]

    @property
    def going(self) -> list[dict]:
        return [a for a in self.albums if a.get("outcome") is None]

    def drop(self, a: dict, outcome: str, *reasons: str) -> None:
        a["outcome"] = outcome
        a.setdefault("reasons", []).extend(r for r in reasons if r)

    def counts(self) -> dict:
        c: dict = {}
        for a in self.albums:
            if a.get("outcome"):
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
        handlers = {"filter": self.filter, "match": self.match, "lyrics": self.lyrics,
                    "replaygain": self.replaygain, "set_tags": self.set_tags, "move": self.move,
                    "move_folder": self.move_folder}
        after = {"covers": self.covers, "cleanup": self.cleanup}
        try:
            await self.scan()
            for s in self.steps[1:]:
                if s["type"] in handlers and self.going:
                    await handlers[s["type"]](s)
            if not self.dry:
                await asyncio.to_thread(self.write)
            else:
                self.settle()
            for s in self.steps[1:]:
                if s["type"] in after:
                    await after[s["type"]](s)
            if not self.dry:
                await asyncio.to_thread(self.remember)
        except Cancelled:
            for a in self.going:
                a["outcome"] = REVIEW if a.get("changes") else UNCHANGED
            self.notes.append("Cancelled: nothing was written. What was staged stays in Review.")
        finally:
            for a in self.albums:
                a.pop("_tags", None)

    def _tags(self, conn, a: dict) -> dict[int, dict]:
        """Each track's tags as they'd be written: file, staged, and (dry run) planned."""
        from api.tags import _rows
        from core import staging
        rows = _rows(conn, a["ids"])
        entries = staging.load(conn, a["ids"])
        out = {}
        for r in rows:
            t = staging.effective(r, entries.get(r["id"]))
            if self.dry:
                t = {**t, **a.get("_tags", {}).get(r["id"], {})}
            out[r["id"]] = t
        return out

    def _plan(self, a: dict, tid: int, change: dict) -> None:
        """Note a change for a dry run's later steps (planned paths, filters)."""
        a.setdefault("_tags", {}).setdefault(tid, {}).update(change)

    # source: scan -----------------------------------------------------------
    async def scan(self) -> None:
        from core.tasks import active_scan, create_scan_job, get_job, run_scan_job
        folder = self.folder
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
        settle = self.steps[0]["settle_minutes"] * 60
        for d, tracks in groups.items():
            sig, newest = _signature([t["path"] for t in tracks])
            album = _common(tracks, "album") or Path(d).name
            artist = _common(tracks, "album_artist") or _common(tracks, "artist")
            entry = {"directory": d, "album": album, "artist": artist, "tracks": len(tracks),
                     "ids": [t["id"] for t in tracks], "signature": sig, "outcome": None}
            if settle and time.time() - newest < settle:
                self.drop(entry, WAITING, f"changed in the last {settle // 60} minutes: next run")
                self.albums.append(entry)
                continue
            if not self.retry and seen.get(d) == sig:
                self.skipped_seen += 1
                continue
            self.albums.append(entry)
        if not self.albums:
            self.notes.append("Nothing new in " + folder)

    # filter -----------------------------------------------------------------
    async def filter(self, s: dict) -> None:
        self.phase("checking albums")
        with db() as conn:
            for a in self.going:
                tags = self._tags(conn, a)
                paths = [r[0] for r in conn.execute(
                    f"SELECT path FROM tracks WHERE id IN ({','.join('?' * len(a['ids']))})", a["ids"])]
                why = []
                if s["min_tracks"] and a["tracks"] < s["min_tracks"]:
                    why.append(f"{a['tracks']} tracks (at least {s['min_tracks']})")
                if s["formats"]:
                    other = sorted({Path(p).suffix.lower().lstrip(".") for p in paths} - set(s["formats"]))
                    if other:
                        why.append(f"has {', '.join(x.upper() for x in other)} files")
                for f in s["require_tags"]:
                    n = sum(1 for t in tags.values() if not str(t.get(f) or "").strip())
                    if n:
                        why.append(f"{n} tracks without {f.replace('_', ' ')}")
                if s["skip_in_library"] and (where := self._in_library(conn, a, tags)):
                    why.append(f"already in {where}")
                if why:
                    staged = " (its staged tags wait in Review)" if a.get("changes") and not self.dry else ""
                    self.drop(a, SKIPPED, "; ".join(why) + staged)

    def _in_library(self, conn, a: dict, tags: dict) -> str | None:
        """A folder outside the scanned one holding the same release (or album + artist)."""
        from api.config import get_library_roots
        roots = [str(r) for r in get_library_roots()]
        t = next(iter(tags.values()), {})
        rid = (a.get("release") or {}).get("id") or t.get("mb_album_id")
        if rid:
            q, args = "SELECT directory FROM tracks WHERE mb_album_id = ?", [rid]
        elif t.get("album") and (t.get("album_artist") or t.get("artist")):
            q = ("SELECT directory FROM tracks WHERE album = ? COLLATE NOCASE"
                 " AND COALESCE(NULLIF(album_artist, ''), artist) = ? COLLATE NOCASE")
            args = [t["album"], t.get("album_artist") or t["artist"]]
        else:
            return None
        for (d,) in conn.execute(q + " LIMIT 50", args):
            if not _inside(d, self.folder) and any(_inside(d, r) for r in roots):
                return d
        return None

    # match ------------------------------------------------------------------
    async def match(self, s: dict) -> None:
        going = self.going
        for i, a in enumerate(going):
            self.phase(f"matching {a['album']}", i, len(going))
            try:
                await self._match_one(a, s)
            except Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001 -- one album's failure isn't the run's
                logger.exception("workflow match %s", a["directory"])
                a.update(outcome=ERROR, error=str(exc))

    async def _match_one(self, a: dict, m: dict) -> None:
        from fastapi import HTTPException
        from api.lookup import _album_search, _selection, release_changes, AlbumSearch
        from core import albummatch, mblookups, staging
        from core.providers import musicbrainz as mbp
        try:
            res = await _album_search(AlbumSearch(track_ids=a["ids"]))
        except HTTPException as exc:
            self.drop(a, NO_MATCH, str(exc.detail))
            return
        cands = res["candidates"]
        if not cands:
            if not self.dry:
                with db() as conn:
                    mblookups.record(conn, a["ids"])
            self.drop(a, NO_MATCH, "MusicBrainz has no release by that name")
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
            self.drop(a, NO_MATCH, "MusicBrainz didn't return the releases")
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
        other = next((x for x in scored[1:] if x[1].get("rg_id") != rel.get("rg_id")), None)
        if other and not c.get("by_disc_id") and q["quality"] - other[0]["quality"] < m["margin"]:
            reasons.append(f"close second: {other[1].get('album')} by {other[1].get('album_artist')}"
                           f" ({round(other[0]['quality'] * 100)}%)")
        if q["quality"] < m["stage_at"]:
            self.drop(a, NO_MATCH, f"best fit {round(q['quality'] * 100)}% (stage at {round(m['stage_at'] * 100)}%)",
                      *reasons)
            return
        goes = q["quality"] >= m["apply_at"] and not reasons
        if q["quality"] < m["apply_at"]:
            reasons.insert(0, f"fit {round(q['quality'] * 100)}% (carry on at {round(m['apply_at'] * 100)}%)")
        pairs_all = albummatch.match(tracks, rel["tracks"])
        pairs = {tid: key for tid, (key, _) in pairs_all.items() if key}
        unpaired = [tid for tid, (key, _) in pairs_all.items() if not key]
        await asyncio.to_thread(mbp.release_genre, rel)
        with db() as conn:
            rows, todo, errors = release_changes(conn, rel, pairs, unpaired, albummatch.FIELDS,
                                                 m["original_year"], KEEP)
            a["changes"] = a.get("changes", 0) + len(todo)
            for r, ch in todo:
                self._plan(a, r["id"], ch)
            if todo and not self.dry:
                step = staging.Step(conn, f"Workflow “{self.w['name']}”: MusicBrainz {rel['album']}"
                                          f" ({len(todo)} tracks)")
                for row, change in todo:
                    staging.stage_edit(conn, row, change, step)
                step.save()
        if errors:
            reasons.append(f"{len(errors)} tracks couldn't be paired")
        if not goes:
            self.drop(a, REVIEW, *reasons)
        elif reasons:
            a.setdefault("reasons", []).extend(reasons)

    # lyrics -----------------------------------------------------------------
    async def lyrics(self, s: dict) -> None:
        from core import lyricsgroups, staging
        from core.lyrics import RateLimited
        from api.tags import _rows
        going = self.going
        ids = [i for a in going for i in a["ids"]]
        if self.dry:
            self.notes.append(f"Lyrics: would look up {len(ids)} tracks")
            return
        with db() as conn:
            eff = {}
            for a in going:
                eff.update(self._tags(conn, a))
        want = [i for i in ids if i in eff and lyricsgroups.kind(eff[i].get("lyrics")) != "synced"]
        hits: dict[int, str] = {}
        statuses: dict[int, str] = {}
        stopped = None
        for n, tid in enumerate(want):
            self.phase("lyrics", n, len(want))
            try:
                res = await asyncio.to_thread(lyricsgroups.look_up, eff[tid], lyricsgroups.LOOKUP, s["prefer"])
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
            a["changes"] = a.get("changes", 0) + a["lyrics"]
        if stopped:
            self.notes.append(f"Lyrics stopped by LRCLIB's rate limit after {len(statuses)} tracks: {stopped}")

    # replaygain -------------------------------------------------------------
    async def replaygain(self, s: dict) -> None:
        from core import staging
        from core.replaygain import RgError, measure, rg_tool
        from core.tagger import RG_FIELDS, read_replaygain
        if not rg_tool():
            self.notes.append("ReplayGain: skipped, rsgain isn't installed")
            return
        going = self.going
        if self.dry:
            self.notes.append(f"ReplayGain: would measure {sum(a['tracks'] for a in going)} tracks")
            return
        for i, a in enumerate(going):
            self.phase(f"ReplayGain {a['album']}", i, len(going))
            with db() as conn:
                paths = {r["id"]: r["path"] for r in conn.execute(
                    f"SELECT id, path FROM tracks WHERE id IN ({','.join('?' * len(a['ids']))})", a["ids"])}
            try:
                got = await asyncio.to_thread(measure, sorted(paths.values()), album=s["album_gain"])
            except RgError as exc:
                a.setdefault("reasons", []).append(f"ReplayGain not measured: {exc}")
                continue
            with db() as conn:
                step = staging.Step(conn, f"Workflow “{self.w['name']}”: ReplayGain for {a['album']}")
                for tid, path in paths.items():
                    if path not in got:
                        continue
                    cur = read_replaygain(path)     # what the file holds now, for Review and undo
                    conn.execute(f"UPDATE tracks SET {', '.join(f'{f} = ?' for f in RG_FIELDS)} WHERE id = ?",
                                 [*(cur[f] for f in RG_FIELDS), tid])
                    row = conn.execute("SELECT * FROM tracks WHERE id = ?", (tid,)).fetchone()
                    staging.stage(conn, row, got[path], step=step)
                step.save()
            a["replaygain"] = True
            a["changes"] = a.get("changes", 0) + len(got)

    # set tags ---------------------------------------------------------------
    async def set_tags(self, s: dict) -> None:
        from core import staging
        from api.tags import _rows
        self.phase("setting tags")
        with db() as conn:
            step = None if self.dry else staging.Step(
                conn, f"Workflow “{self.w['name']}”: set {', '.join(t['field'] for t in s['tags'])}")
            for a in self.going:
                tags = self._tags(conn, a)
                rows = {r["id"]: r for r in _rows(conn, a["ids"])}
                n = 0
                for tid, t in tags.items():
                    change = {x["field"]: x["value"] for x in s["tags"]
                              if not (s["only_empty"] and str(t.get(x["field"]) or "").strip())
                              and str(t.get(x["field"]) or "") != x["value"]}
                    if not change:
                        continue
                    n += 1
                    self._plan(a, tid, change)
                    if step:
                        staging.stage_edit(conn, rows[tid], change, step)
                a["changes"] = a.get("changes", 0) + n
            if step:
                step.save()

    # move -------------------------------------------------------------------
    async def move(self, s: dict) -> None:
        await asyncio.to_thread(self._move, s, None)

    async def move_folder(self, s: dict) -> None:
        await asyncio.to_thread(self._move, None, s["folder"])

    def _move(self, lib: dict | None, folder: str | None) -> None:
        """Plan each album's new paths (a library's layout, or the folder as it is
        into `folder`) and stage them; an album that can't go stays put (held)."""
        from api.tags import _in_library, _rows
        from core import groups as grp, staging
        from core.layout import Layouts
        from core.naming import disc_parts
        self.phase("planning moves")
        layouts = Layouts()
        target = None
        if lib:
            target = next((r for r in layouts.roots if str(r) == lib["library"]), None)
            if target is None:
                raise WorkflowError("Move into a library: that library isn't a library root any more")
        with db() as conn:
            plans: list[tuple] = []
            for a in self.going:
                rows = _rows(conn, a["ids"])
                tags = self._tags(conn, a)
                # {multi_disc}: how many discs this album's tracks span, as they'll be written.
                n = len({disc_parts(t.get("disc_number"))[0] for t in tags.values()} - {0})
                tags = {k: {**t, "folder_discs": n} for k, t in tags.items()}
                assigned = grp.members(conn, a["ids"]) if target else {}
                if target:
                    # ...and what the folders it lands in already hold (CD 2 joining CD 1).
                    from core.layout import dest_discs
                    try:
                        landing = {r["id"]: (str(Path(_in_library(r, target, "layout", layouts.roots, layouts, tags[r["id"]],
                                                                    assigned.get(r["id"], []))).parent),
                                             disc_parts(tags[r["id"]].get("disc_number"))[0]) for r in rows}
                        there = dest_discs(conn, landing)
                        tags = {k: {**t, "folder_discs": there.get(landing[k][0], n)} for k, t in tags.items()}
                    except (staging.PlanError, grp.LayoutConflict):
                        pass                                   # reported per track below
                dests, problem = [], None
                for row in rows:
                    try:
                        if target:
                            dest = _in_library(row, target, "layout", layouts.roots, layouts, tags[row["id"]],
                                               assigned.get(row["id"], []))
                        else:
                            dest = str(Path(folder) / Path(a["directory"]).name
                                       / os.path.relpath(row["path"], a["directory"]))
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
                    # Its changes are still written; the album stays where it is.
                    a["held"] = f"not moved: {problem}"
                    continue
                a["dest"] = str(Path(dests[0][1]).parent) if dests else None
                plans.append((a, dests))
            if plans and not self.dry:
                where = target.name if target else Path(folder).name
                step = staging.Step(conn, f"Workflow “{self.w['name']}”: move {len(plans)} albums to {where}")
                for _, dests in plans:
                    for row, dest in dests:
                        staging.stage(conn, row, new_path=dest if dest != row["path"] else None, step=step)
                step.save()

    # write ------------------------------------------------------------------
    def settle(self, written: set[int] | None = None) -> None:
        """The outcome of each album still going (after writing, or as a dry run would)."""
        for a in self.going:
            if a.get("held"):
                self.drop(a, HELD, a.pop("held"))
            elif a.get("dest"):
                a["outcome"] = FILED
            elif a.get("changes") or (written is not None and set(a["ids"]) & written):
                a["outcome"] = TAGGED
            else:
                a["outcome"] = UNCHANGED

    def write(self) -> None:
        from core import staging
        going = self.going
        if not going:
            return
        self.phase("writing")
        ids = [i for a in going for i in a["ids"]]
        with db() as conn:
            staged = set(staging.load(conn, ids))
        if not staged:
            self.settle(set())
            return
        n = len(going)
        summary = f"Workflow “{self.w['name']}”: {n} album{'s' if n != 1 else ''}"

        def progress(done, total, name):
            _update(self.id, phase=f"writing {name}"[:200], done=done, total=total)

        with db() as conn:
            res = staging.apply(conn, [i for i in ids if i in staged], summary, progress=progress)
        self.change_id = res.get("change_id")
        bad = {e["id"]: e["error"] for e in res["errors"] if e.get("id") is not None}
        for a in going:
            errs = [bad[i] for i in a["ids"] if i in bad]
            if errs:
                a.pop("held", None)
                a.update(outcome=ERROR, error=f"{len(errs)} tracks not written: {errs[0]}")
        self.settle(staged)

    # after: covers ----------------------------------------------------------
    async def covers(self, s: dict) -> None:
        from api.config import _load
        from api.lookup import _caa_size, _fetch_caa
        from core import covers
        cfg = _load()
        done = [a for a in self.albums if a.get("outcome") in (FILED, TAGGED, UNCHANGED, HELD) and a.get("release")]
        if self.dry:
            if done:
                self.notes.append(f"Cover art: would look for {len(done)} albums")
            return
        want_folder, want_embed = s["where"] in ("folder", "both"), s["where"] in ("embed", "both")
        size = max(cfg.cover_folder_size if want_folder else 0, cfg.cover_embed_size if want_embed else 0)
        for i, a in enumerate(done):
            self.phase(f"cover art {a['album']}", i, len(done))
            with db() as conn:
                rows = conn.execute(f"SELECT * FROM tracks WHERE id IN ({','.join('?' * len(a['ids']))})",
                                    a["ids"]).fetchall()
            if not rows:
                continue
            d = album_key(rows[0]["directory"], str(Path(rows[0]["directory"]).parent))
            need_folder = want_folder and not (s["only_missing"] and covers.read_folder(d))
            need_embed = [r for r in rows if want_embed and not (s["only_missing"] and r["has_cover"])]
            if not need_folder and not need_embed:
                continue
            try:
                mime, data = await asyncio.to_thread(_fetch_caa, a["release"]["id"], _caa_size(size))
            except Exception as exc:  # noqa: BLE001 -- 404: the release has no art
                a.setdefault("reasons", []).append(f"no cover art: {exc}")
                continue
            # Written now (a workflow writes without Review), but through the
            # staging writers and logged, so History can undo it.
            from core import coverstore, staging
            from core.history import log_change, snapshot
            got, snaps, changed, fcs = [], [], {}, []
            with db() as conn:
                if need_folder:
                    fcs.append(staging.write_folder_cover(
                        conn, d, coverstore.put(*covers.fit(mime, data, cfg.cover_folder_size))))
                    got.append("folder")
                tok = coverstore.put(*covers.fit(mime, data, cfg.cover_embed_size)) if need_embed else None
                for r in need_embed:
                    snap = snapshot(r)
                    snap["cover"] = staging.write_track_cover(conn, r, tok)
                    snaps.append(snap)
                    changed[r["id"]] = {"cover": tok}
                if need_embed:
                    got.append("embedded")
                log_change(conn, "tag_edit", f"Workflow cover art: {a['album']}", snaps,
                           changes=changed, folder_covers=fcs)
            a["cover"] = " + ".join(got)

    # after: cleanup ---------------------------------------------------------
    async def cleanup(self, s: dict) -> None:
        from core import emptydirs
        from core.history import log_change
        found = await asyncio.to_thread(emptydirs.find, [self.folder])
        if not found:
            return
        if self.dry:
            self.notes.append(f"Would remove {len(found)} emptied folders")
            return
        moved, errors = await asyncio.to_thread(emptydirs.delete, [f["dir"] for f in found], [self.folder])
        if moved:
            with db() as conn:
                n = len(moved)
                log_change(conn, "delete_folders",
                           f"Workflow “{self.w['name']}”: removed {n} emptied folder{'s' if n != 1 else ''}",
                           [], files=moved)
            self.notes.append(f"Removed {len(moved)} emptied folders (to the trash)")
        for e in errors:
            self.notes.append(f"Not removed: {e['name']}: {e['error']}")

    # remember ---------------------------------------------------------------
    def remember(self) -> None:
        """Album folders handled (any outcome but waiting/error) are skipped until their files change."""
        now = time.time()
        with db() as conn:
            for a in self.albums:
                if a.get("outcome") in (None, WAITING, ERROR):
                    continue
                # Files written or moved changed; note them as they are now.
                paths = [r[0] for r in conn.execute(
                    f"SELECT path FROM tracks WHERE id IN ({','.join('?' * len(a['ids']))})", a["ids"])]
                sig, _ = _signature(paths)
                conn.execute("INSERT INTO workflow_seen (workflow_id, directory, signature, outcome, at)"
                             " VALUES (?, ?, ?, ?, ?) ON CONFLICT(workflow_id, directory) DO UPDATE SET"
                             " signature = excluded.signature, outcome = excluded.outcome, at = excluded.at",
                             (self.w["id"], a["directory"], sig, a["outcome"], now))


def _common(rows, field: str) -> str | None:
    vals = [r[field] for r in rows if r[field]]
    return max(set(vals), key=vals.count) if vals else None


# ─── Notifications ──────────────────────────────────────────────────────────

LABELS = {FILED: "filed", TAGGED: "tagged", UNCHANGED: "unchanged", REVIEW: "to review", SKIPPED: "skipped",
          NO_MATCH: "no match", HELD: "written, not moved", ERROR: "failed", WAITING: "still copying",
          "seen": "seen before"}


def summary_line(counts: dict) -> str:
    parts = [f"{counts[k]} {LABELS[k]}" for k in (FILED, TAGGED, UNCHANGED, REVIEW, HELD, SKIPPED, NO_MATCH,
                                                  ERROR, WAITING)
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
        if a.get("cover"):
            line += f" (cover: {a['cover']})"
        why = a.get("error") or "; ".join(a.get("reasons") or [])
        if why and a["outcome"] not in (FILED, TAGGED):
            line += f"\n   {why}"
        lines.append(line)
    lines += run.get("notes") or []
    if run.get("error"):
        lines.append(f"Error: {run['error']}")
    if public_url:
        lines.append(f"Report: {report_url(public_url, run['id'])}")
    return title, "\n".join(lines) or "Nothing to do."


def report_url(public_url: str, run_id: str) -> str:
    """The run's report in tggr (the page opens it from #run=<id>)."""
    return f"{public_url.rstrip('/')}/#run={run_id}"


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
        own = (_notify(w["steps"]) or {}).get("urls", "")
        own = secrets.unseal(own, "workflow notify urls") if own else ""
    return own or _load().notify_urls


def send(urls_text: str, title: str, body: str) -> tuple[int, str | None]:
    """Send through each Apprise URL in urls_text (one per line): (targets, error or None)."""
    urls = [u.strip() for u in (urls_text or "").splitlines() if u.strip() and not u.strip().startswith("#")]
    if not urls:
        return 0, "No notification targets: add some to the workflow, or default ones under Settings → Workflows"
    import apprise
    ap = apprise.Apprise()
    # user:p@ss@host: Apprise takes part of the password for the mail server.
    at = [u.split("://")[0] + "://…" for u in urls if "://" in u
          and u.split("://", 1)[1].split("/", 1)[0].split("?", 1)[0].count("@") > 1]
    if at:
        return len(urls), (f"An @ in a user name or password must be written %40: {', '.join(at)} "
                           "(else part of the password is taken for the server's name)")
    bad = [u.split("://")[0] + "://…" for u in urls if not ap.add(u)]
    if bad:
        return len(urls), f"Not a notification URL Apprise knows: {', '.join(bad)}"
    ok = ap.notify(title=title, body=body)
    return len(urls), None if ok else "Apprise couldn't deliver to at least one target (see tggr's log)"


def notify_run(run: dict | None, w: dict) -> None:
    step = _notify(w["steps"])
    if not run or not step or not wants(step["when"], run):
        return
    from api.config import _load
    title, body = report_text(run, _load().public_url)
    _, err = send(targets(get(w["id"]) or w), title, body)   # as saved: w may be the public copy
    if err:
        logger.warning("workflow %s notification: %s", w["name"], err)
        with db() as conn:
            notes = run["notes"] + [f"Notification not sent: {err}"]
            conn.execute("UPDATE workflow_runs SET notes = ? WHERE id = ?", (json.dumps(notes), run["id"]))
