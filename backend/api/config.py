from __future__ import annotations

import datetime
import json
import os
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel

from core import secrets
from core.config import settings
from core.tagger import TAG_FIELDS

router = APIRouter()

ALL_SCAN_TAGS = TAG_FIELDS


class Group(BaseModel):
    """Tracks you put together, with optional attributes (core/groups.py)."""
    id: str = ""                       # "" = made from the name when saved
    name: str
    layout: str = ""                   # overrides the library and default layouts; "" = none
    quality_off: list[str] = []        # Quality checks that don't apply to its tracks


class AppSettings(BaseModel):
    rename_on_save: bool = False
    rename_template: str = "{album_artist_the}/{album_the}/{track_number:02d} {title}"
    acoustid_api_key: str = ""
    discogs_token: str = ""
    lrclib_api_key: str = ""           # optional: a registered app's much higher rate limit
    lrclib_app_id: str = ""            # its public id, sent with the key
    # Tracks LRCLIB had nothing for are skipped by lookups; after this many days
    # they're "due" again (the Lyrics lookup filter, the retry option). 0 = never.
    lyrics_retry_days: int = 30
    # Age limits (core/retention.py), in days; 0 = keep forever. Trash items
    # older than this are deleted for good, and History entries are dropped.
    trash_max_days: int = 30
    # Match album (api/lookup.py): releases fetched per album search (Find more
    # fetches this many again), and how many the dialog scores at first (Match
    # more scores this many again). Scoring is ~1 MusicBrainz request a second.
    album_search_fetch: int = 40
    album_search_score: int = 12
    history_max_days: int = 90
    # What the Missing lyrics check counts (its ⚙ in the Quality panel): tracks
    # LRCLIB calls instrumental, and tracks it had nothing for -- all of them,
    # or ("YYYY-MM-DD") only those last tried before that day.
    lyrics_view_instrumental: bool = False
    lyrics_view_not_found: bool = True
    lyrics_view_not_found_before: str = ""
    # The same for No MusicBrainz album: tracks marked not on MusicBrainz.
    mb_view_not_found: bool = True
    mb_view_not_found_before: str = ""
    scan_tags: list[str] = ALL_SCAN_TAGS
    # The tags there were when scan_tags was saved: a tag added since is scanned
    # (switched on) rather than silently left out. [] = saved before this existed.
    scan_tags_known: list[str] = []
    music_dirs: list[str] = []
    scan_exclude: list[str] = []       # glob patterns; matching paths are skipped
    auto_scan_minutes: int = 0         # 0 = off; else rescan every N minutes
    # Edits are held for review and written by "Write changes" (api/staged.py).
    stage_changes: bool = True
    # An open page reloads its lists when the library changes in the background
    # (a workflow, a scan, another tab); off: only the Review count, on focus.
    follow_changes: bool = False
    # Folders rename templates are relative to (globs allowed). Empty = the
    # TGGR_LIBRARY_ROOTS env var, else the music directories.
    library_roots: list[str] = []
    # Library roots switched off: not scanned, their tracks not in the DB.
    inactive_libraries: list[str] = []
    # Libraries checked against a layout (core/layout.py): the standard one
    # (rename_template), or the library's own override below.
    layout_libraries: list[str] = []
    library_templates: dict[str, str] = {}
    # Groups you make (core/groups.py); there are none by default.
    groups: list[Group] = []
    # Where new cover art goes (core/covers.py): folder (cover.jpg) | tracks (embedded) | both.
    cover_target: str = "folder"
    # Art written is shrunk to these (longest side, px; 0 = as is): never blow up a folder or every track.
    cover_folder_size: int = 1200
    cover_embed_size: int = 500
    # Tags the search box looks in (core/search.py).
    search_fields: list[str] = ["title", "artist", "album", "album_artist", "genre"]
    # Quality checks left out of the Quality panel's counts (they're slow on a big
    # library); each is switched in the Quality panel, with ↻ to run it. Keys: api/library.py.
    quality_off: list[str] = []
    # Duplicate tracks (core/duplicates.py, the view's ⚙): pairs at least this likely (%) count.
    duplicate_min_likelihood: int = 60
    # ... and copies in these libraries are kept first, in this order (the rest after).
    duplicate_keep_libraries: list[str] = []
    # ... and albums (their folders) kept as both: their tracks aren't duplicates of each other.
    duplicate_keep_both: list[list[str]] = []
    # Tags panel: each tag's values open to the next tag in its list, and so on.
    browse_paths: dict[str, list[str]] = {"artist": ["album"], "album_artist": ["album"]}
    # Characters in tag values -> names (core/naming.py), as Lidarr's Media Management:
    # "Replace Illegal Characters" and "Colon Replacement" (smart|delete|dash|space_dash|space_dash_space).
    naming_replace_illegal: bool = True
    naming_colon: str = "smart"
    # Per-character choices (Settings → Layouts): {char: replacement}; the rest get naming_other.
    # None = not chosen yet: the two Lidarr settings above apply. With these set,
    # naming_colon is "smart" (smart colons) or "chars" (":" like the others).
    naming_chars: dict[str, str] | None = None
    naming_other: str = ""
    # Integrations (core/integrations.py), each optional. Keys/passwords/tokens are secrets.
    lidarr_url: str = ""
    lidarr_api_key: str = ""
    navidrome_url: str = ""
    navidrome_user: str = ""           # an admin: Subsonic startScan is admin-only
    navidrome_password: str = ""
    ma_url: str = ""
    ma_token: str = ""                 # long-lived token of an admin (music/sync needs library.manage)
    ma_providers: list[str] = []       # provider instance ids to sync; [] = all
    aurral_url: str = ""
    aurral_key: str = ""               # Aurral → Settings → General → API key
    # Unmonitor in Aurral each track it downloaded once a tggr scan finds it
    # (core/integrations.py), so a move or a new recording ID can't bring a re-download.
    aurral_unmonitor: bool = False
    # Rescan just what changed (core/integrations.py). tggr folder ->
    # Navidrome "libraryID:folder in it" ("1:" = library 1's root) / MA provider instance id.
    # Empty, or a change outside them: Navidrome scans everything, MA syncs ma_providers.
    navidrome_folders: dict[str, str] = {}
    ma_folders: dict[str, str] = {}
    # When Navidrome/MA/Aurral rescan after tggr changes files (core/integrations.py):
    # off | delay (N s after the first change) | quiet (N min after the last change).
    rescan_mode: str = "quiet"
    rescan_delay_seconds: int = 30
    rescan_quiet_minutes: int = 5
    # Album sources (core/sources.py, Settings → Album sources): Deezer and iTunes,
    # no keys. Each can be switched off.
    source_deezer: bool = True
    source_itunes: bool = True
    # Where a cover is looked for first (Find covers): caa = the Cover Art Archive.
    cover_order: list[str] = ["caa", "itunes", "deezer", "discogs"]
    # What each source may fill, and only where the tag is empty: cover, label, year.
    # iTunes has no label.
    source_fields: dict[str, list[str]] = {"deezer": ["cover", "label", "year"], "itunes": ["cover", "year"]}
    # A text-search match: "ask" (it waits for you) or "auto" (accepted at
    # source_auto_threshold or above). Barcode / ISRC matches are always accepted.
    source_search_policy: str = "ask"
    source_auto_threshold: float = 0.9
    # What the No cover source check counts (its ⚙): albums looked up with nothing found.
    sources_view_not_found: bool = True
    sources_view_not_found_before: str = ""
    # Workflows (core/workflows.py): where run reports go -- Apprise URLs, one per
    # line (mailto://, discord://, ntfy://...; a secret: they carry tokens) -- and
    # tggr's own address, for the link in each report.
    notify_urls: str = ""
    public_url: str = ""


