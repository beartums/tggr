"""Settings → Log: tggr's recent log records (core/logbuffer.py)."""
from fastapi import APIRouter, Query
from fastapi.responses import PlainTextResponse

from core.logbuffer import HANDLER

router = APIRouter()


@router.get("")
def get_logs(after: int = 0, level: str = "DEBUG", q: str = "", access: bool = False,
             limit: int = Query(1000, ge=1, le=5000)):
    """Records after `after` (a seq from the last call), at `level` or above,
    containing `q`; request lines (uvicorn.access) only with access."""
    return HANDLER.query(after, level, q, access, limit)


@router.get("/download", response_class=PlainTextResponse)
def download_logs(level: str = "DEBUG", q: str = "", access: bool = False):
    """The same as text, for saving."""
    import datetime
    recs = HANDLER.query(0, level, q, access, 5000)["records"]
    return "\n".join(f"{datetime.datetime.fromtimestamp(r['ts']).isoformat(sep=' ', timespec='seconds')} "
                     f"{r['level']} {r['name']}: {r['msg']}" for r in recs) + "\n"
