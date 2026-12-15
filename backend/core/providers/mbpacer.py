"""
One pace for every MusicBrainz request tggr makes: never more than one a
second (their rule), with a little jitter to keep us out of step with other
clients on the same IP.

A 503 is one of two things, told apart by its message:
- "currently busy": MusicBrainz is overloaded for everyone, and refuses a
  share of all requests at random (a third of them, on bad days). Backing
  off doesn't help -- the next request has the same odds -- so the first
  FREE_BUSY in a row are retried at the normal pace. Past that it looks like
  an outage, and the gap doubles (up to CEIL).
- "exceeding the allowable rate limit" (or a 429): that's us. The gap
  doubles at once.
Either way a Retry-After is honoured. Each success halves the gap back to
FLOOR; idle time shrinks it too. (Doubling on every 503 and shrinking a tenth
per success climbed to the ceiling whenever more than ~1 in 8 requests were
refused: a 33% busy rate made album lookups take minutes.)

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
UP, DOWN = 2.0, 0.5
FREE_BUSY = 3         # "busy" 503s in a row retried at the normal pace; then back off
ATTEMPTS = 8          # per request; then NetworkError (at a 33% busy rate, 8 misses in a row: 1 in 7,000)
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

    def busy(self, retry_after: float | None = None, ours: bool = True) -> float:
        """A refusal. `ours`: it's our rate (or we can't tell); else MusicBrainz is busy for everyone."""
        with self.lock:
            self.busy_streak += 1
            grow = UP if ours or self.busy_streak > FREE_BUSY else 1.0
            self.gap = min(CEIL, max(self.gap * grow, retry_after or 0))
            self.next = max(self.next, time.monotonic() + self.gap)
            return self.gap


PACER = Pacer()


def _retry_after(exc) -> float | None:
    try:
        v = exc.headers.get("Retry-After")
        return min(CEIL, float(v)) if v else None
    except (AttributeError, TypeError, ValueError):
        return None


def _overloaded(exc) -> bool:
    """A 503 saying MusicBrainz is busy for everyone ("currently busy"), not that we're over our rate."""
    if exc.code != 503:
        return False
    try:
        body = (exc.read() or b"")[:500].decode("utf-8", "replace").lower()
    except Exception:  # noqa: BLE001 -- no body: assume the worst (ours)
        return False
    return "busy" in body and "rate limit" not in body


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
            everyone = _overloaded(exc)
            gap = PACER.busy(_retry_after(exc), ours=not everyone)
            logger.info("MusicBrainz %s (HTTP %d): next request in %.0fs",
                        "busy" if everyone else "says slow down", exc.code, gap)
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