# Album sources: where covers come from (Settings → Album sources), and what each may fill.
COVER_SOURCES = ("caa", "itunes", "deezer", "discogs")
SOURCE_FIELDS = {"deezer": ("cover", "label", "year"), "itunes": ("cover", "year")}


def get_music_dirs() -> list[str]:
    """Returns all effective music directories: env-var default + user-configured extras."""
    default = str(settings.music_dir)
    extras = _load().music_dirs
    seen: set[str] = {default}
    dirs = [default]
    for d in extras:
        if d not in seen:
            seen.add(d)
            dirs.append(d)
    return dirs


def get_scan_dirs() -> list[str]:
    """
    What a full scan walks. With library roots configured: the active roots
    only -- so a read-only reference mount beside them (e.g. the pre-tidy
    original) isn't scanned and can't be edited by accident. Without roots:
    the music directories, as before.
    """
    s = _load()
    if not (s.library_roots or settings.library_roots):
        return get_music_dirs()
    off = {os.path.normpath(p) for p in s.inactive_libraries}
    return [str(r) for r in get_library_roots() if str(r) not in off]


def get_library_root_patterns() -> list[str]:
    return _load().library_roots or settings.library_roots or get_music_dirs()


def get_library_roots():
    from core.fileops import expand_roots
    return expand_roots(get_library_root_patterns())


