from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from core import staging
from core.database import db
from core.tagger import TAG_FIELDS
from core.multivalue import MULTI_FIELDS, edit_values
from core.cleanup import SEPARATORS, found_separators, standardize
from core.nameparse import PatternError, compile_pattern, parse_path
from core.replaygain import RgError, measure as rg_measure, rg_tool
from core.tagger import RG_FIELDS, read_replaygain
from api.config import _load as load_settings, get_library_roots

router = APIRouter()


def _finish(conn, step: staging.Step, ids: list[int]) -> dict:
    """Record the staging step; with staging off, write it straight away."""
    step.save()
    summary = step.summary
    if load_settings().stage_changes:
        return {"staged": True}
    res = staging.apply(conn, ids, summary)
    return {"staged": False, "applied": res["applied"], "errors": res["errors"],
            "missing": res.get("missing", 0)}


def _rows(conn, ids: list[int]) -> list:
    rows = []
    for i in range(0, len(ids), 900):  # SQLite caps bound parameters
        chunk = ids[i:i + 900]
        ph = ",".join("?" * len(chunk))
        rows += conn.execute(f"SELECT * FROM tracks WHERE id IN ({ph})", chunk).fetchall()
    return rows


class TagUpdate(BaseModel):
    title: Optional[str] = None
    artist: Optional[str] = None
    album: Optional[str] = None
    album_artist: Optional[str] = None
    year: Optional[str] = None
    genre: Optional[str] = None
    track_number: Optional[str] = None
    disc_number: Optional[str] = None
    comment: Optional[str] = None
    composer: Optional[str] = None
    bpm: Optional[str] = None
    label: Optional[str] = None
    lyrics: Optional[str] = None
    compilation: Optional[str] = None
    mb_track_id: Optional[str] = None
    mb_artist_id: Optional[str] = None
    mb_album_id: Optional[str] = None
    mb_album_artist_id: Optional[str] = None
    mb_release_group_id: Optional[str] = None
    mb_release_track_id: Optional[str] = None


class BulkTagUpdate(BaseModel):
    track_ids: list[int]
    tags: TagUpdate


class ReplayGainRequest(BaseModel):
    track_ids: list[int]
    album_mode: bool = False


@router.get("/replaygain/status")
def replaygain_status():
    tool = rg_tool()
    return {"available": tool is not None, "tool": tool}


@router.post("/replaygain")
def scan_replaygain(req: ReplayGainRequest):
    """
    Measure ReplayGain and stage it. Each album (folder + album tag) is measured
    on its own; album gain only when the whole album is selected, else track gain.
    """
    if not req.track_ids:
        raise HTTPException(400, "No track IDs provided")
    if not rg_tool():
        raise HTTPException(400, "rsgain isn't installed")
    with db() as conn:
        rows = _rows(conn, req.track_ids)
        groups: dict[tuple, list] = {}
        for r in rows:
            groups.setdefault((r["directory"], r["album"] or ""), []).append(r)
        whole = {k: len(g) == conn.execute(
                    "SELECT COUNT(*) FROM tracks WHERE directory = ? AND COALESCE(album, '') = ?", k).fetchone()[0]
                 for k, g in groups.items()}
    # Measuring is slow: no database connection held meanwhile.
    values: dict[int, dict] = {}
    errors: list[dict] = []
    for k, g in groups.items():
        g = sorted(g, key=lambda r: r["path"])
        try:
            got = rg_measure([r["path"] for r in g], album=whole[k])
        except RgError as exc:
            errors.append({"name": k[1] or k[0].rsplit("/", 1)[-1], "error": str(exc)})
            continue
        values.update({r["id"]: got[r["path"]] for r in g})
    if not values:
        return {"measured": 0, "albums": 0, "errors": errors, "staged": False}
    with db() as conn:
        n = len(values)
        step = staging.Step(conn, f"ReplayGain for {n} track{'s' if n != 1 else ''}")
        for tid, v in values.items():
            row = conn.execute("SELECT path FROM tracks WHERE id = ?", (tid,)).fetchone()
            if not row:
                continue
            # What the file holds now, so Review shows it and undo restores it.
            cur = read_replaygain(row["path"])
            conn.execute(f"UPDATE tracks SET {', '.join(f'{f} = ?' for f in RG_FIELDS)} WHERE id = ?",
                         [*(cur[f] for f in RG_FIELDS), tid])
            row = conn.execute("SELECT * FROM tracks WHERE id = ?", (tid,)).fetchone()
            staging.stage(conn, row, v, step=step)
        res = _finish(conn, step, list(values))
    return {"measured": n, "albums": sum(1 for k in groups if whole[k] and any(r["id"] in values for r in groups[k])),
            "errors": errors, **res}


@router.patch("/{track_id}")
def update_track_tags(track_id: int, update: TagUpdate):
    updates = update.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(400, "No fields provided")

    with db() as conn:
        row = conn.execute(
            "SELECT * FROM tracks WHERE id = ?", (track_id,)
        ).fetchone()
        if not row:
            raise HTTPException(404, "Track not found")
        title = row["title"] or row["filename"]
        step = staging.Step(conn, f"Edited {{fields}} — {title}")
        staging.stage_edit(conn, row, updates, step)
        return {"ok": True, **_finish(conn, step, [track_id])}


class AutoNumber(BaseModel):
    track_ids: list[int]


