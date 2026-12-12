import logging
import os
import time
from contextlib import asynccontextmanager
from http.cookies import SimpleCookie

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from core.env import env

logging.basicConfig(
    level=env("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("tggr")
from core.logbuffer import install as _keep_log
_keep_log()               # Settings → Log (core/logbuffer.py)

from core.config import settings
from core.database import init_db
from core.auth import COOKIE_NAME, auth_enabled, valid_token
from api.auth import router as auth_router
from api.library import router as library_router
from api.tags import router as tags_router
from api.jobs import router as jobs_router
from api.lyrics import router as lyrics_router
from api.config import router as config_router
from api.fs import router as fs_router
from api.covers import router as covers_router
from api.lookup import router as lookup_router
from api.stream import router as stream_router
from api.spectrogram import router as spectrogram_router
from api.staged import router as staged_router
from api.backup import router as backup_router
from api.groups import router as groups_router
from api.home import router as home_router
from api.sources import router as sources_router
from api.workflows import router as workflows_router
from api.logs import router as logs_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    import asyncio
    from core.tasks import auto_scan_loop, mark_interrupted, retention_loop

    settings.config_dir.mkdir(parents=True, exist_ok=True)
    from core.secrets import seal_existing
    seal_existing()
    init_db()
    mark_interrupted()
    from core import workflows
    workflows.mark_interrupted()
    task = asyncio.create_task(auto_scan_loop())
    keep = asyncio.create_task(retention_loop())
    sched = asyncio.create_task(workflows.scheduler_loop())
    from core import mbreleases
    releases = asyncio.create_task(mbreleases.backfill_loop())
    asyncio.get_running_loop().run_in_executor(None, _reconcile_covers)
    asyncio.get_running_loop().run_in_executor(None, _fill_first_scanned)
    try:
        yield
    finally:
        task.cancel()
        keep.cancel()
        sched.cancel()
        releases.cancel()


def _reconcile_covers() -> None:
    """Startup, in the background: folder covers noted where they really are."""
    import logging
    from core.covers import reconcile_folders
    from core.database import get_conn
    try:
        conn = get_conn()
        try:
            reconcile_folders(conn)
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 -- a convenience; never stop the app over it
        logging.getLogger(__name__).exception("folder cover reconcile failed")


def _fill_first_scanned() -> None:
    """Startup, in the background: tracks from before first_scanned_at get their file's creation time."""
    from core.database import get_conn
    from core.firstseen import backfill
    try:
        conn = get_conn()
        try:
            backfill(conn)
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 -- a convenience; never stop the app over it
        logging.getLogger(__name__).exception("first-scanned backfill failed")


class AuthMiddleware:
    """
    Pure-ASGI gate for /api/* when a password is configured.

    Implemented at the ASGI layer (not BaseHTTPMiddleware) so it passes
    streaming responses — e.g. the Range-aware audio stream — through
    untouched, only short-circuiting with a 401 when the session is invalid.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and auth_enabled():
            path = scope["path"]
            if (
                path.startswith("/api/")
                and not path.startswith("/api/auth/")
                and path != "/api/health"
            ):
                cookies = SimpleCookie()
                for name, value in scope["headers"]:
                    if name == b"cookie":
                        cookies.load(value.decode("latin-1"))
                token = cookies[COOKIE_NAME].value if COOKIE_NAME in cookies else None
                if not valid_token(token):
                    resp = JSONResponse({"detail": "Authentication required"}, status_code=401)
                    await resp(scope, receive, send)
                    return
        await self.app(scope, receive, send)


app = FastAPI(title="tggr", version="0.3.0", lifespan=lifespan)
app.add_middleware(AuthMiddleware)


# While an undo runs (api/library.py _UNDO, in the background), nothing else may
# change files or history: every change request waits its turn (409). Reading
# goes on, so the page can show the undo's progress.
@app.middleware("http")
async def hold_changes_during_undo(request, call_next):
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path.startswith("/api/"):
        from api.library import _UNDO
        if _UNDO["running"]:
            from fastapi.responses import JSONResponse
            return JSONResponse({"detail": f"An undo is still running: {_UNDO['label'] or 'a change'}. "
                                           "Nothing else can change until it finishes."}, status_code=409)
    return await call_next(request)

DISK_FULL = ("tggr's config disk is full, so nothing can be saved. Check the trash: "
             "Settings → Writing → Trash (Review by date… or Empty trash).")


def _disk_full(exc: BaseException) -> bool:
    import errno
    import sqlite3
    if isinstance(exc, sqlite3.OperationalError):
        return "disk is full" in str(exc) or "database or disk is full" in str(exc)
    return isinstance(exc, OSError) and exc.errno == errno.ENOSPC

@app.get("/api/health", tags=["ops"])
def health():
    """Unauthenticated liveness/version check for monitoring."""
    return {"status": "ok", "version": app.version}


_STARTED = time.time()


def _size(p) -> int:
    try:
        return p.stat().st_size if p.is_file() else 0
    except OSError:
        return 0


@app.get("/api/about")
def about():
    """Version, build and runtime facts for the About page."""
    import platform
    import shutil
    import mutagen
    from core.database import db
    from api.config import get_scan_dirs
    with db() as conn:
        tracks = conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]
        staged = conn.execute("SELECT COUNT(*) FROM staged").fetchone()[0]
    return {
        "version": app.version,
        "image": env("IMAGE_VERSION") or None,
        "commit": env("GIT_SHA") or None,
        "built": env("BUILD_DATE") or None,
        "started": _STARTED,
        "python": platform.python_version(),
        "mutagen": mutagen.version_string,
        "tools": {t: bool(shutil.which(t)) for t in ("ffmpeg", "rsgain", "fpcalc")},
        "tracks": tracks, "staged": staged, "scan_dirs": get_scan_dirs(),
        "source": "https://github.com/beartums/tggr",
        "license": "MIT",
        "upstream": "https://github.com/rnhinson/tagger",
        "config_dir": str(settings.config_dir),
        "db_bytes": _size(settings.db_path) + _size(settings.db_path.with_name(settings.db_path.name + "-wal")),
        "trash_bytes": __import__("core.trash", fromlist=["x"]).total_bytes(),
    }


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception):
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    # A full config volume fails every write with a bare sqlite/OS error: say
    # what it means and where to free space.
    if _disk_full(exc):
        return JSONResponse({"detail": DISK_FULL}, status_code=507)
    return JSONResponse({"detail": "Internal server error"}, status_code=500)


app.include_router(auth_router, prefix="/api/auth", tags=["auth"])
app.include_router(library_router, prefix="/api/library", tags=["library"])
app.include_router(tags_router, prefix="/api/tags", tags=["tags"])
app.include_router(jobs_router, prefix="/api/jobs", tags=["jobs"])
app.include_router(lyrics_router, prefix="/api/lyrics", tags=["lyrics"])
app.include_router(config_router, prefix="/api/config", tags=["config"])
app.include_router(fs_router, prefix="/api/fs", tags=["fs"])
app.include_router(covers_router, prefix="/api/covers", tags=["covers"])
app.include_router(lookup_router, prefix="/api/lookup", tags=["lookup"])
app.include_router(stream_router, prefix="/api/stream", tags=["stream"])
app.include_router(spectrogram_router, prefix="/api/spectrogram", tags=["spectrogram"])
app.include_router(staged_router, prefix="/api/staged", tags=["staged"])
app.include_router(backup_router, prefix="/api/backup", tags=["backup"])
app.include_router(groups_router, prefix="/api/groups", tags=["groups"])
app.include_router(home_router, prefix="/api/home", tags=["home"])
app.include_router(sources_router, prefix="/api/sources", tags=["sources"])
app.include_router(workflows_router, prefix="/api/workflows", tags=["workflows"])
app.include_router(logs_router, prefix="/api/logs", tags=["logs"])

# Serve built frontend assets (production only — dev uses Vite's server)
_static = os.path.join(os.path.dirname(__file__), "static")
if os.path.isdir(_static):
    app.mount("/", StaticFiles(directory=_static, html=True), name="static")
