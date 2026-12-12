from __future__ import annotations

import datetime

import json
import uuid
from collections import OrderedDict
import os
import re
import shutil
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel
from fastapi.responses import PlainTextResponse

from core.config import settings
from core.retention import remove_trash_item, trash_entry
from core.database import db
from core import duplicates, groups as grp, layout, lyricsgroups, lyricsjob, mblookups, search, sourcelinks, staging
from core.multivalue import MULTI_FIELDS, split_values
from core.history import STAGEABLE, log_change, snapshot, list_changes, undo_change

router = APIRouter()

def _blank(col: str) -> str:
    return f"({col} IS NULL OR {col} = '')"


_NO_FOLDER = "directory NOT IN (SELECT directory FROM folder_covers)"

_ISSUE_CLAUSES: dict[str, str] = {
    "missing_title":        "(title IS NULL OR title = '')",
    "missing_artist":       "(artist IS NULL OR artist = '')",
    "missing_album":        "(album IS NULL OR album = '')",
    "missing_year":         "(year IS NULL OR year = '')",
    "missing_genre":        "(genre IS NULL OR genre = '')",
    "missing_track_number": "(track_number IS NULL OR track_number = '')",
    "missing_album_artist": "(album_artist IS NULL OR album_artist = '')",
    # No lyrics, and LRCLIB hasn't called it instrumental (core/lyricsjob.py).
    "missing_lyrics": lyricsjob.MISSING,
    # Path differs from where its layout puts it (core/layout.py).
    "not_in_layout": f"layout_path({layout.SQL_ARGS}) != path",
    # Same recording more than once / same album in several folders
    # (core/duplicates.py; refresh() first).
    "duplicate_tracks": "dup_rank(id) IS NOT NULL",
    "duplicate_albums": "dup_album(directory) IS NOT NULL",
    # Cover art (core/covers.py): embedded (has_cover) and the folder's image.
    "covers_none":   f"COALESCE(has_cover, 0) = 0 AND {_NO_FOLDER}",
    "covers_no_folder": _NO_FOLDER,
    "covers_no_tracks": "COALESCE(has_cover, 0) = 0",
    "covers_both":   f"has_cover = 1 AND NOT {_NO_FOLDER}",
    "covers_oversized": "",          # from the size settings: _issue_clause()
    # MusicBrainz IDs (what Lidarr matches on). No album ID: never matched. The rest:
    # matched, but missing what Lidarr also uses, or one folder holding several releases.
    "mb_no_album": _blank("mb_album_id"),
    "mb_no_release_group": f"NOT {_blank('mb_album_id')} AND {_blank('mb_release_group_id')}",
    "mb_track_ids": f"NOT {_blank('mb_album_id')} AND ({_blank('mb_track_id')} OR {_blank('mb_release_track_id')})",
    "mb_mixed_album": "directory IN (SELECT directory FROM tracks WHERE COALESCE(mb_album_id, '') != ''"
                      " GROUP BY directory HAVING COUNT(DISTINCT mb_album_id) > 1)",
    # What the CD ripper recorded (griflab tools/cd-ripper): named by a near
    # match on the table of contents (check it), or cdparanoia had trouble.
    "rip_near": "rip_match = 'near'",
    "rip_trouble": "COALESCE(rip_quality, '') NOT IN ('', 'clean')",
    # Album sources (core/sourcelinks.py): a search match waiting for you, and
    # no cover where no source has the album (its ⚙: looked up, nothing found).
    "src_unconfirmed": sourcelinks.UNCONFIRMED_SQL,
    "covers_no_source": "",          # from the view settings: _base_clause()
    # In two groups whose layouts differ (core/groups.py): can't be re-filed.
    "group_layout_conflict": f"group_layout_conflict({layout.GROUP_IDS_SQL})",
    # Lacks tracks its MusicBrainz release has (core/mbreleases.py; refresh() first).
    "missing_tracks": "album_short(directory, album)",
}


def _refresh_for(key: str, conn=None) -> None:
    """Checks whose SQL reads a computed result: bring it up to date first."""
    from core import mbreleases
    fn = duplicates.refresh if key.startswith("duplicate_") else mbreleases.refresh if key == "missing_tracks" else None
    if fn is None:
        return
    if conn is not None:
        fn(conn)
    else:
        with db() as c:
            fn(c)


def _issue_clause(key: str, gs: list[dict] | None = None) -> str:
    """The SQL for an issue, without the tracks a group turns the check off for (core/groups.py)."""
    off = grp.excluded_sql(key, gs)
    base = _base_clause(key)
    return base if off == "0" else f"({base} AND NOT {off})"


def _base_clause(key: str) -> str:
    """The SQL for an issue; oversized cover art depends on the size settings."""
    if key not in ("covers_oversized", "missing_lyrics", "mb_no_album", "covers_no_source"):
        return _ISSUE_CLAUSES[key]
    from api.config import _load
    cfg = _load()
    day = lambda d: datetime.datetime.fromisoformat(d).timestamp() if d else None  # noqa: E731
    if key == "missing_lyrics":
        return lyricsjob.missing_sql(cfg.lyrics_view_instrumental, cfg.lyrics_view_not_found,
                                     day(cfg.lyrics_view_not_found_before))
    if key == "mb_no_album":
        return mblookups.no_album_sql(_ISSUE_CLAUSES[key], cfg.mb_view_not_found, day(cfg.mb_view_not_found_before))
    if key == "covers_no_source":
        return sourcelinks.no_source_sql(_ISSUE_CLAUSES["covers_none"], cfg.sources_view_not_found,
                                         day(cfg.sources_view_not_found_before))
    parts = []
    if cfg.cover_embed_size:
        parts.append(f"MAX(COALESCE(cover_width, 0), COALESCE(cover_height, 0)) > {int(cfg.cover_embed_size)}")
    if cfg.cover_folder_size:
        parts.append("directory IN (SELECT directory FROM folder_covers"
                     f" WHERE MAX(COALESCE(width, 0), COALESCE(height, 0)) > {int(cfg.cover_folder_size)})")
    return f"({' OR '.join(parts)})" if parts else "0"


def _row(row) -> dict:
    return dict(row)


def _tracks(conn, rows) -> list[dict]:
    """
    Track rows as dicts, each with its staged changes (or null). A track under
    a staged folder move gets that folder's destination as its new path.
    """
    import os
    entries = staging.load(conn, [r["id"] for r in rows])
    dirs = staging.load_dirs(conn)
    layouts = layout.Layouts()
    ids = [r["id"] for r in rows]
    assigned, looked = grp.members(conn, ids), lyricsgroups.lookups(conn, ids)
    gs = grp.groups()
    names = {g["id"]: g["name"] for g in gs}
    # Folders with a cover image (the list's quality dot: cover art in the folder or the file).
    dirs_shown = list({r["directory"] for r in rows})
    with_cover = {r[0] for r in conn.execute(
        f"SELECT directory FROM folder_covers WHERE directory IN ({','.join('?' * len(dirs_shown))})",
        dirs_shown)} if dirs_shown else set()
    writable: dict[str, bool] = {}
    present: dict[str, set] = {}   # folder -> file names on disk (missing-file flag)
    dups = _duplicate_marks(conn, ids)
    discs = layout.folder_discs(conn, dirs_shown)       # for {multi_disc}
    out = []
    for r in rows:
        e = entries.get(r["id"])
        moved = staging.moved_path(r["path"], dirs) if dirs else None
        if moved:
            e = {**(e or {"tags": {}}), "new_path": moved, "via_folder": True}
        d = r["directory"]
        if d not in writable:
            writable[d] = os.access(d, os.W_OK)
            try:                     # one listing per folder, not a stat per file
                present[d] = set(os.listdir(d))
            except OSError:
                present[d] = set()
        where = layouts.expected({**dict(r), "folder_discs": discs.get(d, 0)}, assigned.get(r["id"], []))
        out.append({**dict(r), "staged": e, "read_only": not writable[d],
                    "missing": r["filename"] not in present[d],
                    "folder_cover": d in with_cover,
                    # where its layout puts it, when that's elsewhere
                    "layout_path": where if where != r["path"] else None,
                    "groups": [names[g] for g in assigned.get(r["id"], []) if g in names],
                    # Quality checks its groups turn off: the dot skips them (frontend quality.ts)
                    "quality_off": grp.quality_off(gs, assigned.get(r["id"], [])),
                    "lyrics_lookup": looked.get(r["id"]),
                    "duplicate": dups.get(r["id"])})
    return out