class FindReplace(BaseModel):
    track_ids: list[int]
    field: str
    find: str
    replace: str = ""
    regex: bool = False             # the replacement can then use $1, ${name}, $0
    case_sensitive: bool = True
    preview: bool = False           # list the changes, stage nothing


@router.post("/autonumber")
def autonumber(req: AutoNumber):
    """Assign sequential track numbers to the selection, ordered by filename."""
    if not req.track_ids:
        raise HTTPException(400, "No track IDs provided")
    with db() as conn:
        rows = sorted(_rows(conn, req.track_ids), key=lambda r: r["filename"].lower())
        step = staging.Step(conn, f"Auto-numbered {len(rows)} tracks")
        for i, row in enumerate(rows, start=1):
            staging.stage_edit(conn, row, {"track_number": str(i)}, step)
        res = _finish(conn, step, [r["id"] for r in rows])
    return {"numbered": len(rows), **res}


@router.post("/find-replace")
def find_replace(req: FindReplace):
    """
    Replace text (or a regex, with capture groups and counters as in Rename
    files…) within one tag field across the selection. With preview, only the
    changes: [{id, name, before, after}].
    """
    from core import powerrename as pr

    if req.field not in TAG_FIELDS:
        raise HTTPException(400, "Invalid field")
    if not req.find:
        raise HTTPException(400, "Nothing to find")
    opts = pr.Options(find=req.find, regex=req.regex, case_sensitive=req.case_sensitive)
    try:
        pattern = pr.compile_search(opts)
        tpl = pr.parse_template(req.replace, req.regex)
    except pr.RenameError as exc:
        raise HTTPException(400, str(exc))
    changes = []
    with db() as conn:
        by_id = {r["id"]: r for r in _rows(conn, req.track_ids)}
        rows = [by_id[t] for t in dict.fromkeys(req.track_ids) if t in by_id]   # counters in selection order
        pending = staging.load(conn, [r["id"] for r in rows])
        for i, row in enumerate(rows):
            # Work on the value as staged, so edits build on each other.
            val = staging.effective(row, pending.get(row["id"]))[req.field]
            if not val:
                continue
            try:
                new_val = pr.substitute(val, pattern, tpl, i)
            except pr.RenameError as exc:
                raise HTTPException(400, str(exc))
            if new_val != val:
                changes.append((row, val, new_val))
        if req.preview:
            return {"changed": len(changes), "changes": [
                {"id": r["id"], "name": r["filename"], "before": b, "after": a} for r, b, a in changes]}
        step = staging.Step(conn, f"Find/replace “{req.find}” in {req.field}")
        for row, _, new_val in changes:
            staging.stage_edit(conn, row, {req.field: new_val}, step)
        res = _finish(conn, step, [r["id"] for r, _, _ in changes])
    return {"changed": len(changes), **res}


class Reorganize(BaseModel):
    track_ids: list[int]
    preview: bool = False           # list the moves, stage nothing
    extras: dict[str, bool] = {}    # source folder -> bring its other files (default: when the whole album moves)
    # Move to library: file into this library root instead of the file's own.
    # arrange "keep" = the same folders and names as now, under the new library;
    # "layout" = where that library's layout puts it (groups' layouts still win).
    library: Optional[str] = None
    arrange: str = "keep"
    # A file already at the destination: "leave" both where they are; "replace"
    # it (it goes to the trash, then this one moves in); "remove" this one, the
    # left-over (to the trash). Trash is undoable from History.
    on_clash: str = "leave"