# The default before {album_artist_the}/{album_the} (Lidarr's naming): a saved
# copy of it was never a choice, so it follows the new default.
_OLD_DEFAULT_TEMPLATE = "{album_artist}/{album}/{track_number:02d} {title}"


def _load() -> AppSettings:
    f = settings.settings_file
    if f.exists():
        try:
            data = json.loads(f.read_text())
            for k in secrets.FIELDS:
                if isinstance(data.get(k), str):
                    data[k] = secrets.unseal(data[k], k)
            s = AppSettings(**data)
        except Exception:
            return AppSettings()
        known = data.get("scan_tags_known") or _TAGS_BEFORE_KNOWN
        new = [t for t in ALL_SCAN_TAGS if t not in known and t not in s.scan_tags]
        if new:
            s.scan_tags = [*s.scan_tags, *new]
        if s.rename_template.strip() == _OLD_DEFAULT_TEMPLATE:
            s.rename_template = AppSettings.model_fields["rename_template"].default
        return s
    return AppSettings()


# The scan tags before scan_tags_known was kept (label came after).
_TAGS_BEFORE_KNOWN = ["title", "artist", "album", "album_artist", "year", "genre", "track_number", "disc_number",
                      "comment", "composer", "bpm", "lyrics", "compilation"]


def _save(s: AppSettings) -> None:
    settings.config_dir.mkdir(parents=True, exist_ok=True)
    data = s.model_dump()
    data["scan_tags_known"] = list(ALL_SCAN_TAGS)
    for k in secrets.FIELDS:
        data[k] = secrets.seal(data[k])
    settings.settings_file.write_text(json.dumps(data, indent=2))


@router.get("")
def get_settings():
    from core import integrations, retention
    s = _load()
    return {
        **s.model_dump(),
        # Keys and tokens never leave the server: only whether each is set.
        **{k: "" for k in secrets.FIELDS},
        "secrets_set": {k: bool(getattr(s, k)) for k in secrets.FIELDS},
        "secrets_encrypted": secrets.enabled(),
        "rescans": integrations.last,
        "rescan_pending": integrations.pending(),
        "default_music_dir": str(settings.music_dir),
        "env_library_roots": settings.library_roots,
        "effective_library_roots": [str(r) for r in get_library_roots()],
        "retention_last": retention.last,
    }


@router.get("/libraries")
def list_libraries():
    """Every library root: on/off, writable, tracks in the DB."""
    from core.database import db
    s = _load()
    off = {os.path.normpath(p) for p in s.inactive_libraries}
    out = []
    with db() as conn:
        for r in get_library_roots():
            p = str(r)
            n = conn.execute(
                "SELECT COUNT(*) FROM tracks WHERE directory = ? OR substr(directory, 1, ?) = ?",
                (p, len(p) + 1, p + "/"),
            ).fetchone()[0]
            out.append({"path": p, "name": r.name, "parent": str(r.parent), "active": p not in off,
                        "writable": os.access(p, os.W_OK), "tracks": n,
                        "layout": p in {os.path.normpath(x) for x in s.layout_libraries},
                        "template": s.library_templates.get(p, "")})
    return out


class SourceTest(BaseModel):
    value: str = ""                    # typed, not saved yet; "" = the saved one
    app_id: str | None = None          # LRCLIB: as typed (None = the saved one)
    url: str | None = None             # integrations: as typed (None = the saved one)
    user: str | None = None            # Navidrome: as typed (None = the saved one)