def _duplicate_marks(conn, ids: list[int]) -> dict[int, dict]:
    """The list's ⧉ mark: each shown track's duplicates (unless the check is switched off: it's slow)."""
    from api.config import _load
    if not ids or "duplicate_tracks" in _load().quality_off:
        return {}
    duplicates.refresh(conn)
    marks = duplicates.info(ids)
    others = sorted({o for m in marks.values() for o in m["others"]})
    where = {r["id"]: r for r in _rows_chunked(conn, others)} if others else {}
    for m in marks.values():
        m["others"] = [{k: where[o][k] for k in ("id", "path", "format", "bitrate")}
                       for o in m["others"] if o in where]
    return marks


# Tags the sidebar can browse by (Tags panel: tag -> values).
BROWSE_FIELDS = ("artist", "album_artist", "album", "genre", "year", "composer")

def _path_filters(path: Optional[str]) -> tuple[list[str], list]:
    """A node of the Tags tree: JSON [[field, value], ...], each step narrowing the last."""
    if not path:
        return [], []
    try:
        steps = json.loads(path)
        assert isinstance(steps, list) and all(
            isinstance(s, list) and len(s) == 2 and s[0] in BROWSE_FIELDS and isinstance(s[1], str) for s in steps)
    except (ValueError, AssertionError):
        raise HTTPException(400, "Bad path")
    clauses, params = [], []
    for field, value in steps:   # field is whitelisted, so safe to interpolate
        if value == "":
            clauses.append(_blank(field))
        else:
            clauses.append(f"has_value({field}, ?)")
            params.append(value)
    return clauses, params


# Same rule as the UI's quality dot (frontend/src/quality.ts).
_POOR = f"({_blank('title')} OR {_blank('artist')})"
_FAIR = f"(NOT {_POOR} AND ({_blank('album')} OR {_blank('year')} OR {_blank('track_number')}))"
_QUALITY = {"poor": _POOR, "fair": _FAIR, "good": f"(NOT {_POOR} AND NOT {_FAIR})"}

# Sortable columns -> SQL. Numbers sort as numbers; title falls back to the
# file name like the table does; "source" is the folder.
_SORT = {
    "title": "COALESCE(NULLIF(title, ''), filename) COLLATE NOCASE",
    **{c: f"{c} COLLATE NOCASE" for c in ("artist", "album", "album_artist", "genre", "composer", "format")},
    **{c: f"CAST({c} AS INTEGER)" for c in ("year", "track_number", "disc_number", "bpm")},
    **{c: c for c in ("bitrate", "sample_rate", "channels", "duration")},
    "source": "directory COLLATE NOCASE",
    "first_scanned": "first_scanned_at",
    "cover": "COALESCE(cover_bytes, 0)",
    # none < plain < synced ("[mm:ss" timestamps)
    "has_lyrics": f"CASE WHEN {_blank('lyrics')} THEN 0 WHEN lyrics GLOB '*[[][0-9][0-9]:[0-9][0-9]*' THEN 2 ELSE 1 END",
}


class View:
    """The track list's filters + sort, shared by listing, export and select-all."""

    def __init__(
        self,
        directory: Optional[str] = None,
        artist: Optional[str] = None,
        album: Optional[str] = None,
        issue: Optional[str] = None,
        tag: Optional[str] = None,
        value: Optional[str] = None,
        q: Optional[str] = None,
        q_mode: Optional[str] = None,
        format: Optional[str] = None,
        quality: Optional[str] = None,
        sort: Optional[str] = None,
        sort_dir: str = "asc",
        path: Optional[str] = None,
        issues: Optional[str] = None,
        sel: Optional[str] = None,
        group: Optional[str] = None,
        in_groups: Optional[str] = None,
        has: Optional[str] = None,
    ):
        self.directory, self.artist, self.album, self.issue = directory, artist, album, issue
        self.tag, self.value, self.q, self.q_mode = tag, value, q, q_mode
        self.format, self.quality, self.sort, self.sort_dir = format, quality, sort, sort_dir
        self.path = path
        # The filter bar: comma-separated, each issue/has ANDed, formats and qualities ORed.
        self.issues = [k for k in (issues or "").split(",") if k in _ISSUE_CLAUSES]
        self.has = [k for k in (has or "").split(",") if k in _HAS]
        # "Selected only": a selection the page handed over (POST /selection).
        self.sel = _SELECTIONS.get(sel, []) if sel else None    # unknown (a restart): nothing
        # The Groups tab: one group's tracks, "*" any group's, "-" those in none.
        self.group = group
        # The filter bar: in any of these groups.
        self.in_groups = [g for g in (in_groups or "").split(",") if g]


# Selections handed over for a "Selected only" view: token -> track ids. Kept in
# memory (newest few): a restart just ends the view.
_SELECTIONS: "OrderedDict[str, list[int]]" = OrderedDict()
_SELECTIONS_KEPT = 20


class SelectionIds(BaseModel):
    ids: list[int]


# "Has" filters.
_HAS = {
    "lyrics": f"NOT {_blank('lyrics')}",
    "staged": "id IN (SELECT track_id FROM staged)",
    # Lyrics lookups (core/lyricsjob.py): never tried (or it errored), tried and
    # nothing found, and nothing found long enough ago to be worth another try.
    "lookup_none": f"NOT {lyricsjob.not_found_sql()}",
    "lookup_missed": lyricsjob.not_found_sql(),
    "lookup_due": "",                  # from Settings: _has_clause()
}


def _has_clause(key: str) -> str:
    if key != "lookup_due":
        return _HAS[key]
    from api.config import _load
    cutoff = lyricsjob.retry_cutoff(_load().lyrics_retry_days)
    return lyricsjob.not_found_sql(cutoff) if cutoff is not None else "0"