@router.post("/reorganize")
def reorganize(req: Reorganize):
    """
    Move to layout: plan a move for each selected file to its layout (its
    groups', else its library's, else the rename template -- core/layout.py),
    relative to its own library root (core/fileops.py), and stage it --
    nothing moves until the staged changes are written. Uses the tags as staged.

    With preview, only the plan: {moves: [{id, from, to}], in_place, errors}.
    Applying stages exactly what the preview showed: a file whose destination
    another selected file also gets, or that is taken on disk, is left alone.

    Offered as Files → Move to layout… and as "Re-file selected" in the
    Quality panel's "Not in layout" view, both behind that preview. The old
    one-click Organize button was removed 2026-11-02: too easy to fire by accident.
    """
    from collections import Counter
    from pathlib import Path
    from core import groups as grp
    from core.layout import Layouts
    if not req.track_ids:
        raise HTTPException(400, "No track IDs provided")
    if req.on_clash not in ("leave", "replace", "remove"):
        raise HTTPException(400, "on_clash: leave, replace or remove")
    layouts = Layouts()
    roots = layouts.roots
    errors = []
    target = None
    if req.library is not None:
        target = next((r for r in roots if str(r) == os.path.normpath(req.library)), None)
        if target is None:
            raise HTTPException(400, "not a library: " + req.library)
        if req.arrange not in ("keep", "layout"):
            raise HTTPException(400, "arrange: keep or layout")
    with db() as conn:
        rows = _rows(conn, req.track_ids)
        found = {r["id"] for r in rows}
        errors += [{"id": t, "error": "not found"} for t in req.track_ids if t not in found]
        pending = staging.load(conn, list(found))
        staged_dirs = staging.load_dirs(conn)
        assigned = grp.members(conn, list(found))
        from core.layout import dest_discs, folder_discs
        from core.naming import disc_parts
        discs = folder_discs(conn, [r["directory"] for r in rows])

        def place(row, tags):
            if target is None:
                return staging.plan_path(row, tags, layouts.template(row["path"], assigned.get(row["id"], [])),
                                         roots, layouts.rules)
            return _in_library(row, target, req.arrange, roots, layouts, tags, assigned.get(row["id"], []))

        plan: list[tuple] = []          # (row, dest, tags)
        for row in rows:
            name = row["filename"]
            if staged_dirs and staging.moved_path(row["path"], staged_dirs):
                errors.append({"id": row["id"], "name": name, "error": "its folder is staged to move -- write that first"})
                continue
            tags = {**staging.effective(row, pending.get(row["id"])), "folder_discs": discs[row["directory"]]}
            try:
                plan.append((row, place(row, tags), tags))
            except (staging.PlanError, grp.LayoutConflict) as exc:
                errors.append({"id": row["id"], "name": name, "error": str(exc)})
        # {multi_disc} counts the discs of the folder a file lands in, not the one
        # it leaves: CD 2 moving in beside CD 1 is a two-disc folder there.
        there = dest_discs(conn, {r["id"]: (str(Path(d).parent), disc_parts(t.get("disc_number"))[0])
                                  for r, d, t in plan})
        replanned = []
        for row, dest, tags in plan:
            n = there.get(str(Path(dest).parent), 0)
            if n != tags["folder_discs"]:
                try:
                    dest = place(row, {**tags, "folder_discs": n})
                except (staging.PlanError, grp.LayoutConflict) as exc:
                    errors.append({"id": row["id"], "name": row["filename"], "error": str(exc)})
                    continue
            replanned.append((row, dest))
        plan = replanned
        taken = Counter(d for r, d in plan if d != r["path"])
        moves, in_place, clashes = [], [], []
        for row, dest in plan:
            if dest == row["path"]:
                in_place.append(row)
            elif taken[dest] > 1:
                errors.append({"id": row["id"], "name": row["filename"],
                               "error": f"{taken[dest]} selected files would land on {Path(dest).name}"})
            elif Path(dest).exists() and not staging._same(row["path"], dest):
                clashes.append((row, dest))
            else:
                moves.append((row, dest))
        if req.preview:
            clash_out = [{"id": r["id"], "name": r["filename"], "from": r["path"], "to": d} for r, d in clashes]
            from core import extras
            went = {r["path"]: d for r, d in moves}
            stay = {str(Path(o).parent) for o in went} | {str(Path(o).parent.parent) for o in went}
            left = staging.remaining(conn, stay)
            for o in went:                       # the moving ones don't stay
                left[str(Path(o).parent)] -= 1
            folders = [{**p.describe(), "bring": req.extras.get(p.src, p.whole)}
                       for p in extras.plan(went, left, staging.occupied(conn, went)) if p.items]
            return {"moves": [{"id": r["id"], "from": r["path"], "to": d} for r, d in moves],
                    "in_place": len(in_place), "errors": errors, "folders": folders, "clashes": clash_out}
        trashed = 0
        if clashes and req.on_clash == "leave":
            errors += [{"id": r["id"], "name": r["filename"], "error": "destination already exists"} for r, _ in clashes]
        elif clashes and req.on_clash == "remove":
            from api.library import trash_tracks
            from core import extras
            from core.fileops import prune_empty_dirs, root_for
            n = len(clashes)
            # A folder left with no track: its other files (cover, .lrc, .cue,
            # logs) go too, and then the folder -- as Delete files does.
            going = [r["id"] for r, _ in clashes]
            dirs = {r["directory"] for r, _ in clashes}
            stay = {d: conn.execute(f"SELECT COUNT(*) FROM tracks WHERE directory = ? AND id NOT IN "
                                    f"({','.join('?' * len(going))})", (d, *going)).fetchone()[0]
                    for d in dirs | {str(Path(d).parent) for d in dirs}}
            emptied = [p for p in extras.plan_delete(dirs, stay) if p.whole]
            trashed = trash_tracks(conn, [r for r, _ in clashes],
                                   f"Removed {n} left-over file{'s' if n != 1 else ''}: the same name was already where "
                                   f"{'they' if n != 1 else 'it'} would move (moved to trash)",
                                   loose=[src for p in emptied for src, _ in p.items])
            for p in emptied:
                prune_empty_dirs(p.src, root_for(p.src, roots) or Path(p.src).parent)
        elif clashes:                                   # replace
            from api.library import trash_tracks
            dests = [d for _, d in clashes]
            there = {r["path"]: r for r in conn.execute(
                f"SELECT * FROM tracks WHERE path IN ({','.join('?' * len(dests))})", dests)}
            n = len(dests)
            trashed = trash_tracks(conn, list(there.values()),
                                   f"Replaced {n} file{'s' if n != 1 else ''} by the ones moving in (moved to trash)",
                                   loose=[d for d in dests if d not in there])
            moves += [(r, d) for r, d in clashes if not Path(d).exists()]
            errors += [{"id": r["id"], "name": r["filename"], "error": "couldn't move what was there to the trash"}
                       for r, d in clashes if Path(d).exists()]
        where = f"to {target.name}" if target is not None else "to the layout"
        step = staging.Step(conn, f"Move {len(moves)} file{'s' if len(moves) != 1 else ''} {where}")
        for row in in_place:
            staging.stage(conn, row, new_path=None, step=step)
        for row, dest in moves:
            pick = req.extras.get(str(Path(row["path"]).parent))
            staging.stage(conn, row, new_path=dest, step=step, extras=None if pick is None else int(pick))
        res = _finish(conn, step, [r["id"] for r, _ in moves])
    moved = 0 if res["staged"] else res["applied"]
    return {"planned": len(moves), "moved": moved, "errors": errors + res.get("errors", []),
            "staged": res["staged"], "missing": res.get("missing", 0), "trashed": trashed}