@router.post("/test/{source}")
def test_source(source: str, req: SourceTest):
    """Check a key/token against its service (Settings → Integrations / Metadata → Test)."""
    from core import sourcetest
    s = _load()
    if source == "acoustid":
        key = req.value.strip() or s.acoustid_api_key or settings.acoustid_api_key
        return sourcetest.acoustid(key) if key else {"ok": False, "message": "No AcoustID key to test"}
    if source == "discogs":
        token = req.value.strip() or s.discogs_token
        return sourcetest.discogs(token) if token else {"ok": False, "message": "No Discogs token to test"}
    if source == "lrclib":
        key = req.value.strip() or s.lrclib_api_key
        app_id = (req.app_id if req.app_id is not None else s.lrclib_app_id).strip()
        if not (key or app_id):
            return {"ok": False, "message": "No LRCLIB app ID or key to test"}
        return sourcetest.lrclib(key, app_id)
    if source in ("deezer", "itunes"):
        from core.providers import deezer, itunes
        return (deezer if source == "deezer" else itunes).test()
    from core import integrations
    def typed(v, saved):
        return (v if v is not None else saved).strip()
    if source == "lidarr":
        url, key = typed(req.url, s.lidarr_url), req.value.strip() or s.lidarr_api_key
        if not (url and key):
            return {"ok": False, "message": "Lidarr needs a URL and an API key"}
        return integrations.test_lidarr(url, key)
    if source == "navidrome":
        url, user = typed(req.url, s.navidrome_url), typed(req.user, s.navidrome_user)
        password = req.value or s.navidrome_password
        if not (url and user and password):
            return {"ok": False, "message": "Navidrome needs a URL, a user and a password"}
        return integrations.test_navidrome(url, user, password)
    if source == "music_assistant":
        url, token = typed(req.url, s.ma_url), req.value.strip() or s.ma_token
        if not (url and token):
            return {"ok": False, "message": "Music Assistant needs a URL and a token"}
        return integrations.test_ma(url, token)
    if source == "aurral":
        url, key = typed(req.url, s.aurral_url), req.value.strip() or s.aurral_key
        if not (url and key):
            return {"ok": False, "message": "Aurral needs a URL and an API key"}
        return integrations.test_aurral(url, key)
    raise HTTPException(404, "Unknown source")


@router.get("/lidarr-naming")
def lidarr_naming():
    """Lidarr's file-naming choices, for Settings → Layouts → Copy from Lidarr."""
    from core import integrations
    s = _load()
    if not (s.lidarr_url and s.lidarr_api_key):
        raise HTTPException(400, "Set Lidarr's URL and API key in Settings → Integrations first")
    try:
        return integrations.lidarr_naming(s.lidarr_url, s.lidarr_api_key)
    except ValueError as exc:
        raise HTTPException(502, str(exc))


@router.post("/rescan")
def rescan_players():
    """Ask Navidrome / Music Assistant / Aurral to rescan now (normally automatic after writes)."""
    from core import integrations
    integrations.cancel_pending()          # this one covers whatever was waiting
    return integrations.rescan_now()


@router.post("/aurral/unmonitor")
def aurral_unmonitor(dry_run: bool = True):
    """
    Unmonitor in Aurral the tracks it downloaded that tggr has scanned (dry_run:
    only list them). Normally automatic after each scan (aurral_unmonitor).
    """
    from core import integrations
    s = _load()
    if not (s.aurral_url and s.aurral_key):
        raise HTTPException(400, "Set Aurral's URL and API key first")
    return integrations.aurral_unmonitor(s.aurral_url, s.aurral_key, dry_run=dry_run)


@router.get("/aurral/unmonitored")
def aurral_unmonitored():
    """Every Aurral track the unmonitor passes handled, with where its file is now."""
    from core import integrations
    return integrations.aurral_unmonitored_list()


class LibraryToggle(BaseModel):
    path: str
    active: bool


@router.post("/libraries")
def toggle_library(req: LibraryToggle, background_tasks: BackgroundTasks):
    """
    Switch a library off (its tracks leave the DB now, staged changes with
    them) or back on (a scan of just that library starts).
    """
    from core.database import db
    from core.tasks import active_scan, create_scan_job, run_scan_job
    path = os.path.normpath(req.path)
    if path not in {str(r) for r in get_library_roots()}:
        raise HTTPException(400, "not a library root")
    s = _load()
    off = [p for p in s.inactive_libraries if os.path.normpath(p) != path]
    if not req.active:
        off.append(path)
    _save(s.model_copy(update={"inactive_libraries": off}))
    if not req.active:
        with db() as conn:
            n = conn.execute(
                "DELETE FROM tracks WHERE directory = ? OR substr(directory, 1, ?) = ?",
                (path, len(path) + 1, path + "/"),
            ).rowcount
        return {"active": False, "removed": n}
    if active_scan():
        return {"active": True, "job_id": None}   # the running scan won't include it; next one will
    job_id = create_scan_job(path)
    background_tasks.add_task(run_scan_job, job_id, path)
    return {"active": True, "job_id": job_id}