def _track_filters(v: View) -> tuple[str, list, str]:
    """Build the shared WHERE clause + ORDER BY used by listing and export."""
    clauses, params = [], []
    if v.q:
        from api.config import _load as load_settings
        fields = search.fields(load_settings().search_fields)
        mode = v.q_mode if v.q_mode in search.MODES else "words"
        if mode == "words" and set(fields) <= set(search.FTS_FIELDS):
            if search.terms(v.q):
                clauses.append("id IN (SELECT rowid FROM tracks_fts WHERE tracks_fts MATCH ?)")
                params.append(_fts_query(v.q, fields))
        elif mode != "words" or search.terms(v.q):
            try:
                search.compile_query(mode, v.q)
            except re.error as exc:
                raise HTTPException(400, f"Bad regex: {exc}")
            clauses.append(f"q_match(?, ?, {', '.join(fields)})")
            params.extend([mode, v.q])
    if v.tag in BROWSE_FIELDS and v.value is not None:
        # `tag` is whitelisted, so it is safe to interpolate.
        if v.value == "":
            clauses.append(_blank(v.tag))
        else:  # one of its ';'-separated values (core/multivalue.py)
            clauses.append(f"has_value({v.tag}, ?)")
            params.append(v.value)
    path_clauses, path_params = _path_filters(v.path)
    clauses += path_clauses
    params += path_params
    if v.directory:
        clauses.append("(directory = ? OR substr(directory, 1, ?) = ?)")
        params.extend([v.directory, len(v.directory) + 1, v.directory + "/"])
    if v.artist is not None:
        if v.artist == "":
            clauses.append(_blank("artist"))
        else:
            clauses.append("has_value(artist, ?)")
            params.append(v.artist)
    if v.album:
        clauses.append("album = ?")
        params.append(v.album)
    if v.issue and v.issue in _ISSUE_CLAUSES:
        _refresh_for(v.issue)
        clauses.append(_issue_clause(v.issue))
    if v.group == "*":
        clauses.append("id IN (SELECT track_id FROM group_members)")
    elif v.group == "-":
        clauses.append("id NOT IN (SELECT track_id FROM group_members)")
    elif v.group:
        clauses.append("id IN (SELECT track_id FROM group_members WHERE group_id = ?)")
        params.append(v.group)
    if v.in_groups:
        clauses.append(f"id IN (SELECT track_id FROM group_members WHERE group_id IN ({', '.join('?' * len(v.in_groups))}))")
        params.extend(v.in_groups)
    if v.sel is not None:
        clauses.append("id IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(v.sel))
    for key in v.issues:
        _refresh_for(key)
        clauses.append(_issue_clause(key))
    clauses += [_has_clause(k) for k in v.has]
    formats = [f for f in (v.format or "").split(",") if f]
    if formats:
        clauses.append(f"format IN ({', '.join('?' * len(formats))})")
        params.extend(formats)
    qualities = [_QUALITY[q] for q in (v.quality or "").split(",") if q in _QUALITY]
    if qualities:
        clauses.append("(" + " OR ".join(qualities) + ")")
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""

    if v.sort in _SORT:
        col = _SORT[v.sort]
        direction = "DESC" if v.sort_dir == "desc" else "ASC"
        # Blanks last either way (title never is: it falls back to the file
        # name), then a stable tiebreak.
        blanks = "" if v.sort in ("title", "has_lyrics", "cover") else _blank("directory" if v.sort == "source" else v.sort) + ", "
        order = f"ORDER BY {blanks}{col} {direction}, directory, path"
    elif v.issue == "duplicate_tracks":
        # Each group together, in the order the duplicates dialog lists them
        order = "ORDER BY dup_rank(id), path"
    elif v.issue == "duplicate_albums":
        order = "ORDER BY dup_album(directory), directory, CAST(disc_number AS INTEGER), CAST(track_number AS INTEGER), filename"
    else:
        # Disc/track numbers are text tags ("10", "2/12"): sort them as numbers.
        order = ("ORDER BY directory, CAST(disc_number AS INTEGER), "
                 "CAST(track_number AS INTEGER), filename")

    return where, params, order


ISSUE_KEYS = [*_ISSUE_CLAUSES, "missing_files"]
# For the landing page's "to do" list (the UI has the same labels, frontend quality.ts).
QUALITY_ISSUE_LABELS = set(ISSUE_KEYS)

# The per-track checks behind the quality dot (frontend quality.ts DOT_CHECKS, same keys).
# Albums get, per check, how many of their tracks fail it -- the Quality panel's own SQL.
DOT_KEYS = ("missing_title", "missing_artist", "missing_album", "missing_album_artist", "missing_year",
            "missing_track_number", "missing_genre", "covers_none", "mb_no_album", "mb_no_release_group",
            "mb_track_ids")


def _dot_sums() -> str:
    gs = grp.groups()
    return ", ".join(f"SUM(CASE WHEN {_issue_clause(k, gs)} THEN 1 ELSE 0 END) AS q_{k}" for k in DOT_KEYS)


def _dot_counts(r) -> dict[str, int]:
    """{check: tracks failing it}, only the checks some track fails."""
    return {k: r[f"q_{k}"] for k in DOT_KEYS if r[f"q_{k}"]}


def _check(conn, key: str) -> dict:
    """Run one Quality check: tracks and albums it finds, stored with the time. An album is a
    folder + album name, as the album list (the pager) counts them: a folder whose tracks carry
    several album names is several albums."""
    import time
    if key == "missing_files":
        rows = conn.execute("SELECT path, directory, COALESCE(album, '') AS a FROM tracks").fetchall()
        gone = [r for r in rows if not Path(r["path"]).exists()]
        tracks, albums = len(gone), len({(r["directory"], r["a"]) for r in gone})
    else:
        _refresh_for(key, conn)
        tracks, albums = conn.execute(
            f"SELECT COUNT(*), COUNT(DISTINCT directory || char(0) || COALESCE(album, '')) FROM tracks"
            f" WHERE {_issue_clause(key)}").fetchone()
    at = time.time()
    conn.execute("INSERT INTO quality_results (key, tracks, albums, checked_at) VALUES (?, ?, ?, ?)"
                 " ON CONFLICT(key) DO UPDATE SET tracks = excluded.tracks, albums = excluded.albums,"
                 " checked_at = excluded.checked_at", (key, tracks, albums, at))
    return {"tracks": tracks, "albums": albums, "at": at}


def _quality_off() -> set[str]:
    from api.config import _load
    return set(_load().quality_off)


@router.get("/issues")
def get_issues(compute: bool = True):
    """
    Every Quality check: {key: {tracks, albums, at, off}}. Checks that are on are run now
    (compute=false: none are); the rest give their last stored result (tracks None if never run).
    """
    off = _quality_off()
    with db() as conn:
        stored = {r["key"]: {"tracks": r["tracks"], "albums": r["albums"], "at": r["checked_at"]}
                  for r in conn.execute("SELECT * FROM quality_results")}
        result = {}
        for key in ISSUE_KEYS:
            run = compute and key not in off
            entry = _check(conn, key) if run else stored.get(key, {"tracks": None, "albums": None, "at": None})
            result[key] = {**entry, "off": key in off}
    return result


@router.post("/issues/{key}/check")
def check_issue(key: str):
    """Run one Quality check now (on or off) and store its counts."""
    if key not in ISSUE_KEYS:
        raise HTTPException(404, "Unknown quality check")
    with db() as conn:
        return {**_check(conn, key), "off": key in _quality_off()}


@router.get("/dead")
def get_dead_tracks():
    """Return tracks whose audio files no longer exist on disk."""
    with db() as conn:
        rows = conn.execute("SELECT * FROM tracks").fetchall()
    dead = [_row(r) for r in rows if not Path(r["path"]).exists()]
    return {"total": len(dead), "tracks": dead}


@router.post("/remove")
def remove_tracks(track_ids: list[int]):
    """Remove specific tracks from the library DB (does not delete files)."""
    if not track_ids:
        raise HTTPException(400, "No track IDs provided")
    with db() as conn:
        placeholders = ",".join("?" * len(track_ids))
        rows = conn.execute(
            f"SELECT * FROM tracks WHERE id IN ({placeholders})", track_ids
        ).fetchall()
        snaps = [snapshot(r) for r in rows]
        conn.execute(f"DELETE FROM tracks WHERE id IN ({placeholders})", track_ids)
        log_change(conn, "remove", f"Removed {len(snaps)} tracks from library", snaps)
    return {"removed": len(rows)}


@router.get("/duplicates")
def list_duplicates(limit: int = Query(5000, le=20000)):
    """
    Duplicate track groups for review, each keeper-first (core/duplicates.py).
    Each track carries its library and album_key + album_mates (tracks in its
    folder's album), so the dialog can tell when trashing copies leaves a gap
    in an album. Trashing goes through /delete-files, undoable from History.
    """
    with db() as conn:
        groups, best = duplicates.scored(conn)
        ids = [t for g in groups[:limit] for t in g]
        rows = {r["id"]: dict(r) for r in _rows_chunked(conn, ids)}
        lib, mates = duplicates.placement(conn.execute("SELECT id, directory, album FROM tracks"))
        # The list's own track shape (quality dot fields, read_only, ...).
        full = {t["id"]: t for t in _tracks(conn, list(rows.values()))}
    out = []
    for g in groups[:limit]:
        tracks = []
        for tid in g:
            r = rows[tid]
            tracks.append(full[tid] | {"likelihood": best.get(tid, {}).get("pct"),
                                       "evidence": best.get(tid, {}).get("kinds", {}), "library": lib.get(tid),
                                       "album_key": duplicates.album_key(r),
                                       "album_mates": mates.get(duplicates.album_key(r), 1)})
        out.append({"tracks": tracks, "likelihood": max((t["likelihood"] or 0) for t in tracks)})
    return {"total": len(groups), "groups": out, "min_likelihood": duplicates.minimum(),
            "keep_libraries": duplicates.keep_order()}


def _num(v) -> int | None:
    m = re.match(r"\s*(\d+)", str(v or ""))
    return int(m.group(1)) if m else None


@router.get("/duplicate-albums")
def list_duplicate_albums():
    """
    Albums that share duplicate tracks, side by side: each album's tracks (the
    list's shape, for the quality dot), which of them have a copy in another
    album of the set, its highest track # and discs, its MusicBrainz release
    and that release's track count when already looked up (POST
    /release-sizes fills the rest). Each set comes with a suggested keeper:
    a kept-first library, then complete against the release, then more
    tracks, lossless, bitrate.
    """
    from collections import Counter
    with db() as conn:
        groups, _ = duplicates.scored(conn)
        rows = {r["id"]: r for r in conn.execute("SELECT id, directory, album FROM tracks")}
        lib, _m = duplicates.placement(rows.values())
        key = {i: duplicates.album_key(r) for i, r in rows.items()}
        sets = duplicates.album_sets(groups, key, _m)
        members: dict[str, list[int]] = {}
        for i, k in key.items():
            if k:
                members.setdefault(k, []).append(i)
        by_dir: dict[str, list[int]] = {}
        for i, r in rows.items():
            by_dir.setdefault(r["directory"], []).append(i)
        wanted = [i for ks in sets for k in ks for i in members[k]]
        # The fields the dialog shows or rates (quality dot), not lyrics etc.
        keepf = ("id", "path", "filename", "directory", "format", "size", "bitrate", "sample_rate", "duration",
                 "title", "artist", "album", "album_artist", "year", "genre", "track_number", "disc_number",
                 "mb_album_id", "mb_release_group_id", "mb_track_id", "mb_release_track_id",
                 "has_cover", "folder_cover", "quality_off", "read_only")
        full = {t["id"]: {f: t.get(f) for f in keepf} for t in _tracks(conn, _rows_chunked(conn, wanted))}
        sizes = {r["mb_album_id"]: r["tracks"] for r in conn.execute("SELECT mb_album_id, tracks FROM mb_release_sizes")}
    dup_of: dict[int, set[str]] = {}
    for g in groups:
        for t in g:
            dup_of.setdefault(t, set()).update(key.get(o, "") for o in g if o != t)
    order = duplicates.keep_order()
    out = []
    for ks in sets:
        albums = []
        for k in ks:
            ts = sorted((full[i] for i in members[k]), key=lambda t: (_num(t.get("disc_number")) or 1, _num(t.get("track_number")) or 0, t["filename"]))
            others = set(ks) - {k}
            mb = Counter(t.get("mb_album_id") for t in ts if t.get("mb_album_id")).most_common(1)
            mb_id = mb[0][0] if mb else None
            nums = [n for n in (_num(t.get("track_number")) for t in ts) if n]
            albums.append({
                "key": k, "directory": ts[0]["directory"], "album": ts[0].get("album"),
                "album_artist": ts[0].get("album_artist") or ts[0].get("artist"),
                "library": lib.get(ts[0]["id"]), "tracks": ts,
                "shared": [t["id"] for t in ts if dup_of.get(t["id"], set()) & others],
                "highest_track": max(nums) if nums else None,
                "discs": len({_num(t.get("disc_number")) or 1 for t in ts}),
                "mb_album_id": mb_id, "release_tracks": sizes.get(mb_id) if mb_id else None,
                # every track in its folder (Replace trashes the folder whole)
                "folder_tracks": by_dir.get(ts[0]["directory"], []),
            })

        def rank(a):
            pos = order.index(a["library"]) if a["library"] in order else len(order)
            ts = a["tracks"]
            complete = a["release_tracks"] is not None and len(ts) >= a["release_tracks"]
            lossless = sum(1 for t in ts if (t.get("format") or "").lower() in duplicates.LOSSLESS) / len(ts)
            rate = sum(t.get("bitrate") or 0 for t in ts) / len(ts)
            return (-pos, complete, len(ts), lossless, rate)
        albums.sort(key=rank, reverse=True)
        out.append({"albums": albums})
    out.sort(key=lambda s: -max(len(a["shared"]) for a in s["albums"]))
    return {"sets": out, "keep_libraries": order}


class KeepBoth(BaseModel):
    directories: list[str]


@router.post("/duplicate-albums/keep-both")
def keep_both_albums(req: KeepBoth):
    """Mark these album folders as kept both: they stop counting as duplicates (reset: the ⚙)."""
    from api.config import _load, _save
    dirs = sorted({os.path.normpath(d) for d in req.directories})
    if len(dirs) < 2:
        raise HTTPException(400, "Pick two or more album folders")
    s = _load()
    if dirs not in s.duplicate_keep_both:
        s.duplicate_keep_both = [*s.duplicate_keep_both, dirs]
        _save(s)
    return {"keep_both": s.duplicate_keep_both}


class ReleaseSizes(BaseModel):
    ids: list[str]


@router.post("/release-sizes")
def release_sizes(req: ReleaseSizes):
    """Track counts of these MusicBrainz releases (looked up once, then cached; at most 10 a call)."""
    import time
    from core.providers import musicbrainz as mbp
    out: dict[str, int | None] = {}
    with db() as conn:
        known = {r["mb_album_id"]: r["tracks"] for r in conn.execute(
            f"SELECT mb_album_id, tracks FROM mb_release_sizes WHERE mb_album_id IN ({','.join('?' * len(req.ids[:10]))})", req.ids[:10])} if req.ids else {}
    for mb_id in req.ids[:10]:
        if mb_id in known:
            out[mb_id] = known[mb_id]
            continue
        rel = mbp.get_release(mb_id) if re.fullmatch(r"[0-9a-f-]{36}", mb_id) else None
        n = len(rel["tracks"]) if rel else None
        out[mb_id] = n
        if rel:
            with db() as conn:
                conn.execute("INSERT OR REPLACE INTO mb_release_sizes VALUES (?, ?, ?)", (mb_id, n, time.time()))
    return out


@router.post("/fingerprints")
def start_fingerprints(background_tasks: BackgroundTasks):
    """Fingerprint every track not done yet (duplicates by sound), in the background."""
    from core import fingerprintjob
    from core.tasks import active_scan, create_scan_job
    if not fingerprintjob.available():
        raise HTTPException(400, "fpcalc not found -- install libchromaprint-tools")
    if active_scan("fingerprint"):
        raise HTTPException(409, "Fingerprinting is already running")
    with db() as conn:
        ids = fingerprintjob.targets(conn)
    if not ids:
        return {"job_id": None, "tracks": 0}
    job_id = create_scan_job(kind="fingerprint")
    background_tasks.add_task(fingerprintjob.run, job_id, ids)
    return {"job_id": job_id, "tracks": len(ids)}


@router.get("/fingerprints")
def fingerprint_status():
    with db() as conn:
        total = conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]
        done = conn.execute("SELECT COUNT(*) FROM fingerprints f JOIN tracks t ON t.id = f.track_id "
                            "WHERE f.mtime IS t.mtime").fetchone()[0]
    from core import fingerprintjob
    return {"tracks": total, "fingerprinted": done, "available": fingerprintjob.available()}