def _in_library(row, target: Path, arrange: str, roots, layouts, tags: dict, groups: list) -> str:
    """Where a file goes in another library: its path relative to its own
    library, under `target` ("keep"), or where target's layout puts it."""
    from core.fileops import root_for
    if arrange == "keep":
        own = root_for(row["path"], roots)
        if own is None:
            raise staging.PlanError("not inside a library root")
        return str(target / Path(row["path"]).relative_to(own))
    there = {**dict(row), "path": str(target / row["filename"])}   # as if already in target
    return staging.plan_path(there, tags, layouts.template(there["path"], groups), roots, layouts.rules)


class MoveTo(BaseModel):
    track_ids: list[int]
    folder: str


@router.post("/move-to")
def move_to_folder(req: MoveTo):
    """Stage moving the selected files into a folder (drag and drop), names kept."""
    import os
    from core.fileops import root_for

    if not req.track_ids:
        raise HTTPException(400, "No track IDs provided")
    folder = os.path.normpath(req.folder)
    roots = get_library_roots()
    root = root_for(folder, roots)
    if root is None:
        raise HTTPException(400, "destination must be inside a library root")
    if not os.path.isdir(folder):
        raise HTTPException(400, "folder not found")
    planned: list[int] = []
    errors = []
    with db() as conn:
        rows = _rows(conn, req.track_ids)
        staged_dirs = staging.load_dirs(conn)
        step = staging.Step(conn, f"Move {len(rows)} file{'s' if len(rows) != 1 else ''} → {os.path.basename(folder)}")
        for row in rows:
            if staged_dirs and staging.moved_path(row["path"], staged_dirs):
                errors.append({"id": row["id"], "error": "its folder is staged to move -- write that first"})
                continue
            dest = os.path.join(folder, row["filename"])
            if dest == row["path"]:
                continue
            staging.stage(conn, row, new_path=dest, step=step)
            planned.append(row["id"])
        res = _finish(conn, step, planned)
    moved = 0 if res["staged"] else res["applied"]
    return {"planned": len(planned), "moved": moved, "errors": errors + res.get("errors", []),
            "staged": res["staged"], "missing": res.get("missing", 0)}


class BulkRename(BaseModel):
    track_ids: list[int]              # in list order (counters number in this order)
    find: str = ""
    replace: str = ""
    regex: bool = False
    case_sensitive: bool = False
    match_all: bool = True
    apply_to: str = "name"            # name | ext | both
    transform: str = "none"           # none | lower | upper | title | capitalize
    exclude: list[int] = []           # rows unticked in the preview


def _plan_renames(conn, req: BulkRename) -> list[dict]:
    """
    The PowerRename-style plan for each track: its current name (as staged),
    the new one, and whether it can be renamed. Raises HTTP 400 for a bad
    search or template.
    """
    import os
    from collections import Counter
    from core import powerrename as pr

    if req.apply_to not in ("name", "ext", "both"):
        raise HTTPException(400, "apply_to must be name, ext or both")
    if req.transform not in ("none", "lower", "upper", "title", "capitalize"):
        raise HTTPException(400, "unknown text formatting")
    opts = pr.Options(find=req.find, replace=req.replace, regex=req.regex,
                      case_sensitive=req.case_sensitive, match_all=req.match_all,
                      apply_to=req.apply_to, transform=req.transform)
    try:
        pattern = pr.compile_search(opts)
        tpl = pr.parse_template(req.replace, req.regex)
    except pr.RenameError as exc:
        raise HTTPException(400, str(exc))

    by_id = {r["id"]: r for r in _rows(conn, req.track_ids)}
    rows = [by_id[t] for t in dict.fromkeys(req.track_ids) if t in by_id]
    entries = staging.load(conn, [r["id"] for r in rows])
    dirs = staging.load_dirs(conn)
    items = []
    for i, row in enumerate(rows):
        cur = (entries.get(row["id"]) or {}).get("new_path") or row["path"]
        folder, name = os.path.split(cur)
        item = {"id": row["id"], "folder": folder, "old": name, "new": name, "status": "same", "message": None}
        items.append(item)
        if dirs and staging.moved_path(row["path"], dirs):
            item.update(status="error", message="its folder is staged to move -- write that first")
            continue
        try:
            new = pr.rename_one(name, opts, pattern, tpl, i)
        except pr.RenameError as exc:
            raise HTTPException(400, str(exc))
        item["new"] = new
        if new == name:
            continue
        problem = pr.check_name(new)
        if problem:
            item.update(status="error", message=problem)
            continue
        item["status"] = "rename"

    # Clashes: two files ending up with one name (case-insensitively -- the
    # share is SMB), or a name that's already taken on disk by another file.
    final = Counter((it["folder"], it["new"].lower()) for it in items if it["status"] != "error")
    moving_away = {os.path.join(it["folder"], it["old"]).lower(): it["id"]
                   for it in items if it["status"] == "rename"}
    for it in items:
        if it["status"] != "rename":
            continue
        target = os.path.join(it["folder"], it["new"])
        taker = moving_away.get(target.lower())
        if final[(it["folder"], it["new"].lower())] > 1:
            it.update(status="conflict", message="another file would get the same name")
        elif taker is not None and taker != it["id"]:
            it.update(status="conflict",
                      message="takes the name of another file being renamed -- do it in two passes")
        elif os.path.exists(target) and not _samefile(os.path.join(it["folder"], it["old"]), target):
            it.update(status="conflict", message="a file with that name already exists")
    return items


