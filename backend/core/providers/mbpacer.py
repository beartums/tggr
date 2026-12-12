"""
One pace for every MusicBrainz request tggr makes (AIMD, as TCP backs off):
a 503 (MusicBrainz's "slow down", or overload) doubles the gap between
requests, up to CEIL, or takes the server's Retry-After; each success
shrinks it by a tenth, back to FLOOR (their limit is one a second). Idle
time shrinks it too, so a lookup after a bad spell doesn't wait a minute.
A little jitter keeps us out of step with other clients on the same IP.

install() swaps musicbrainzngs's own reader (8 quick retries that ignore
its rate limit) for read() below, and turns its rate limit off: this one
replaces both.
"""
from __future__ import annotations

import errno
import logging
import random
import socket
import threading
import time

import musicbrainzngs
from musicbrainzngs import musicbrainz as _mb

logger = logging.getLogger("tggr.musicbrainz")

FLOOR, CEIL = 1.0, 60.0
UP, DOWN = 2.0, 0.9
ATTEMPTS = 6          # per request; then NetworkError
RETRYABLE = {429, 500, 502, 503, 504}


class Pacer:
    def __init__(self) -> None:
        self.gap = FLOOR
        self.next = 0.0          # monotonic time the next request may start
        self.busy_streak = 0     # 503s (etc.) in a row, for the backfill's outage test
        self.lock = threading.Lock()

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            idle = now - self.next
            if idle > 0:         # nothing asked for a while: half the gap back per idle minute
                self.gap = max(FLOOR, self.gap * 0.5 ** (idle / 60))
            at = max(now, self.next)
            self.next = at + self.gap * random.uniform(1.0, 1.1)
        if at > now:
            time.sleep(at - now)

    def ok(self) -> None:
        with self.lock:
            self.busy_streak = 0
            self.gap = max(FLOOR, self.gap * DOWN)

    def busy(self, retry_after: float | None = None) -> float:
        with self.lock:
            self.busy_streak += 1
            self.gap = min(CEIL, max(self.gap * UP, retry_after or 0))
            self.next = max(self.next, time.monotonic() + self.gap)
            return self.gap


PACER = Pacer()


def _retry_after(exc) -> float | None:
    try:
        v = exc.headers.get("Retry-After")
        return min(CEIL, float(v)) if v else None
    except (AttributeError, TypeError, ValueError):
        return None


def _reset(err) -> bool:
    return isinstance(err, ConnectionResetError) or getattr(err, "errno", None) == errno.ECONNRESET


def read(opener, req, body=None, **_ignored) -> bytes:
    """musicbrainzngs's _safe_read, paced: the same errors raised, retries spaced by PACER."""
    last = None
    for _ in range(ATTEMPTS):
        PACER.wait()
        try:
            f = opener.open(req, body) if body else opener.open(req)
            data = f.read()
            PACER.ok()
            return data
        except _mb.compat.HTTPError as exc:
            if exc.code in (400, 404, 411):
                raise musicbrainzngs.ResponseError(cause=exc)
            if exc.code == 401:
                raise musicbrainzngs.AuthenticationError(cause=exc)
            if exc.code not in RETRYABLE:
                raise musicbrainzngs.ResponseError(cause=exc)
            gap = PACER.busy(_retry_after(exc))
            logger.info("MusicBrainz busy (HTTP %d): next request in %.0fs", exc.code, gap)
            last = exc
        except (_mb.compat.BadStatusLine, _mb.compat.HTTPException, socket.timeout) as exc:
            PACER.busy()
            last = exc
        except _mb.compat.URLError as exc:
            # A reset connection is MusicBrainz shedding load, like a 503: back off and retry.
            if not _reset(exc.reason):
                raise musicbrainzngs.NetworkError(cause=exc)
            gap = PACER.busy()
            logger.info("MusicBrainz reset the connection: next request in %.0fs", gap)
            last = exc
        except OSError as exc:
            if not _reset(exc):
                raise musicbrainzngs.NetworkError(cause=exc)
            PACER.busy()
            last = exc
    raise musicbrainzngs.NetworkError(f"MusicBrainz unavailable after {ATTEMPTS} tries", last)


class _DropUncaught(logging.Filter):
    """musicbrainzngs logs every element attribute it doesn't know (type-id, ...): noise."""
    def filter(self, record: logging.LogRecord) -> bool:
        return not record.getMessage().startswith(("in <ws2:", "uncaught "))


def install() -> None:
    musicbrainzngs.set_rate_limit(False)
    _mb._safe_read = read
    lg = logging.getLogger("musicbrainzngs")
    if not any(isinstance(f, _DropUncaught) for f in lg.filters):
        lg.addFilter(_DropUncaught())