def trash_tracks(conn, rows, title: str, loose: list[str] = ()) -> int:
    """Move these tracks' files (and `loose` files tggr doesn't track) to the
    trash and drop the tracks' rows, as one History entry that undo reverses."""
    from core import trash
    import uuid
    snaps, moved = [], []
    for r in rows:
        snap = snapshot(r)
        src = Path(r["path"])
        snap["_trash"] = str(trash.move_in(src, f"{r['id']}_{src.name}")) if src.exists() else None
        snaps.append(snap)
    for f in loose:
        try:
            moved.append({"src": f, "dst": str(trash.move_in(Path(f), f"replaced_{uuid.uuid4().hex[:8]}_{Path(f).name}"))})
        except OSError:
            continue
    if rows:
        ids = [r["id"] for r in rows]
        conn.execute(f"DELETE FROM tracks WHERE id IN ({','.join('?' * len(ids))})", ids)
    if snaps or moved:
        log_change(conn, "delete_files", title, snaps, files=moved)
    return len(snaps) + len(moved)


class DeleteFiles(BaseModel):
    track_ids: list[int]
    preview: bool = False
    # source folder -> {"files": trash its other files, "folder": remove it once empty}
    folders: dict[str, dict[str, bool]] = {}


@router.post("/delete-files")
def delete_files(body: DeleteFiles | list[int]):
    """
    Move the selected files to a trash folder and remove their DB rows. Files
    are not hard-deleted — the move is logged so it can be undone (which
    restores both the file and the row).

    Per folder, optionally its other files (cover, .cue, logs, Scans/ --
    core/extras.py) go to the trash too, and the folder is removed once empty.
    With preview: those folders, whole = every track in it is being deleted.
    Not asked for a folder: neither (as before).
    """
    import uuid
    from core import extras
    from api.config import get_library_roots
    from core.fileops import prune_empty_dirs, root_for
    req = body if isinstance(body, DeleteFiles) else DeleteFiles(track_ids=body)
    track_ids = req.track_ids
    if not track_ids:
        raise HTTPException(400, "No track IDs provided")
    from core import trash

    with db() as conn:
        placeholders = ",".join("?" * len(track_ids))
        rows = conn.execute(
            f"SELECT * FROM tracks WHERE id IN ({placeholders})", track_ids
        ).fetchall()
        dirs = {r["directory"] for r in rows}
        going = [r["id"] for r in rows]
        stay = {}
        for d in dirs | {str(Path(d).parent) for d in dirs}:
            stay[d] = conn.execute(
                f"SELECT COUNT(*) FROM tracks WHERE directory = ? AND id NOT IN ({','.join('?' * len(going))})",
                (d, *going)).fetchone()[0]
        plans = extras.plan_delete(dirs, stay)
        if req.preview:
            return {"tracks": len(rows), "folders": [
                {**p.describe(), "files_on": p.whole and bool(p.items), "folder_on": p.whole}
                for p in plans if p.whole or p.items]}

        snaps = []
        for r in rows:
            snap = snapshot(r)
            src = Path(r["path"])
            if src.exists():
                dest = trash.move_in(src, f"{r['id']}_{src.name}")
                snap["_trash"] = str(dest)
            else:
                snap["_trash"] = None
            snaps.append(snap)
        conn.execute(f"DELETE FROM tracks WHERE id IN ({placeholders})", going)
        moved, removed = [], 0
        roots = get_library_roots()
        for p in plans:
            want = req.folders.get(p.src, {})
            if want.get("files"):
                for src, _ in p.items:
                    try:
                        to = trash.move_in(src, f"leftover_{uuid.uuid4().hex[:8]}_{Path(src).name}")
                    except OSError:
                        continue
                    moved.append({"src": src, "dst": str(to)})
            if want.get("folder"):
                prune_empty_dirs(p.src, root_for(p.src, roots) or settings.music_dir)
                removed += not Path(p.src).exists()
        extra = f" and {len(moved)} other file{'s' if len(moved) != 1 else ''}" if moved else ""
        log_change(conn, "delete_files", f"Deleted {len(going)} files{extra} (moved to trash)", snaps, files=moved)
    return {"deleted": len(rows), "other_files": len(moved), "folders_removed": removed}


