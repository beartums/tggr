"""
tggr's own log for Settings → Log: the last records kept in memory (a ring,
so it costs a fixed amount and is gone on restart -- the container log has
the rest). Secrets are masked on the way in: query/form values named like
keys or tokens, and passwords in URLs (Apprise targets, Navidrome).
"""
from __future__ import annotations

import collections
import logging
import re
import threading
import time

KEEP = 5000
_SECRET_PARAM = re.compile(
    r"(?i)\b(api[_-]?key|apikey|token|access_token|password|passwd|pass|secret|key|auth|p|t|s)=([^&\s\"']+)")
_URL_PASS = re.compile(r"(://[^:/@\s]+:)([^@\s/]+)@")
_WEBHOOK = re.compile(r"(?i)(discord(?:app)?\.com/api/webhooks/\d+/|discord://\d+/)([\w-]+)")


def redact(text: str) -> str:
    text = _URL_PASS.sub(r"\1***@", text)
    text = _WEBHOOK.sub(r"\1***", text)
    return _SECRET_PARAM.sub(lambda m: f"{m.group(1)}=***", text)


class RingHandler(logging.Handler):
    def __init__(self, keep: int = KEEP):
        super().__init__(logging.DEBUG)
        self.records: collections.deque = collections.deque(maxlen=keep)
        self.seq = 0
        self.lock_ = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if getattr(record, "_tggr_kept", False):     # reached two of our loggers
                return
            record._tggr_kept = True
            msg = record.getMessage()
            if record.exc_info and not record.exc_text:
                record.exc_text = logging.Formatter().formatException(record.exc_info)
            if record.exc_text:
                msg += "\n" + record.exc_text
            entry = {"ts": record.created, "level": record.levelname, "name": record.name,
                     "msg": redact(msg), "access": record.name == "uvicorn.access"}
            with self.lock_:
                self.seq += 1
                entry["seq"] = self.seq
                self.records.append(entry)
        except Exception:  # noqa: BLE001 -- logging must never raise
            self.handleError(record)

    def query(self, after: int = 0, level: str = "DEBUG", q: str = "", access: bool = False,
              limit: int = 1000) -> dict:
        floor = logging.getLevelName(level.upper()) if isinstance(logging.getLevelName(level.upper()), int) else 0
        q = q.casefold().strip()
        with self.lock_:
            items = list(self.records)
            last = self.seq
        out = [r for r in items if r["seq"] > after
               and logging.getLevelName(r["level"]) >= floor
               and (access or not r["access"])
               and (not q or q in r["msg"].casefold() or q in r["name"].casefold())]
        return {"records": out[-limit:], "last": last, "kept": len(items), "capacity": self.records.maxlen,
                "since": items[0]["ts"] if items else time.time()}


HANDLER = RingHandler()


def install() -> None:
    """Attach the ring to the root logger and uvicorn's (which don't propagate)."""
    for name in ("", "uvicorn", "uvicorn.access"):
        lg = logging.getLogger(name)
        if HANDLER not in lg.handlers:
            lg.addHandler(HANDLER)