def _samefile(a: str, b: str) -> bool:
    import os
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


@router.post("/rename-preview")
def bulk_rename_preview(req: BulkRename):
    """Original and new name for each selected file -- nothing is staged."""
    from collections import Counter
    with db() as conn:
        items = _plan_renames(conn, req)
    counts = Counter(it["status"] for it in items)
    return {"items": items, "counts": dict(counts)}


@router.post("/rename")
def bulk_rename(req: BulkRename):
    """Stage the planned renames (minus excluded rows and anything flagged)."""
    import os
    skip = set(req.exclude)
    with db() as conn:
        items = _plan_renames(conn, req)
        todo = [it for it in items if it["status"] == "rename" and it["id"] not in skip]
        rows = {r["id"]: r for r in _rows(conn, [it["id"] for it in todo])}
        step = staging.Step(conn, f"Rename {len(todo)} file{'s' if len(todo) != 1 else ''}")
        for it in todo:
            staging.stage(conn, rows[it["id"]], new_path=os.path.join(it["folder"], it["new"]), step=step)
        res = _finish(conn, step, [it["id"] for it in todo])
    blocked = [it for it in items if it["status"] in ("conflict", "error")]
    return {"planned": len(todo), "skipped": len(blocked), "staged": res["staged"], "missing": res.get("missing", 0),
            "moved": 0 if res["staged"] else res["applied"], "errors": res.get("errors", [])}


@router.post("/bulk")
def bulk_update_tags(update: BulkTagUpdate):
    updates = update.tags.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(400, "No fields provided")

    with db() as conn:
        rows = _rows(conn, update.track_ids)
        found = {r["id"] for r in rows}
        errors = [{"id": t, "error": "not found"} for t in update.track_ids if t not in found]
        step = staging.Step(conn, f"Set {{fields}} on {len(rows)} tracks")
        for row in rows:
            staging.stage_edit(conn, row, updates, step)
        res = _finish(conn, step, list(found))
    return {"ok": True, **res, "errors": errors + res.get("errors", [])}


class ValueEdit(BaseModel):
    track_ids: list[int]
    field: str
    add: list[str] = []
    remove: list[str] = []


@router.post("/values")
def edit_tag_values(req: ValueEdit):
    """
    Add/remove values of a multi-value tag ("Folk; Celtic") per track, from
    each track's own (staged) value: adding puts it on every track that lacks
    it, removing takes it off wherever it is. Other values are kept.
    """
    if req.field not in MULTI_FIELDS:
        raise HTTPException(400, "Invalid field")
    add = [a.strip() for a in req.add if a.strip()]
    remove = [r.strip() for r in req.remove if r.strip()]
    if not add and not remove:
        raise HTTPException(400, "Nothing to add or remove")
    label = req.field.replace("_", " ").capitalize()
    changes = ", ".join([f"+{a}" for a in add] + [f"\u2212{r}" for r in remove])
    with db() as conn:
        rows = _rows(conn, req.track_ids)
        entries = staging.load(conn, [r["id"] for r in rows])
        todo = []
        for row in rows:
            old = staging.effective(row, entries.get(row["id"])).get(req.field) or ""
            new = edit_values(old, add, remove)
            if new != old:
                todo.append((row, new))
        if not todo:
            return {"ok": True, "changed": 0, "staged": load_settings().stage_changes, "errors": []}
        step = staging.Step(conn, f"{label} {changes} on {len(todo)} tracks")
        for row, new in todo:
            staging.stage_edit(conn, row, {req.field: new}, step)
        res = _finish(conn, step, [r["id"] for r, _ in todo])
    return {"ok": True, "changed": len(todo), **res, "errors": res.get("errors", [])}


class CleanupScope(BaseModel):
    field: str
    track_ids: Optional[list[int]] = None   # None = the whole library


class Standardize(CleanupScope):
    separators: list[str]
    keep: list[str] = []
    preview: bool = True


def _scope(conn, req: CleanupScope) -> list[tuple]:
    """(row, effective value) for every track in scope (as staged)."""
    if req.field not in MULTI_FIELDS:
        raise HTTPException(400, "Invalid field")
    rows = (_rows(conn, req.track_ids) if req.track_ids is not None
            else conn.execute("SELECT * FROM tracks").fetchall())
    entries = staging.load(conn, [r["id"] for r in rows])
    return [(r, staging.effective(r, entries.get(r["id"])).get(req.field) or "") for r in rows]


@router.post("/separators")
def find_separators(req: CleanupScope):
    """Which separators other than ';' the field's values use, with counts."""
    with db() as conn:
        counts: dict[str, int] = {}
        for _row, value in _scope(conn, req):
            if value:
                counts[value] = counts.get(value, 0) + 1
    return {"separators": found_separators(counts)}