@router.patch("")
def update_settings(update: AppSettings):
    sent = update.model_dump(exclude_unset=True)
    if "library_templates" in sent:
        layouts = {os.path.normpath(k): v.strip() for k, v in sent["library_templates"].items() if v.strip()}
        for root, template in layouts.items():
            _check_layout(template, f"Layout for {Path(root).name}")
        sent["library_templates"] = layouts
    if "groups" in sent:
        sent["groups"] = _check_groups(update.groups)
    if "browse_paths" in sent:
        sent["browse_paths"] = _check_browse_paths(update.browse_paths)
    if "duplicate_keep_both" in sent:
        sent["duplicate_keep_both"] = [sorted({os.path.normpath(d) for d in ds}) for ds in sent["duplicate_keep_both"] if len(set(ds)) > 1]
    if "layout_libraries" in sent:
        sent["layout_libraries"] = sorted({os.path.normpath(p) for p in sent["layout_libraries"]})
    for k in ("navidrome_folders", "ma_folders"):
        if k in sent:
            sent[k] = {os.path.normpath(p.strip()): v.strip() for p, v in sent[k].items() if p.strip() and v.strip()}
    for p, v in sent.get("navidrome_folders", {}).items():
        lib = v.partition(":")[0]
        if ":" not in v or not lib.isdigit() or int(lib) < 1:
            raise HTTPException(400, f"Navidrome folder for {p}: libraryID:folder, e.g. 1:Shared")
    if "rescan_mode" in sent and sent["rescan_mode"] not in ("off", "delay", "quiet"):
        raise HTTPException(400, "rescan_mode: off, delay or quiet")
    for k in ("rescan_delay_seconds", "rescan_quiet_minutes"):
        if k in sent and not 1 <= sent[k] <= 1440:
            raise HTTPException(400, f"{k}: 1 to 1440")
    if "album_search_fetch" in sent and not 5 <= sent["album_search_fetch"] <= 100:
        raise HTTPException(400, "album_search_fetch: 5 to 100 (MusicBrainz returns at most 100 a page)")
    if "album_search_score" in sent and not 1 <= sent["album_search_score"] <= 50:
        raise HTTPException(400, "album_search_score: 1 to 50")
    for k in ("trash_max_days", "history_max_days"):
        if k in sent and not 0 <= sent[k] <= 3650:
            raise HTTPException(400, f"{k}: 0 (keep forever) to 3650 days")
    if "cover_order" in sent:
        order = [x for x in dict.fromkeys(sent["cover_order"]) if x in COVER_SOURCES]
        sent["cover_order"] = order + [x for x in COVER_SOURCES if x not in order]
    if "source_fields" in sent:
        sent["source_fields"] = {src: sorted({f for f in fields if f in SOURCE_FIELDS[src]})
                                 for src, fields in sent["source_fields"].items() if src in SOURCE_FIELDS}
    if "source_search_policy" in sent and sent["source_search_policy"] not in ("ask", "auto"):
        raise HTTPException(400, "source_search_policy: ask or auto")
    if "source_auto_threshold" in sent and not 0.5 <= sent["source_auto_threshold"] <= 1:
        raise HTTPException(400, "source_auto_threshold: 0.5 to 1")
    for k in ("lyrics_view_not_found_before", "mb_view_not_found_before", "sources_view_not_found_before"):
        if sent.get(k):
            try:
                datetime.date.fromisoformat(sent[k])
            except ValueError:
                raise HTTPException(400, f"{k}: a date, YYYY-MM-DD") from None
    merged = _load().model_copy(update=sent)
    _save(merged)
    if "groups" in sent:              # a deleted group takes its memberships with it
        from core import groups
        from core.database import db
        with db() as conn:
            groups.forget(conn, {g.id for g in sent["groups"]})
    if {"trash_max_days", "history_max_days"} & sent.keys():
        from core import retention
        retention.run()
    from core import integrations
    integrations.settings_changed()
    return get_settings()