class EmptyFolders(BaseModel):
    roots: list[str] = []           # library roots to look in; none = all
    delete: list[str] = []          # with this: delete these folders


@router.post("/empty-folders")
def empty_folders(req: EmptyFolders):
    """
    Clean up → Empty folders: folders with no audio left under the chosen
    library roots, with the non-track files in them. With `delete`, those go
    to the trash (undoable from History).
    """
    from api.config import get_library_roots
    from core import emptydirs
    every = [str(r) for r in get_library_roots()]
    roots = [r for r in every if not req.roots or r in {os.path.normpath(x) for x in req.roots}]
    if not req.delete:
        return {"folders": emptydirs.find(roots)}
    moved, errors = emptydirs.delete(req.delete, every)
    if moved:
        with db() as conn:
            n = len(moved)
            log_change(conn, "delete_folders", f"Deleted {n} empty folder{'s' if n != 1 else ''}", [], files=moved)
    return {"deleted": len(moved), "errors": errors}


class Convert(BaseModel):
    roots: list[str] = []           # library roots to look in; none = all
    paths: list[str] = []           # with these: convert them (a background job)


@router.post("/convert")
def convert_audio(req: Convert, background_tasks: BackgroundTasks):
    """
    Clean up → Convert audio: without paths, the files under the chosen roots
    that tggr can't read (WAV/AIFF -> FLAC, WMA/MP2 -> MP3; .m4p listed as
    protected). With paths, convert those in the background (core/convert.py).
    """
    from api.config import get_library_roots
    from core import convert
    from core.tasks import active_scan, create_scan_job
    every = [str(r) for r in get_library_roots()]
    if not req.paths:
        roots = [r for r in every if not req.roots or r in {os.path.normpath(x) for x in req.roots}]
        return {"folders": convert.find(roots), "available": convert.available()}
    if not convert.available():
        raise HTTPException(400, "ffmpeg not found")
    if active_scan("convert"):
        raise HTTPException(409, "A conversion is already running")
    paths = [os.path.normpath(p) for p in req.paths]
    if any(not any(p.startswith(r + os.sep) for r in every) for p in paths):
        raise HTTPException(400, "every file must be inside a library root")
    job_id = create_scan_job(kind="convert")
    background_tasks.add_task(convert.run, job_id, paths)
    return {"job_id": job_id, "files": len(paths)}


@router.get("/trash")
def trash_info():
    """Count and total size of the files in the trash (every trash folder)."""
    from core import trash
    files = [q for d in trash.dirs() for q in d.rglob("*") if q.is_file()]
    return {"count": len(files), "bytes": sum(f.stat().st_size for f in files)}


@router.get("/disk")
def config_disk():
    """How full the config volume (the database) is: the status bar's meter.
    A full one fails every write. trash_bytes is the trash wherever it is
    (on the music share now, so not part of `used` unless it's the old trash)."""
    from core import trash
    total, used, free = shutil.disk_usage(settings.config_dir)
    def size(f):
        try:                 # SQLite can drop -wal/-shm between the listing and the stat
            return f.stat().st_size if f.is_file() else 0
        except FileNotFoundError:
            return 0
    db = sum(size(f) for f in settings.config_dir.glob("library.db*"))
    legacy = trash.legacy_dir()
    lb = sum(f.stat().st_size for f in legacy.rglob("*") if f.is_file()) if legacy.is_dir() else 0
    return {"total": total, "used": used, "free": free, "trash_bytes": trash.total_bytes(),
            "old_trash_bytes": lb, "db_bytes": db}