@router.post("/standardize")
def standardize_separators(req: Standardize):
    """Rewrite the chosen separators as ';' -- preview, or stage as one step."""
    seps = [s for s in req.separators if s in SEPARATORS]
    if not seps:
        raise HTTPException(400, "No separators chosen")
    keep = set(req.keep)
    with db() as conn:
        todo, changes = [], {}
        for row, old in _scope(conn, req):
            new = standardize(old, seps, keep)
            if new != old:
                todo.append((row, new))
                c = changes.setdefault(old, {"old": old, "new": new, "tracks": 0})
                c["tracks"] += 1
        listed = sorted(changes.values(), key=lambda c: (-c["tracks"], c["old"].casefold()))
        if req.preview or not todo:
            return {"tracks": len(todo), "changes": listed}
        label = req.field.replace("_", " ")
        step = staging.Step(conn, f"Standardize {label} separators ({' '.join(seps)}) on {len(todo)} tracks")
        for row, new in todo:
            staging.stage_edit(conn, row, {req.field: new}, step)
        res = _finish(conn, step, [r["id"] for r, _ in todo])
    return {"tracks": len(todo), "changes": listed, **res, "errors": res.get("errors", [])}
class BoxNumbers(BaseModel):
    track_ids: Optional[list[int]] = None   # None = the whole library
    skip: list[list[str]] = []              # [directory, album] opted out in the preview
    preview: bool = True


@router.post("/box-numbers")
def box_numbers(req: BoxNumbers):
    """
    Box sets numbered straight through (1..119 over 5 discs): each track's
    disc and number as its MusicBrainz release has them ("2/5", "1/23").
    Preview lists the albums; otherwise stages one step.
    """
    from core import mbreleases
    with db() as conn:
        rows = (_rows(conn, req.track_ids) if req.track_ids is not None
                else conn.execute("SELECT * FROM tracks WHERE COALESCE(mb_album_id, '') != ''").fetchall())
        entries = staging.load(conn, [r["id"] for r in rows])
        eff = [staging.effective(r, entries.get(r["id"])) for r in rows]
        albums = mbreleases.straight_through(conn, eff)
        if req.preview:
            return {"albums": albums}
        skip = {tuple(k) for k in req.skip}
        by_id = {r["id"]: r for r in rows}
        todo = [(by_id[t["id"]], t) for a in albums if (a["directory"], a["album"]) not in skip for t in a["tracks"]]
        if not todo:
            return {"albums": albums, "tracks": 0, "staged": load_settings().stage_changes, "errors": []}
        n_albums = len({(r["directory"], r["album"]) for r, _ in todo})
        step = staging.Step(conn, f"Disc and track numbers from MusicBrainz on {len(todo)} tracks ({n_albums} albums)")
        for row, t in todo:
            staging.stage_edit(conn, row, {"disc_number": t["new_disc"], "track_number": t["new_track"]}, step)
        res = _finish(conn, step, [r["id"] for r, _ in todo])
    return {"albums": albums, "tracks": len(todo), **res, "errors": res.get("errors", [])}


class NameParse(BaseModel):
    track_ids: list[int]
    pattern: str
    exclude: list[int] = []     # opted out in the preview


def _parse_names(conn, req: NameParse) -> tuple[list, list[dict]]:
    try:
        compiled = compile_pattern(req.pattern)
    except PatternError as exc:
        raise HTTPException(400, str(exc))
    rows = sorted(_rows(conn, req.track_ids), key=lambda r: r["path"])
    entries = staging.load(conn, [r["id"] for r in rows])
    out = []
    for row in rows:
        eff = staging.effective(row, entries.get(row["id"]))
        tags = parse_path(row["path"], compiled)
        changes = {k: v for k, v in (tags or {}).items() if (eff.get(k) or "") != v}
        out.append({"id": row["id"], "path": row["path"], "matched": tags is not None,
                    "tags": tags or {}, "changes": changes})
    return rows, out


@router.post("/parse-preview")
def parse_names_preview(req: NameParse):
    """What a file-name pattern would set on each track (current values alongside)."""
    with db() as conn:
        _rows_, items = _parse_names(conn, req)
    return {"items": items[:1000], "total": len(items),
            "matched": sum(i["matched"] for i in items),
            "changing": sum(bool(i["changes"]) for i in items)}


@router.post("/parse")
def parse_names(req: NameParse):
    """Stage the tags a file-name pattern reads, as one step."""
    skip = set(req.exclude)
    with db() as conn:
        rows, items = _parse_names(conn, req)
        by_id = {r["id"]: r for r in rows}
        todo = [i for i in items if i["changes"] and i["id"] not in skip]
        if not todo:
            return {"ok": True, "changed": 0, "staged": load_settings().stage_changes, "errors": []}
        step = staging.Step(conn, f"Tags from file names ({req.pattern.strip()}) on {len(todo)} tracks")
        for i in todo:
            staging.stage_edit(conn, by_id[i["id"]], i["changes"], step)
        res = _finish(conn, step, [i["id"] for i in todo])
    return {"ok": True, "changed": len(todo), **res, "errors": res.get("errors", [])}


class AlbumMerge(BaseModel):
    track_ids: list[int]
    target: Optional[str] = None        # group key whose folder files move into (default: the biggest)
    order: list[str] = []               # group keys in disc order (default: as listed)
    album: Optional[str] = None         # the merged album's tags; None/"" = leave as is
    album_artist: Optional[str] = None
    year: Optional[str] = None
    discs: str = "keep"                 # keep | per_album
    move: bool = False
    preview: bool = True