def _check_browse_paths(paths: dict[str, list[str]]) -> dict[str, list[str]]:
    from api.library import BROWSE_FIELDS
    out = {}
    for top, chain in paths.items():
        if top not in BROWSE_FIELDS or any(f not in BROWSE_FIELDS for f in chain):
            raise HTTPException(400, f"Unknown tag in the {top} browse path")
        if len(set([top, *chain])) != len(chain) + 1:
            raise HTTPException(400, f"A tag appears twice in the {top} browse path")
        out[top] = chain
    return out


def _check_layout(template: str, what: str) -> None:
    from core.naming import render_template
    try:
        render_template(template, _SAMPLE_TRACK, ".flac")
    except (KeyError, ValueError, IndexError) as exc:
        raise HTTPException(400, f"{what}: invalid template ({exc})")


def _check_groups(groups: list[Group]) -> list[Group]:
    """Names given and unique, ids slug-like (an existing id kept), layouts valid, Quality checks known."""
    from api.library import ISSUE_KEYS
    from core.groups import slug
    names, ids, out = set(), set(), []
    for g in groups:
        name = g.name.strip()
        if not name:
            raise HTTPException(400, "Group: a name is required")
        if name.casefold() in names:
            raise HTTPException(400, f"Group {name}: two groups have this name")
        names.add(name.casefold())
        gid = g.id if g.id and g.id not in ids and g.id == slug(g.id, set()) else slug(name, ids)
        ids.add(gid)
        if g.layout.strip():
            _check_layout(g.layout.strip(), f"Layout for group {name}")
        bad = [k for k in g.quality_off if k not in ISSUE_KEYS]
        if bad:
            raise HTTPException(400, f"Group {name}: unknown Quality check {bad[0]}")
        out.append(Group(id=gid, name=name, layout=g.layout.strip(), quality_off=sorted(set(g.quality_off))))
    return out


_SAMPLE_TRACK = {
    "title": "So What",
    "artist": "Miles Davis",
    "album": "Kind of Blue",
    "album_artist": "Miles Davis",
    "year": "1959",
    "genre": "Jazz",
    "track_number": "1",
    "disc_number": "1",
}


class RenamePreviewRequest(BaseModel):
    template: str
    tags: dict | None = None
    ext: str = ".flac"
    # With a track: the full destination under that track's library root.
    track_id: int | None = None
    # Unsaved naming choices from the form; None = the saved ones.
    smart_colon: bool | None = None
    chars: dict[str, str] | None = None
    other: str | None = None


@router.post("/rename-preview")
def rename_preview(req: RenamePreviewRequest):
    """
    Render a rename template for live UI feedback — against a sample track by
    default, or a specific track's tags/extension when provided (editor preview).
    """
    from core.naming import NamingRules, current_rules, render_template

    saved = current_rules()
    rules = NamingRules.make(
        saved.smart_colon if req.smart_colon is None else req.smart_colon,
        dict(saved.chars) if req.chars is None else req.chars,
        saved.other if req.other is None else req.other,
    )

    if req.track_id is not None:
        from core import staging
        from core.database import db

        from core.layout import folder_discs
        with db() as conn:
            row = conn.execute("SELECT * FROM tracks WHERE id = ?", (req.track_id,)).fetchone()
            discs = folder_discs(conn, [row["directory"]])[row["directory"]] if row else 0
        if not row:
            return {"ok": False, "error": "Track not found"}
        try:
            dest = staging.plan_path(row, {**dict(row), "folder_discs": discs, **(req.tags or {})},
                                     req.template, get_library_roots(), rules)
        except staging.PlanError as exc:
            return {"ok": False, "error": str(exc)}
        try:
            shown = str(Path(dest).relative_to(settings.music_dir))
        except ValueError:
            shown = dest
        return {"ok": True, "preview": shown, "path": dest}

    fields = req.tags or _SAMPLE_TRACK
    ext = req.ext or ".flac"
    try:
        rel = render_template(req.template, fields, ext, rules)
    except (KeyError, ValueError, IndexError) as exc:
        return {"ok": False, "error": f"Invalid template: {exc}"}
    return {"ok": True, "preview": rel}