@router.get("/trash/items")
def trash_items():
    """Every top-level trash item, newest first, for choosing what to discard."""
    from core import trash
    items = [trash_entry(f) for f in trash.items()]
    items.sort(key=lambda i: i["trashed_at"], reverse=True)
    return {"items": items}


class TrashNames(BaseModel):
    names: list[str]


@router.post("/trash/discard")
def discard_trash(req: TrashNames):
    """Permanently delete these top-level trash items. Not undoable: History
    can no longer restore what they held."""
    from core import trash
    removed, freed, missing = 0, 0, []
    for name in dict.fromkeys(req.names):
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            raise HTTPException(400, f"not a trash item: {name!r}")
        f = trash.find(name)
        if f is None:
            missing.append(name)
            continue
        e = remove_trash_item(f)
        removed += e["files"]
        freed += e["bytes"]
    return {"removed": removed, "bytes": freed, "missing": missing}


@router.post("/trash/empty")
def empty_trash():
    """Permanently delete everything in the trash. Not undoable."""
    from core import trash
    removed, freed = 0, 0
    for f in trash.items():
        e = remove_trash_item(f)
        removed += e["files"]
        freed += e["bytes"]
    return {"removed": removed, "bytes": freed}


@router.post("/selection")
def hand_over_selection(req: SelectionIds):
    """Keep a selection for a "Selected only" view (?sel=token)."""
    token = uuid.uuid4().hex[:12]
    _SELECTIONS[token] = list(dict.fromkeys(req.ids))
    while len(_SELECTIONS) > _SELECTIONS_KEPT:
        _SELECTIONS.popitem(last=False)
    return {"token": token}


# Before /history/{change_id}, which would otherwise take "undo-status" for an id.
@router.get("/history/undo-status")
def undo_status():
    """Whether an undo is running, and the last one's result or error."""
    out = dict(_UNDO)
    if out["started"]:
        out["seconds"] = round(_time.time() - out["started"], 1)
    return out


@router.get("/history")
def get_history(limit: int = Query(50, le=200)):
    with db() as conn:
        return list_changes(conn, limit)


@router.get("/history/{change_id}")
def history_parts(change_id: int):
    """What a change set, field by field, and which pieces can be undone on their own."""
    from core.history import parts
    with db() as conn:
        try:
            return parts(conn, change_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc))


class UndoPart(BaseModel):
    track_id: int
    field: str


# One undo at a time. Undoing a big move puts many files back over the share
# and can take minutes: the page runs it in the background (?background=1) and
# polls /history/undo-status, showing that it's running and holding the page
# until it is done. Another undo meanwhile is refused (409), not run alongside.
import threading
import time as _time

_UNDO_LOCK = threading.Lock()
_UNDO: dict = {"running": False, "change_id": None, "label": "", "started": None, "result": None, "error": None}


def _busy() -> HTTPException:
    return HTTPException(409, f"An undo is still running: {_UNDO['label'] or 'a change'}. Wait for it to finish.")


def _change_label(change_id: int) -> str:
    with db() as conn:
        r = conn.execute("SELECT summary FROM change_log WHERE id = ?", (change_id,)).fetchone()
    return r["summary"] if r else f"change {change_id}"


@router.post("/history/{change_id}/undo-part")
def undo_part(change_id: int, p: UndoPart):
    from core.history import undo_part as _undo_part
    if not _UNDO_LOCK.acquire(blocking=False):
        raise _busy()
    try:
        with db() as conn:
            try:
                return _undo_part(conn, change_id, p.track_id, p.field)
            except ValueError as exc:
                raise HTTPException(400, str(exc))
    finally:
        _UNDO_LOCK.release()


