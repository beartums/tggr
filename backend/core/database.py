import sqlite3
from contextlib import contextmanager
from typing import Generator

from core.config import settings
from core.multivalue import has_value_sql


def get_conn() -> sqlite3.Connection:
    """Return a raw connection. Caller is responsible for commit/close."""
    # timeout: how long a write waits for another connection's transaction (a scan
    # batch, a staged edit) before "database is locked". The default 5 s was too short.
    conn = sqlite3.connect(str(settings.db_path), check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    # has_value(column, v): v is one of the ';'-separated values in column.
    conn.create_function("has_value", 2, has_value_sql, deterministic=True)
    # layout_path(path, title, ...): where the library's layout puts a track.
    from core.layout import COLUMNS, sql_function
    conn.create_function("layout_path", len(COLUMNS), sql_function())
    # group_layout_conflict(group ids): two of a track's groups have different layouts.
    from core.layout import conflict_function
    conn.create_function("group_layout_conflict", 1, conflict_function())
    # dup_rank(id) / dup_album(directory): duplicate groups (core/duplicates.py).
    from core import duplicates
    conn.create_function("dup_rank", 1, duplicates.dup_rank)
    conn.create_function("dup_album", 1, duplicates.dup_album)
    # album_short(directory, album): lacks tracks its MusicBrainz release has (core/mbreleases.py).
    from core import mbreleases
    conn.create_function("album_short", 2, mbreleases.album_short)
    # q_match(mode, q, field, ...): the search box's glob/regex modes (core/search.py).
    from core.search import q_match
    conn.create_function("q_match", -1, q_match, deterministic=True)
    return conn


@contextmanager
def db() -> Generator[sqlite3.Connection, None, None]:
    """Context manager: auto-commit on success, rollback on exception."""
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _migrate(conn) -> None:
    """Add columns introduced after a DB was first created."""
    have = {r[1] for r in conn.execute("PRAGMA table_info(tracks)")}
    for col, decl in (
        ("bitrate", "INTEGER"),
        ("sample_rate", "INTEGER"),
        ("channels", "INTEGER"),
        ("composer", "TEXT"),
        ("bpm", "TEXT"),
        ("lyrics", "TEXT"),
        ("compilation", "TEXT"),
        ("has_cover", "INTEGER"),      # embedded cover art: 1/0, NULL = not read yet
        ("cover_width", "INTEGER"),    # ...its size in px and bytes
        ("cover_height", "INTEGER"),
        ("cover_bytes", "INTEGER"),
        ("mb_release_group_id", "TEXT"),
        ("mb_release_track_id", "TEXT"),
        ("rg_track_gain", "TEXT"),     # ReplayGain as written in the file ("-6.21 dB", "0.987654")
        ("rg_track_peak", "TEXT"),
        ("rg_album_gain", "TEXT"),
        ("rg_album_peak", "TEXT"),
        ("mb_disc_id", "TEXT"),        # from a CD rip (core/tagger.py DISC_FIELDS)
        ("cd_toc", "TEXT"),
        ("barcode", "TEXT"),
        ("isrc", "TEXT"),
        ("rip_match", "TEXT"),
        ("rip_quality", "TEXT"),
        ("label", "TEXT"),
        ("first_scanned_at", "REAL"),  # when the scanner first saw it (core/firstseen.py)
        ("aurral_ids", "TEXT"),        # Aurral's AURRAL_IDS tag (JSON), on files it downloaded
    ):
        if col not in have:
            conn.execute(f"ALTER TABLE tracks ADD COLUMN {col} {decl}")
    # Staging steps record what they changed TO (for Review), not just what
    # they replaced (for undo). Steps from before this have no details.
    # Scan jobs: scope, phase and changed-file count, for the Background page.
    jobs = {r[1] for r in conn.execute("PRAGMA table_info(scan_jobs)")}
    # kind: 'scan', or 'lyrics' for a background lyrics lookup (core/lyricsjob.py).
    for col, decl in (("directory", "TEXT"), ("phase", "TEXT"), ("changed", "INTEGER"),
                      ("kind", "TEXT NOT NULL DEFAULT 'scan'")):
        if jobs and col not in jobs:
            conn.execute(f"ALTER TABLE scan_jobs ADD COLUMN {col} {decl}")
    # Aurral tracks tggr has unmonitored (core/integrations.py), by the recording
    # Aurral asked for: done = unmonitored (or already was), missing = Aurral has no
    # such track. Errors aren't kept, so the next pass tries again.
    conn.execute("CREATE TABLE IF NOT EXISTS aurral_unmonitored (track_mbid TEXT PRIMARY KEY,"
                 " album_mbid TEXT, status TEXT NOT NULL, at REAL NOT NULL)")
    # What each one was, so the list survives the file moving or going: status
    # unmonitored = tggr did it, already = Aurral wasn't monitoring it, missing = not in Aurral
    # ("done" = unmonitored or already, from before these columns).
    have = {r[1] for r in conn.execute("PRAGMA table_info(aurral_unmonitored)")}
    for col in ("aurral_id", "title", "artist", "album", "path"):
        if col not in have:
            conn.execute(f"ALTER TABLE aurral_unmonitored ADD COLUMN {col} TEXT")
    # The whole release as musicbrainz.get_release returns it (JSON), so a match
    # or a search's ranking reads it here instead of asking MusicBrainz again.
    have = {r[1] for r in conn.execute("PRAGMA table_info(mb_releases)")}
    if have and "release" not in have:
        conn.execute("ALTER TABLE mb_releases ADD COLUMN release TEXT")
    # The cover image in each album folder (core/covers.py), found at scan time.
    conn.execute("CREATE TABLE IF NOT EXISTS folder_covers (directory TEXT PRIMARY KEY, name TEXT NOT NULL,"
                 " width INTEGER, height INTEGER, bytes INTEGER)")
    # A folder's cover image held for review (core/staging.py): token = "set:<stored image>"
    # (core/coverstore.py) or "none" to remove it.
    conn.execute("CREATE TABLE IF NOT EXISTS staged_folder_covers (directory TEXT PRIMARY KEY,"
                 " token TEXT NOT NULL, staged_at REAL NOT NULL)")
    # Each album folder's album on Deezer / iTunes (core/sourcelinks.py): linked
    # (confirmed by a barcode / ISRC, or by you) or looked up and not found.
    conn.execute("CREATE TABLE IF NOT EXISTS source_links (directory TEXT NOT NULL, source TEXT NOT NULL,"
                 " album_id TEXT, method TEXT, score REAL, reasons TEXT, confirmed INTEGER NOT NULL DEFAULT 0,"
                 " status TEXT NOT NULL, info TEXT, at REAL NOT NULL, PRIMARY KEY (directory, source))")
    # Audio files tggr can't read (WAV, WMA, m4p...): never tracks, so listed here
    # by the scanner to show greyed in the track list and Files tree with why
    # (core/unreadable.py). Replaced for the scanned roots on every scan.
    conn.execute("CREATE TABLE IF NOT EXISTS unreadable (path TEXT PRIMARY KEY, directory TEXT NOT NULL,"
                 " filename TEXT NOT NULL, ext TEXT NOT NULL, size INTEGER NOT NULL DEFAULT 0)")
    conn.execute("CREATE INDEX IF NOT EXISTS unreadable_dir ON unreadable(directory)")
    # The last count of each Quality check (api/library.py): shown for checks turned off.
    conn.execute("CREATE TABLE IF NOT EXISTS quality_results (key TEXT PRIMARY KEY, tracks INTEGER NOT NULL,"
                 " albums INTEGER NOT NULL, checked_at REAL NOT NULL)")
    # A staged move's choice about its folder's other files (core/extras.py): NULL = the default.
    if "extras" not in {r[1] for r in conn.execute("PRAGMA table_info(staged)")}:
        conn.execute("ALTER TABLE staged ADD COLUMN extras INTEGER")
    # Workflows (core/workflows.py): saved step lists, their runs (with each
    # album's outcome), and the album folders a workflow has already handled.
    conn.execute("CREATE TABLE IF NOT EXISTS workflows (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                 " name TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, schedule TEXT,"
                 " steps TEXT NOT NULL, last_due REAL, created_at REAL NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS workflow_runs (id TEXT PRIMARY KEY, workflow_id INTEGER,"
                 " name TEXT NOT NULL, trigger TEXT NOT NULL, dry_run INTEGER NOT NULL DEFAULT 0,"
                 " status TEXT NOT NULL, phase TEXT, done INTEGER NOT NULL DEFAULT 0,"
                 " total INTEGER NOT NULL DEFAULT 0, started_at REAL NOT NULL, finished_at REAL,"
                 " counts TEXT, albums TEXT, notes TEXT, change_id INTEGER, error TEXT)")
    conn.execute("CREATE INDEX IF NOT EXISTS workflow_runs_wf ON workflow_runs(workflow_id, started_at)")
    conn.execute("CREATE TABLE IF NOT EXISTS workflow_seen (workflow_id INTEGER NOT NULL,"
                 " directory TEXT NOT NULL, signature TEXT NOT NULL, outcome TEXT NOT NULL,"
                 " at REAL NOT NULL, PRIMARY KEY (workflow_id, directory))")
    steps = {r[1] for r in conn.execute("PRAGMA table_info(staged_steps)")}
    if "after" not in steps:
        conn.execute("ALTER TABLE staged_steps ADD COLUMN after TEXT")


# What an open page shows (tracks, staged changes, History, workflows and their
# runs) bumps one counter, kept by triggers so every write path counts: the
# page polls it (GET /api/generation) to notice changes made in the background.
_GEN_TABLES = {
    "tracks": ("INSERT", "DELETE", "UPDATE"),
    "staged": ("INSERT", "DELETE", "UPDATE"),
    "staged_dirs": ("INSERT", "DELETE", "UPDATE"),
    "change_log": ("INSERT", "DELETE", "UPDATE"),
    "workflows": ("INSERT", "DELETE", "UPDATE"),
    "workflow_runs": ("INSERT", "DELETE"),
}


def _generation(conn) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS generation (id INTEGER PRIMARY KEY CHECK (id = 1),"
                 " n INTEGER NOT NULL)")
    conn.execute("INSERT OR IGNORE INTO generation (id, n) VALUES (1, 0)")
    bump = "UPDATE generation SET n = n + 1 WHERE id = 1;"
    for table, ops in _GEN_TABLES.items():
        for op in ops:
            conn.execute(f"CREATE TRIGGER IF NOT EXISTS gen_{table}_{op.lower()} AFTER {op} ON {table}"
                         f" BEGIN {bump} END")
    # A run's progress ticks don't count; its finishing (status) does.
    conn.execute("CREATE TRIGGER IF NOT EXISTS gen_workflow_runs_status AFTER UPDATE OF status ON workflow_runs"
                 f" WHEN NEW.status IS NOT OLD.status BEGIN {bump} END")


def generation(conn) -> int:
    r = conn.execute("SELECT n FROM generation WHERE id = 1").fetchone()
    return r[0] if r else 0


def _fts(conn) -> None:
    """The search index over search.FTS_FIELDS, kept in step by triggers; rebuilt
    once when that list changes."""
    from core.search import FTS_FIELDS
    have = [r[1] for r in conn.execute("PRAGMA table_info(tracks_fts)")]
    if have == list(FTS_FIELDS):
        return
    cols = ", ".join(FTS_FIELDS)
    new = ", ".join(f"new.{c}" for c in FTS_FIELDS)
    old = ", ".join(f"old.{c}" for c in FTS_FIELDS)
    conn.executescript(f"""
        DROP TRIGGER IF EXISTS tracks_ai;
        DROP TRIGGER IF EXISTS tracks_ad;
        DROP TRIGGER IF EXISTS tracks_au;
        DROP TABLE IF EXISTS tracks_fts;
        CREATE VIRTUAL TABLE tracks_fts USING fts5({cols}, content=tracks, content_rowid=id);
        CREATE TRIGGER tracks_ai AFTER INSERT ON tracks BEGIN
            INSERT INTO tracks_fts(rowid, {cols}) VALUES (new.id, {new});
        END;
        CREATE TRIGGER tracks_ad AFTER DELETE ON tracks BEGIN
            INSERT INTO tracks_fts(tracks_fts, rowid, {cols}) VALUES ('delete', old.id, {old});
        END;
        CREATE TRIGGER tracks_au AFTER UPDATE ON tracks BEGIN
            INSERT INTO tracks_fts(tracks_fts, rowid, {cols}) VALUES ('delete', old.id, {old});
            INSERT INTO tracks_fts(rowid, {cols}) VALUES (new.id, {new});
        END;
        INSERT INTO tracks_fts(tracks_fts) VALUES ('rebuild');
    """)


def init_db() -> None:
    with db() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS tracks (
                id                 INTEGER PRIMARY KEY AUTOINCREMENT,
                path               TEXT UNIQUE NOT NULL,
                filename           TEXT NOT NULL,
                directory          TEXT NOT NULL,
                format             TEXT NOT NULL,
                size               INTEGER,
                mtime              REAL,
                duration           REAL,
                bitrate            INTEGER,
                sample_rate        INTEGER,
                channels           INTEGER,
                title              TEXT,
                artist             TEXT,
                album              TEXT,
                album_artist       TEXT,
                year               TEXT,
                genre              TEXT,
                track_number       TEXT,
                disc_number        TEXT,
                comment            TEXT,
                composer           TEXT,
                bpm                TEXT,
                lyrics             TEXT,
                compilation        TEXT,
                mb_track_id        TEXT,
                mb_artist_id       TEXT,
                mb_album_id        TEXT,
                mb_album_artist_id TEXT,
                mb_release_group_id TEXT,
                mb_release_track_id TEXT,
                scanned_at         REAL NOT NULL,
                tagged_at          REAL
            );

            CREATE INDEX IF NOT EXISTS idx_tracks_directory
                ON tracks(directory);
            CREATE INDEX IF NOT EXISTS idx_tracks_artist
                ON tracks(artist COLLATE NOCASE);
            CREATE INDEX IF NOT EXISTS idx_tracks_album
                ON tracks(album COLLATE NOCASE);
            CREATE INDEX IF NOT EXISTS idx_tracks_album_artist
                ON tracks(album_artist COLLATE NOCASE);

            CREATE TABLE IF NOT EXISTS scan_jobs (
                id          TEXT PRIMARY KEY,
                status      TEXT NOT NULL DEFAULT 'pending',
                started_at  REAL,
                finished_at REAL,
                total       INTEGER DEFAULT 0,
                scanned     INTEGER DEFAULT 0,
                error       TEXT
            );

            CREATE TABLE IF NOT EXISTS change_log (
                id      INTEGER PRIMARY KEY AUTOINCREMENT,
                ts      REAL NOT NULL,
                kind    TEXT NOT NULL,      -- 'tag_edit' | 'remove'
                summary TEXT NOT NULL,      -- human-readable description
                data    TEXT NOT NULL,      -- JSON snapshot for undo
                undone  INTEGER NOT NULL DEFAULT 0
            );

            -- Edits held for review until written (core/staging.py).
            CREATE TABLE IF NOT EXISTS staged (
                track_id  INTEGER PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
                tags      TEXT NOT NULL DEFAULT '{}',   -- JSON: field -> new value
                new_path  TEXT,                         -- planned move, or NULL
                staged_at REAL NOT NULL
            );

            -- Folder moves/renames held for review (core/staging.py).
            CREATE TABLE IF NOT EXISTS staged_dirs (
                src       TEXT PRIMARY KEY,
                dst       TEXT NOT NULL,
                staged_at REAL NOT NULL
            );

            -- Groups a track is in (core/groups.py), any number of them.
            -- (lyrics_members, one lyrics group per track, is no longer used.)
            CREATE TABLE IF NOT EXISTS group_members (
                track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
                group_id TEXT NOT NULL,
                PRIMARY KEY (track_id, group_id)
            );

            -- The last lyrics lookup per track: synced | plain | instrumental | missing | ...
            CREATE TABLE IF NOT EXISTS lyrics_lookups (
                track_id INTEGER PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
                status   TEXT NOT NULL,
                at       REAL NOT NULL
            );

            -- Albums looked up on MusicBrainz with nothing right found, per track:
            -- status 'missing'. Only counts while the track has no mb_album_id.
            -- A MusicBrainz release's track count (the duplicate albums dialog).
            -- MusicBrainz releases kept for missing tracks (core/mbreleases.py):
            -- status ok | missing (MusicBrainz has no such release); tracklist is
            -- JSON [[disc, position, title, seconds], ...], audio media only.
            CREATE TABLE IF NOT EXISTS mb_releases (
                id        TEXT PRIMARY KEY,
                status    TEXT NOT NULL,
                at        REAL NOT NULL,
                title     TEXT,
                tracklist TEXT
            );
            CREATE TABLE IF NOT EXISTS mb_release_discs (
                release_id TEXT NOT NULL,
                disc       INTEGER NOT NULL,
                tracks     INTEGER NOT NULL,
                PRIMARY KEY (release_id, disc)
            );
            CREATE INDEX IF NOT EXISTS idx_tracks_mb_album ON tracks(mb_album_id);

            CREATE TABLE IF NOT EXISTS mb_release_sizes (
                mb_album_id TEXT PRIMARY KEY,
                tracks      INTEGER,
                at          REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS mb_lookups (
                track_id INTEGER PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
                status   TEXT NOT NULL,
                at       REAL NOT NULL
            );

            -- Chromaprint fingerprints (fpcalc -raw, first 30 s) for duplicates by
            -- sound; stale when the file's mtime changes. fp '' = fpcalc failed.
            CREATE TABLE IF NOT EXISTS fingerprints (
                track_id INTEGER PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
                mtime    REAL,
                fp       TEXT NOT NULL
            );

            -- Undo stack for staging: what each staging action replaced.
            CREATE TABLE IF NOT EXISTS staged_steps (
                id      INTEGER PRIMARY KEY AUTOINCREMENT,
                ts      REAL NOT NULL,
                summary TEXT NOT NULL,
                data    TEXT NOT NULL,  -- JSON: track_id -> previous entry or null
                after   TEXT            -- JSON: same keys -> entry after the step
            );
        """)
        _migrate(conn)
        _fts(conn)
        _generation(conn)