def _merge_plan(conn, req: AlbumMerge) -> dict:
    """Group the selection into albums and plan each track's tags and path."""
    import os

    rows = _rows(conn, req.track_ids)
    entries = staging.load(conn, [r["id"] for r in rows])
    staged_dirs = staging.load_dirs(conn)
    groups: dict[str, dict] = {}
    for row in rows:
        eff = staging.effective(row, entries.get(row["id"]))
        album, aa = eff.get("album") or "", eff.get("album_artist") or ""
        key = "\n".join((row["directory"], album, aa))
        g = groups.setdefault(key, {"key": key, "directory": row["directory"], "album": album,
                                    "album_artist": aa, "artists": set(), "years": set(),
                                    "discs": set(), "rows": []})
        g["artists"].add(eff.get("artist") or "")
        g["years"].add(eff.get("year") or "")
        g["discs"].add(_disc(eff.get("disc_number")))
        g["rows"].append((row, eff))
    listed = sorted(groups.values(), key=lambda g: (g["directory"].casefold(), g["album"].casefold()))
    order = [groups[k] for k in req.order if k in groups] + [g for g in listed if g["key"] not in req.order]
    if len(order) < 2:
        raise HTTPException(400, "Select tracks from at least two albums")
    # Default target: the album with the most tracks (ties: the first listed).
    target = groups.get(req.target) or max(order, key=lambda g: len(g["rows"]))

    disc_map, nxt = {}, 1
    for g in order:
        for d in sorted(g["discs"]):
            disc_map[(g["key"], d)] = str(nxt)
            nxt += 1

    tags_set = {k: v.strip() for k, v in (("album", req.album), ("album_artist", req.album_artist),
                                          ("year", req.year)) if v and v.strip()}
    plan, clashes, taken = [], [], set()
    for g in order:
        for row, eff in sorted(g["rows"], key=lambda re_: (_disc(re_[1].get("disc_number")),
                                                          _num(re_[1].get("track_number")), re_[0]["filename"])):
            tags = {k: v for k, v in tags_set.items() if (eff.get(k) or "") != v}
            if req.discs == "per_album":
                d = disc_map[(g["key"], _disc(eff.get("disc_number")))]
                if (eff.get("disc_number") or "") != d:
                    tags["disc_number"] = d
            new_path = None
            if req.move and g["directory"] != target["directory"]:
                dest = os.path.join(target["directory"], row["filename"])
                why = None
                if staged_dirs and staging.moved_path(row["path"], staged_dirs):
                    why = "its folder is staged to move"
                elif dest in taken or (os.path.exists(dest) and not _samefile(dest, row["path"])):
                    why = "a file with this name is already there"
                if why:
                    clashes.append({"id": row["id"], "filename": row["filename"], "error": why})
                else:
                    new_path = dest
                    taken.add(dest)
            if tags or new_path:
                plan.append({"row": row, "tags": tags, "new_path": new_path, "group": g["key"]})

    def summary(g):
        return {"key": g["key"], "directory": g["directory"], "album": g["album"],
                "album_artist": g["album_artist"], "tracks": len(g["rows"]),
                "artists": sorted(a for a in g["artists"] if a)[:5],
                "year": next((y for y in sorted(g["years"]) if y), ""),
                "discs": sorted(g["discs"]),
                "new_discs": [disc_map[(g["key"], d)] for d in sorted(g["discs"])]}
    return {"groups": [summary(g) for g in order], "target": target["key"], "plan": plan,
            "clashes": clashes}


def _disc(v) -> int:
    n = _num(v)
    return n if n > 0 else 1


def _num(v) -> int:
    try:
        return int(str(v or "").split("/")[0])
    except ValueError:
        return 0


@router.post("/merge-albums")
def merge_albums(req: AlbumMerge):
    """
    Make the selected tracks one album: the chosen album / album artist / year
    on every track, discs optionally renumbered album by album (1..n in the
    order given), files optionally moved into the target album's folder.
    Preview, or stage it all as one step.
    """
    if req.discs not in ("keep", "per_album"):
        raise HTTPException(400, "discs must be keep or per_album")
    with db() as conn:
        p = _merge_plan(conn, req)
        out = {"groups": p["groups"], "target": p["target"], "clashes": p["clashes"],
               "tracks": len(p["plan"]), "moves": sum(1 for x in p["plan"] if x["new_path"])}
        if req.preview or not p["plan"]:
            return out
        name = (req.album or "").strip() or next(g["album"] for g in p["groups"] if g["key"] == p["target"])
        step = staging.Step(conn, f"Merge {len(p['groups'])} albums into {name or '(no album)'} ({len(p['plan'])} tracks)")
        for x in p["plan"]:
            if x["tags"]:
                staging.stage_edit(conn, x["row"], x["tags"], step)
            if x["new_path"]:
                staging.stage(conn, x["row"], new_path=x["new_path"], step=step)
        res = _finish(conn, step, [x["row"]["id"] for x in p["plan"]])
    return {**out, **res, "errors": res.get("errors", [])}


# ─── Fill album tags ───────────────────────────────────────────────────────────
# Some tracks of an album carry its album-level tags and others don't (and
# MusicBrainz has nothing to fill them from). Within each folder of the
# selection, copy each album-level tag from the tracks that have it to the ones
# where it is EMPTY, and cover art to the tracks with none. Never overwrites.
# Where the tracks disagree, the most common value is offered and the others
# are listed to pick from.