def _run_undo(change_id: int) -> None:
    try:
        with db() as conn:
            _UNDO["result"] = undo_change(conn, change_id)
    except ValueError as exc:
        _UNDO["error"] = str(exc)
    except Exception as exc:  # noqa: BLE001 -- reported to the page, not lost in a thread
        _UNDO["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        _UNDO["running"] = False
        _UNDO_LOCK.release()


def _other_work() -> str | None:
    """Something else that changes files or history, running now: a write, a
    scan, a lyrics lookup... An undo waits for it (and it, for the undo)."""
    from api.staged import _writes
    if any(w["result"] is None and w["error"] is None for w in _writes.values()):
        return "a write"
    with db() as conn:
        r = conn.execute("SELECT kind FROM scan_jobs WHERE status IN ('pending', 'running') LIMIT 1").fetchone()
    return f"a {r['kind'] or 'background job'}" if r else None


@router.post("/history/{change_id}/undo")
def undo(change_id: int, background: bool = False):
    if not _UNDO_LOCK.acquire(blocking=False):
        raise _busy()
    other = _other_work()
    if other:
        _UNDO_LOCK.release()
        raise HTTPException(409, f"Wait for {other} to finish first, then undo.")
    _UNDO.update(running=True, change_id=change_id, label=_change_label(change_id), started=_time.time(),
                 result=None, error=None)
    if background:
        threading.Thread(target=_run_undo, args=(change_id,), daemon=True).start()
        return {"started": True, "change_id": change_id}
    _run_undo(change_id)
    if _UNDO["error"]:
        raise HTTPException(400, _UNDO["error"])
    return _UNDO["result"]


@router.get("/tracks")
def list_tracks(
    view: View = Depends(),
    limit: int = Query(100, le=1000),
    offset: int = 0,
):
    where, params, order = _track_filters(view)

    with db() as conn:
        rows = conn.execute(
            f"SELECT * FROM tracks {where} {order} LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
        total = conn.execute(
            f"SELECT COUNT(*) FROM tracks {where}", params
        ).fetchone()[0]
        return {"total": total, "tracks": _tracks(conn, rows)}


@router.get("/unreadable")
def list_unreadable(directory: str, limit: int = Query(200, le=1000)):
    """Audio files at or below a folder that tggr can't read (WAV, WMA, m4p...),
    each with why and what to do: shown greyed under the folder's tracks."""
    from core import unreadable
    with db() as conn:
        return unreadable.under(conn, directory, limit)


@router.get("/track-ids")
def list_track_ids(view: View = Depends(), limit: int = Query(20000, le=100000)):
    """Every writable track id in the view, in view order -- 'select all N' across pages."""
    where, params, order = _track_filters(view)
    with db() as conn:
        rows = conn.execute(f"SELECT id, directory FROM tracks {where} {order} LIMIT ?", [*params, limit]).fetchall()
    # Read-only tracks can't be edited, so they never join a bulk selection.
    import os
    writable = {d: os.access(d, os.W_OK) for d in {r["directory"] for r in rows}}
    return {"ids": [r["id"] for r in rows if writable[r["directory"]]]}


@router.get("/formats")
def list_formats():
    with db() as conn:
        return [r["format"] for r in conn.execute("SELECT DISTINCT format FROM tracks ORDER BY format")]


class Selection(BaseModel):
    track_ids: list[int]


def _rows_chunked(conn, ids: list[int]) -> list:
    """SELECT * for any number of ids (SQLite caps bound parameters)."""
    rows = []
    for i in range(0, len(ids), 900):
        chunk = ids[i:i + 900]
        ph = ",".join("?" * len(chunk))
        rows += conn.execute(f"SELECT * FROM tracks WHERE id IN ({ph})", chunk).fetchall()
    return rows


@router.post("/summary")
def selection_summary(sel: Selection):
    """
    For the editor on a selection larger than one page: each field's value
    when every track agrees (as staged), else null -- 'multiple values'.
    """
    values: dict[str, Optional[str]] = {}
    mixed: list[str] = []
    with db() as conn:
        rows = _rows_chunked(conn, sel.track_ids)
        entries = staging.load(conn, [r["id"] for r in rows])
    eff = [staging.effective(r, entries.get(r["id"])) for r in rows]
    for f in STAGEABLE:
        seen = {(e.get(f) or "") for e in eff}
        if len(seen) > 1:
            mixed.append(f)
        else:
            values[f] = seen.pop() if seen else ""
    import os
    ro_dirs = {d for d in {r["directory"] for r in rows} if not os.access(d, os.W_OK)}
    ro = sum(1 for r in rows if r["directory"] in ro_dirs)
    return {"count": len(rows), "values": values, "mixed": mixed, "read_only": ro}


def _m3u(tracks: list[dict]) -> str:
    """Render tracks as an EXTM3U playlist with absolute file paths."""
    lines = ["#EXTM3U"]
    for t in tracks:
        secs = int(t["duration"]) if t.get("duration") else -1
        artist = t.get("artist") or ""
        title = t.get("title") or t.get("filename") or ""
        label = f"{artist} - {title}" if artist else title
        lines.append(f"#EXTINF:{secs},{label}")
        lines.append(t["path"])
    return "\n".join(lines) + "\n"


@router.get("/export.m3u", response_class=PlainTextResponse)
def export_m3u(view: View = Depends(), limit: int = Query(10000, le=100000)):
    """Export the current view (same filters and order as /tracks) as .m3u."""
    where, params, order = _track_filters(view)
    with db() as conn:
        rows = conn.execute(
            f"SELECT * FROM tracks {where} {order} LIMIT ?", [*params, limit]
        ).fetchall()

    body = _m3u([_row(r) for r in rows])
    return PlainTextResponse(
        body,
        media_type="audio/x-mpegurl",
        headers={"Content-Disposition": 'attachment; filename="tggr-export.m3u"'},
    )


@router.post("/export-m3u")
def export_m3u_selection(track_ids: list[int], view: View = Depends()):
    """The selected tracks as .m3u, in the view's order (its filters aside)."""
    _, _, order = _track_filters(view)
    with db() as conn:
        rows = conn.execute(f"SELECT * FROM tracks WHERE id IN (SELECT value FROM json_each(?)) {order}",
                            [json.dumps(track_ids)]).fetchall()
    return {"m3u": _m3u([_row(r) for r in rows])}


def _fts_query(q: str, fields: list[str] | None = None) -> str:
    """Convert a user query into an FTS5 prefix-match expression, in only these columns."""
    cols = "{" + " ".join(fields or search.DEFAULT_FIELDS) + "} : "
    return " ".join(f'{cols}"{t}"*' for t in search.terms(q))


@router.get("/search")
def search_tracks(
    q: str,
    limit: int = Query(50, le=200),
    offset: int = 0,
):
    fts_q = _fts_query(q)
    with db() as conn:
        rows = conn.execute(
            """
            SELECT t.* FROM tracks t
            JOIN tracks_fts f ON f.rowid = t.id
            WHERE tracks_fts MATCH ?
            ORDER BY rank
            LIMIT ? OFFSET ?
            """,
            (fts_q, limit, offset),
        ).fetchall()
        total = conn.execute(
            """
            SELECT COUNT(*) FROM tracks t
            JOIN tracks_fts f ON f.rowid = t.id
            WHERE tracks_fts MATCH ?
            """,
            (fts_q,),
        ).fetchone()[0]
        return {"total": total, "tracks": _tracks(conn, rows)}


@router.get("/track/{track_id}")
def get_track(track_id: int):
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM tracks WHERE id = ?", (track_id,)
        ).fetchone()
        if not row:
            raise HTTPException(404, "Track not found")
        return _tracks(conn, [row])[0]


@router.get("/tag-values")
def tag_values(field: str, path: Optional[str] = None, child: Optional[str] = None):
    """
    Values of one tag with track counts; '' = tracks without it. A tag holding
    several ';'-separated values counts under each, so an album tagged
    "Folk; Celtic" is listed under both. `path` limits it to a node of the
    Tags tree (see _path_filters); `child` adds, per value, how many values
    of that tag (the tree's next level, '' included) its tracks have.
    `album_count`: its albums (folder + album, as the album list counts them).
    """
    if field not in BROWSE_FIELDS or (child is not None and child not in BROWSE_FIELDS):
        raise HTTPException(400, "Invalid field")
    clauses, params = _path_filters(path)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    cols = f"{field} AS value, {child} AS child" if child else f"{field} AS value, NULL AS child"
    group = f"{field}, {child}" if child else field
    with db() as conn:
        rows = conn.execute(
            f"SELECT {cols}, directory, COALESCE(album, '') AS alb, COUNT(*) AS n FROM tracks {where}"
            f" GROUP BY {group}, directory, alb", params
        ).fetchall()
    counts: dict[str, int] = {}
    children: dict[str, set[str]] = {}
    albums: dict[str, set[tuple[str, str]]] = {}
    for r in rows:
        for v in split_values(r["value"]) or [""]:
            counts[v] = counts.get(v, 0) + r["n"]
            albums.setdefault(v, set()).add((r["directory"], r["alb"]))
            if child:
                children.setdefault(v, set()).update(split_values(r["child"]) or [""])
    key = (lambda v: v) if field == "year" else (lambda v: v.casefold())
    return [{"value": v, "track_count": n, "album_count": len(albums[v]),
             **({"child_count": len(children[v])} if child else {})}
            for v, n in sorted(counts.items(), key=lambda kv: key(kv[0]), reverse=field == "year")]


class ValueCounts(BaseModel):
    track_ids: list[int]
    field: str


@router.post("/value-counts")
def value_counts(req: ValueCounts):
    """How many of these tracks carry each value of a multi-value tag (as staged)."""
    if req.field not in MULTI_FIELDS:
        raise HTTPException(400, "Invalid field")
    with db() as conn:
        rows = _rows_chunked(conn, req.track_ids)
        entries = staging.load(conn, [r["id"] for r in rows])
    counts: dict[str, int] = {}
    for r in rows:
        for v in split_values(staging.effective(r, entries.get(r["id"])).get(req.field)):
            counts[v] = counts.get(v, 0) + 1
    return {"count": len(rows),
            "values": [{"value": v, "tracks": n} for v, n in sorted(counts.items(), key=lambda kv: kv[0].casefold())]}


@router.get("/artists")
def list_artists():
    with db() as conn:
        rows = conn.execute(
            """
            SELECT COALESCE(artist, '') AS artist, COUNT(*) AS track_count
            FROM tracks
            GROUP BY COALESCE(artist, '')
            ORDER BY COALESCE(artist, '') COLLATE NOCASE
            """
        ).fetchall()
    return [_row(r) for r in rows]


def _total(v) -> int | None:
    """The "of N" in a track/disc number like "3/12"."""
    parts = str(v or "").split("/")
    return int(parts[1]) if len(parts) == 2 and parts[1].strip().isdigit() else None


def _album_checks(conn, view: "View", dirs: set[str]) -> dict[tuple, dict]:
    """
    In a Quality-check view, each album's whole count, not just the tracks
    listed: `total` tracks and how many are `passing` the check(s). Missing
    lyrics adds `lookup`: of the failing tracks, how many were looked up with
    nothing found (`tried`) and when last (`last`).
    """
    keys = [k for k in dict.fromkeys(([view.issue] if view.issue in _ISSUE_CLAUSES else []) + view.issues)]
    if not keys or not dirs:
        return {}
    failing = " AND ".join(_issue_clause(k) for k in keys)
    # The Not found column: lyrics lookups, else MusicBrainz ones.
    table, nf = (("lyrics_lookups", lyricsjob.not_found_sql()) if "missing_lyrics" in keys else
                 ("mb_lookups", mblookups.not_found_sql()) if "mb_no_album" in keys else (None, None))
    lyrics = table is not None
    extra = (f", SUM(({failing}) AND {nf}) AS tried,"
             f" MAX(CASE WHEN ({failing}) AND {nf} THEN l.at END) AS last") if lyrics else ""
    join = f" LEFT JOIN {table} l ON l.track_id = tracks.id" if lyrics else ""
    out = {}
    for r in conn.execute(
            f"SELECT directory, COALESCE(album, '') AS a, COUNT(*) AS total, SUM({failing}) AS failing{extra}"
            f" FROM tracks{join}"
            f" WHERE directory IN (SELECT value FROM json_each(?)) GROUP BY directory, COALESCE(album, '')",
            [json.dumps(sorted(dirs))]):
        d = {"total": r["total"], "passing": r["total"] - (r["failing"] or 0)}
        if lyrics:
            d["lookup"] = {"failing": r["failing"] or 0, "tried": r["tried"] or 0, "last": r["last"]}
        out[(r["directory"], r["a"])] = d
    return out


@router.get("/album-list")
def album_list(view: View = Depends()):
    """
    Albums in the current view (same filters as /tracks), one row per folder +
    album: tracks present vs expected (from "n/N" track numbers, per disc),
    and each tag every track shares -- or null + listed in `mixed`.
    """
    where, params, _order = _track_filters(view)
    fields = ("album_artist", "artist", "year", "genre", "format")
    with db() as conn:
        rows = conn.execute(
            f"SELECT id, album, directory, track_number, disc_number, bitrate, "
            f"{', '.join(fields)} FROM tracks {where}", params).fetchall()
        dots = {(q["directory"], q["a"]): _dot_counts(q) for q in conn.execute(
            f"SELECT directory, COALESCE(album, '') AS a, {_dot_sums()} FROM tracks {where}"
            f" GROUP BY directory, COALESCE(album, '')", params)}
        staged = {r[0] for r in conn.execute("SELECT track_id FROM staged")}
        moves = staging.load_dirs(conn)
        checks = _album_checks(conn, view, {r["directory"] for r in rows})
        from core import mbreleases
        keys = {(r["directory"], r["album"] or "") for r in rows}
        by_release = mbreleases.expected(conn, keys)
        gaps = mbreleases.info(keys)
    groups: dict[tuple, list] = {}
    for r in rows:
        groups.setdefault((r["directory"], r["album"] or ""), []).append(r)
    out = []
    for (directory, album), tracks in groups.items():
        row: dict = {"album": album, "directory": directory, "tracks": len(tracks),
                     "cover_track_id": min(t["id"] for t in tracks), "mixed": [], "values": {},
                     "quality": dots.get((directory, album), {}),
                     "staged": sum(t["id"] in staged for t in tracks),
                     # where a staged folder move (this folder or one above) takes it
                     "moving": (staging.moved_path(directory + "/", moves) or "").rstrip("/") or None,
                     # for multi-select; none when read-only (never bulk-selected)
                     "ids": [t["id"] for t in tracks] if os.access(directory, os.W_OK) else []}
        row.update(checks.get((directory, album), {}))
        for f in fields:
            counts: dict[str, int] = {}
            for t in tracks:
                counts[t[f] or ""] = counts.get(t[f] or "", 0) + 1
            if len(counts) == 1:
                row[f] = next(iter(counts)) or None
            else:
                row[f] = None
                row["mixed"].append(f)
                # most common first, for "The Beatles +1" and the hover list
                row["values"][f] = [v or "(blank)" for v, _ in sorted(counts.items(), key=lambda kv: -kv[1])][:8]
        discs: dict[int, int | None] = {}
        for t in tracks:
            first = str(t["disc_number"] or "").split("/")[0].strip()
            d = int(first) if first.isdigit() else 1
            tot = _total(t["track_number"])
            discs[d] = max(filter(None, (discs.get(d), tot)), default=None)
        row["discs"] = len(discs)
        row["expected"] = sum(discs.values()) if discs and all(discs.values()) else None
        row["expected_from"] = "tags" if row["expected"] is not None else None
        # Its MusicBrainz release, when kept (core/mbreleases.py), over "n/N" track numbers.
        if (directory, album) in by_release:
            row["expected"], row["expected_from"] = by_release[(directory, album)], "musicbrainz"
        g = gaps.get((directory, album))
        row["missing"] = g["missing_count"] if g else 0
        row["missing_tracks"] = [[m["disc"], m["position"], m["title"]] for m in g["missing"]][:40] if g else []
        bitrates = [t["bitrate"] for t in tracks if t["bitrate"]]
        row["bitrate"] = round(sum(bitrates) / len(bitrates)) if bitrates else None
        out.append(row)
    out.sort(key=lambda a: ((a["album_artist"] or a["artist"] or "").casefold(), a["album"].casefold(), a["directory"]))
    return out


@router.get("/missing-tracks")
def missing_tracks(directories: str = Query("")):
    """
    The tracks MusicBrainz says these folders' albums lack (the track list's
    placeholder rows): [{directory, album, disc, position, title, duration}].
    `directories` is a JSON list.
    """
    from core import mbreleases
    try:
        dirs = set(json.loads(directories or "[]"))
    except ValueError:
        raise HTTPException(400, "directories must be a JSON list")
    with db() as conn:
        mbreleases.refresh(conn)
        keys = {(r[0], r[1]) for r in conn.execute(
            "SELECT DISTINCT directory, COALESCE(album, '') FROM tracks WHERE directory IN (SELECT value FROM json_each(?))",
            [json.dumps(sorted(dirs))])}
    return [{"directory": d, "album": a, **m} for (d, a), g in mbreleases.info(keys).items() for m in g["missing"]]


@router.get("/albums")
def list_albums(artist: Optional[str] = None):
    clauses = ["album IS NOT NULL"]
    params: list = []
    if artist is not None:
        if artist == "":
            clauses.append("(artist IS NULL OR artist = '')")
        else:
            clauses.append("has_value(artist, ?)")
            params.append(artist)
    where = "WHERE " + " AND ".join(clauses)

    with db() as conn:
        rows = conn.execute(
            f"""
            SELECT album, COALESCE(artist, '') AS artist, album_artist,
                   COUNT(*) AS track_count, MIN(id) AS cover_track_id,
                   -- staged edits or moves, or in a folder with a staged move
                   SUM(id IN (SELECT track_id FROM staged) OR EXISTS (SELECT 1 FROM staged_dirs d
                       WHERE substr(tracks.path, 1, length(d.src) + 1) = d.src || '/')) AS staged,
                   {_dot_sums()}
            FROM tracks {where}
            GROUP BY COALESCE(artist, ''), album
            ORDER BY COALESCE(artist, '') COLLATE NOCASE, album COLLATE NOCASE
            """,
            params,
        ).fetchall()
    return [{k: r[k] for k in ("album", "artist", "album_artist", "track_count", "cover_track_id", "staged")}
            | {"quality": _dot_counts(r)} for r in rows]


# ── Clean up → MP3 recording IDs (core/mp3ids.py) ─────────────────────────

@router.get("/mp3-ids")
def mp3_ids_status():
    """The last MP3 recording-ID check or fix: progress, what it found, what it wrote."""
    from core import mp3ids
    return mp3ids.status()


@router.post("/mp3-ids/{action}")
def mp3_ids_start(action: str):
    """check = find MP3s whose TXXX and UFID recording IDs disagree; fix = write what it found."""
    from core import mp3ids
    if action not in ("check", "fix"):
        raise HTTPException(404, "Unknown action")
    try:
        return mp3ids.start(action)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