FILL_FIELDS = ("album", "album_artist", "year", "genre", "label", "compilation",
               "mb_album_id", "mb_album_artist_id", "mb_release_group_id")


class AlbumFill(BaseModel):
    track_ids: list[int]
    # "<directory>\n<field>" -> chosen value; absent = the most common one
    choices: dict[str, str] = {}
    # "<directory>\n<field>" rows the user switched off
    skip: list[str] = []
    preview: bool = True


def _fill_plan(conn, req: AlbumFill) -> dict:
    rows = _rows(conn, req.track_ids)
    entries = staging.load(conn, [r["id"] for r in rows])
    folders: dict[str, list] = {}
    for row in rows:
        folders.setdefault(row["directory"], []).append((row, staging.effective(row, entries.get(row["id"]))))
    out, per_track, covers_plan = [], {}, []
    for directory in sorted(folders, key=str.casefold):
        tracks = folders[directory]
        cov = _cover_row(directory, tracks, req)
        if cov:
            row, plan = cov
            out.append(row)
            if plan:
                covers_plan.append(plan)
        for field in FILL_FIELDS:
            counts: dict[str, int] = {}
            empty = []
            for row, eff in tracks:
                v = (eff.get(field) or "").strip()
                if v:
                    counts[v] = counts.get(v, 0) + 1
                else:
                    empty.append(row)
            if not counts or not empty:
                continue
            ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].casefold()))
            key = f"{directory}\n{field}"
            value = req.choices.get(key) if req.choices.get(key) in counts else ranked[0][0]
            on = key not in req.skip
            out.append({"key": key, "directory": directory, "field": field, "value": value,
                        "values": [{"value": v, "count": n} for v, n in ranked],
                        "fill": len(empty), "of": len(tracks), "on": on})
            if on:
                for row in empty:
                    per_track.setdefault(row["id"], (row, {}))[1][field] = value
    return {"rows": out, "plan": list(per_track.values()), "covers": covers_plan}


def _cover_row(directory: str, tracks: list, req: AlbumFill):
    """The folder's Cover row: tracks without embedded art get the most common
    embedded image (or the folder's image when no track has one)."""
    import hashlib
    from core import covers as covers_mod
    from core.tagger import image_size, read_cover
    have: dict[str, dict] = {}            # image hash -> {mime, data, ids}
    empty = []
    for row, _eff in tracks:
        art = read_cover(row["path"]) if row["has_cover"] != 0 else None
        if art:
            h = hashlib.sha1(art[1]).hexdigest()
            have.setdefault(h, {"mime": art[0], "data": art[1], "ids": []})["ids"].append(row["id"])
        else:
            empty.append(row)
    if not empty:
        return None
    options = []                          # (value, count, mime, data, label)
    for h, v in sorted(have.items(), key=lambda kv: -len(kv[1]["ids"])):
        options.append((str(v["ids"][0]), len(v["ids"]), v["mime"], v["data"], "embedded"))
    if not options:
        f = covers_mod.read_folder(directory)
        if not f:
            return None
        options.append(("folder", 0, f[1], f[2], f[0].name))
    key = f"{directory}\ncover"
    chosen = next((o for o in options if o[0] == req.choices.get(key)), options[0])
    on = key not in req.skip

    def desc(o):
        w, hgt = image_size(o[3])
        size = f"{w}×{hgt} · " if w else ""
        return f"{size}{max(1, len(o[3]) // 1024)} KB" + ("" if o[4] == "embedded" else f" · {o[4]}")
    row = {"key": key, "directory": directory, "field": "cover", "value": chosen[0],
           "values": [{"value": o[0], "count": o[1], "label": desc(o),
                       # a track the thumbnail URL can show it from
                       "thumb": int(o[0]) if o[0] != "folder" else empty[0]["id"]} for o in options],
           "fill": len(empty), "of": len(tracks), "on": on}
    return row, ({"rows": empty, "mime": chosen[2], "data": chosen[3]} if on else None)


@router.post("/fill-album")
def fill_album(req: AlbumFill):
    """
    Copy album-level tags (album, album artist, year, genre, label, compilation,
    MusicBrainz album IDs) within each folder from the tracks that have them to
    the tracks where they are empty; cover art to the tracks with none. Staged
    as one step.
    """
    with db() as conn:
        p = _fill_plan(conn, req)
        touched = {row["id"] for row, _ in p["plan"]} | {r["id"] for c in p["covers"] for r in c["rows"]}
        out = {"rows": p["rows"], "tracks": len(touched),
               "cover_tracks": sum(len(c["rows"]) for c in p["covers"])}
        if req.preview or not touched:
            return out
        # Tags and covers in one step; covers only into tracks with none.
        from core import covers as covers_mod
        size = load_settings().cover_embed_size
        step = staging.Step(conn, f"Fill album tags on {len(touched)} tracks")
        for row, tags in p["plan"]:
            staging.stage_edit(conn, row, tags, step)
        for c in p["covers"]:
            for r in c["rows"]:
                covers_mod.stage_track(conn, r, c["mime"], c["data"], size, step)
        res = _finish(conn, step, list(touched))
    return {**out, **res, "errors": res.get("errors", [])}
