"""
MusicBrainz releases kept for missing tracks.

Every release tggr fetches (applying a match, covers, sources, the
duplicate albums dialog) is stored here with its track list; a background
job fetches the rest -- each release some track's MusicBrainz Album Id
names -- slowly, and again after REFRESH_DAYS.

An album (folder + album name) is short when its release has tracks it
lacks: on each disc it holds, the release's track positions its track
numbers don't cover; and any disc of the release no folder holds at all.
Only audio media count (a bonus DVD isn't missing). refresh(conn) computes
that for the whole library; album_short(directory, album) reads it in SQL
(the Missing tracks Quality check), gaps() gives the detail.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import Counter

from core.database import db

logger = logging.getLogger("tggr.mbreleases")

REFRESH_DAYS = 90         # an album's track list rarely changes; look again after this
MISSING_DAYS = 30         # a release MusicBrainz didn't have (merged or deleted): try again after this
JOB_GAP = 3.0             # seconds between the backfill's own requests (interactive lookups go first)
OUTAGE_STREAK = 5         # this many 503s in a row: MusicBrainz is down, not throttling us
RETRY_AFTER = (15 * 60, 3600, 4 * 3600)   # then try the backfill again after these, longest repeating
VIDEO = {"DVD-Video", "DVD", "Blu-ray", "HD-DVD", "VHS", "LaserDisc", "VCD", "SVCD", "UMD"}
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def disc_of(v) -> int:
    first = str(v or "").split("/")[0].strip()
    return int(first) if first.isdigit() and int(first) > 0 else 1


def num_of(v) -> int | None:
    first = str(v or "").split("/")[0].strip()
    return int(first) if first.isdigit() and int(first) > 0 else None


def placed(counts: dict[int, int], tracks: list) -> list[tuple[int, int | None]]:
    """
    Each track's (disc, number) on its release. A box set numbered straight
    through (1..119 across the release's 5 discs) is mapped onto those discs,
    so track 27 becomes disc 2 track 1. The discs may be tagged (each must
    then agree) or not (every file on "disc 1").
    """
    out = [(disc_of(t["disc_number"]), num_of(t["track_number"])) for t in tracks]
    nums = [(d, n) for d, n in out if n]
    if len(counts) < 2 or not nums or all(n <= counts.get(d, 0) for d, n in nums) \
            or max(n for _, n in nums) > sum(counts.values()):
        return out
    starts, at = [], 0
    for disc in sorted(counts):
        starts.append((at, disc))
        at += counts[disc]

    def where(n):
        off, disc = max(s for s in starts if s[0] < n)
        return disc, n - off
    mapped = [where(n) if n else (d, None) for d, n in out]
    if len({d for d, _ in out}) > 1 and any(n and m[0] != d for (d, n), m in zip(out, mapped)):
        return out
    return mapped


# ── Storing ───────────────────────────────────────────────────────────────────

def store(mb_album_id: str, rel: dict | None) -> None:
    """A fetched release (musicbrainz.get_release's shape), or None: MusicBrainz has no such release."""
    now = time.time()
    with db() as conn:
        if rel is None:
            conn.execute("INSERT INTO mb_releases (id, status, at) VALUES (?, 'missing', ?) "
                         "ON CONFLICT(id) DO UPDATE SET status = 'missing', at = excluded.at", (mb_album_id, now))
            conn.execute("DELETE FROM mb_release_discs WHERE release_id = ?", (mb_album_id,))
            return
        media = rel.get("media") or []
        audio = {m["disc"] for m in media if (m.get("format") or "") not in VIDEO} if media \
            else {t["disc"] for t in rel["tracks"]}
        tracks = [[t["disc"], t["position"], t.get("title"), t.get("duration")]
                  for t in rel["tracks"] if t["disc"] in audio]
        per_disc = Counter(t[0] for t in tracks)
        conn.execute("INSERT INTO mb_releases (id, status, at, title, tracklist, release) VALUES (?, 'ok', ?, ?, ?, ?) "
                     "ON CONFLICT(id) DO UPDATE SET status = 'ok', at = excluded.at, title = excluded.title,"
                     " tracklist = excluded.tracklist, release = excluded.release",
                     (mb_album_id, now, rel.get("album"), json.dumps(tracks), json.dumps(rel)))
        conn.execute("DELETE FROM mb_release_discs WHERE release_id = ?", (mb_album_id,))
        conn.executemany("INSERT INTO mb_release_discs (release_id, disc, tracks) VALUES (?, ?, ?)",
                         [(mb_album_id, d, n) for d, n in sorted(per_disc.items())])
        # The duplicate albums dialog's count (api/library.py release_sizes).
        conn.execute("INSERT OR REPLACE INTO mb_release_sizes VALUES (?, ?, ?)", (mb_album_id, len(tracks), now))


def kept(mb_album_id: str) -> dict | None:
    """The release as last fetched, if it's within REFRESH_DAYS (None: ask MusicBrainz)."""
    with db() as conn:
        row = conn.execute("SELECT release FROM mb_releases WHERE id = ? AND status = 'ok' AND at >= ?"
                           " AND release IS NOT NULL", (mb_album_id, time.time() - REFRESH_DAYS * 86400)).fetchone()
    try:
        return json.loads(row[0]) if row else None
    except ValueError:
        return None


def targets(conn) -> list[str]:
    """Release ids tracks name that aren't kept yet, or are due another look."""
    now = time.time()
    rows = conn.execute(
        "SELECT DISTINCT t.mb_album_id FROM tracks t LEFT JOIN mb_releases r ON r.id = t.mb_album_id"
        " WHERE COALESCE(t.mb_album_id, '') != '' AND (r.id IS NULL"
        " OR (r.status = 'ok' AND r.at < ?) OR (r.status = 'missing' AND r.at < ?))"
        " ORDER BY t.mb_album_id",
        (now - REFRESH_DAYS * 86400, now - MISSING_DAYS * 86400)).fetchall()
    return [r[0] for r in rows if _UUID.match(r[0])]


# ── Gaps ──────────────────────────────────────────────────────────────────────

_state: tuple | None = None
_gaps: dict[tuple[str, str], dict] = {}


def refresh(conn) -> None:
    """Recompute every album's gaps, unless nothing that matters changed since the last time."""
    global _state, _gaps
    state = conn.execute(
        "SELECT (SELECT COUNT(*) FROM tracks), (SELECT COALESCE(SUM(id), 0) FROM tracks),"
        " (SELECT MAX(COALESCE(tagged_at, 0)) FROM tracks), (SELECT MAX(scanned_at) FROM tracks),"
        " (SELECT COUNT(*) FROM mb_releases), (SELECT MAX(at) FROM mb_releases)").fetchone()
    state = tuple(state)
    if state == _state:
        return
    _gaps = compute(conn)
    _state = state


def compute(conn, keys: set[tuple[str, str]] | None = None) -> dict[tuple[str, str], dict]:
    """{(directory, album): {expected, missing: [{disc, position, title, duration}], unnumbered}} for short albums."""
    rows = conn.execute(
        "SELECT directory, COALESCE(album, '') AS a, mb_album_id, disc_number, track_number FROM tracks"
        " WHERE directory || char(0) || COALESCE(album, '') IN (SELECT directory || char(0) || COALESCE(album, '')"
        "   FROM tracks WHERE COALESCE(mb_album_id, '') != '')").fetchall()
    albums: dict[tuple[str, str], list] = {}
    for r in rows:
        albums.setdefault((r["directory"], r["a"]), []).append(r)
    rels = {}
    want = {Counter(t["mb_album_id"] for t in ts if t["mb_album_id"]).most_common(1)[0][0] for ts in albums.values()}
    for i in range(0, len(want), 500):
        chunk = list(want)[i:i + 500]
        for r in conn.execute(f"SELECT id, tracklist FROM mb_releases WHERE status = 'ok' AND id IN"
                              f" ({','.join('?' * len(chunk))})", chunk):
            rels[r["id"]] = json.loads(r["tracklist"] or "[]")
    held: dict[str, set[int]] = {}           # release -> discs some folder holds
    for ts in albums.values():
        for rid in {t["mb_album_id"] for t in ts if t["mb_album_id"]}:
            mine = [t for t in ts if t["mb_album_id"] == rid]
            counts = Counter(t[0] for t in rels.get(rid, []))
            held.setdefault(rid, set()).update(d for d, _ in placed(counts, mine))
    if keys is not None:
        albums = {k: v for k, v in albums.items() if k in keys}
    out = {}
    for key, ts in albums.items():
        rid = Counter(t["mb_album_id"] for t in ts if t["mb_album_id"]).most_common(1)[0][0]
        if rid not in rels:
            continue
        g = gap(rels[rid], ts, held.get(rid, set()))
        if g:
            out[key] = g
    return out


def gap(tracklist: list, tracks: list, held_anywhere: set[int]) -> dict | None:
    """One album against its release: what's missing, or None when it isn't short."""
    by_disc: dict[int, list] = {}
    for d, pos, title, dur in tracklist:
        by_disc.setdefault(d, []).append((pos, title, dur))
    have: dict[int, set[int]] = {}
    unnumbered: Counter = Counter()
    for d, n in placed({k: len(v) for k, v in by_disc.items()}, tracks):
        if n is None:
            unnumbered[d] += 1
        else:
            have.setdefault(d, set()).add(n)
    discs = set(have) | set(unnumbered)
    # Folder-per-disc sets: a disc another folder holds isn't missing here.
    expect = (discs | (set(by_disc) - held_anywhere)) & set(by_disc)
    missing, count = [], 0
    for d in sorted(expect):
        lacking = [(p, title, dur) for p, title, dur in by_disc[d] if p not in have.get(d, set())]
        short = max(0, len(lacking) - unnumbered[d])   # an unnumbered track may be one of them
        count += short
        if short and not unnumbered[d]:
            missing += [{"disc": d, "position": p, "title": title, "duration": dur} for p, title, dur in lacking]
    if not count:
        return None
    return {"expected": sum(len(by_disc[d]) for d in expect), "missing_count": count, "missing": missing,
            "discs": len(by_disc)}


def straight_through(conn, rows: list) -> list[dict]:
    """
    Albums among these track rows numbered straight through their release's
    discs (placed() maps them), with each track's disc and number as the
    release has them: [{directory, album, release, tracks: [{id, filename,
    disc_number, track_number, new_disc, new_track}]}]. Rows need
    directory, album, mb_album_id, disc_number, track_number, id, filename.
    """
    albums: dict[tuple[str, str], list] = {}
    for r in rows:
        if r["mb_album_id"]:
            albums.setdefault((r["directory"], r["album"] or ""), []).append(r)
    rids = {r["mb_album_id"] for ts in albums.values() for r in ts}
    counts: dict[str, Counter] = {}
    for i in range(0, len(rids), 500):
        chunk = list(rids)[i:i + 500]
        for r in conn.execute(f"SELECT id, tracklist FROM mb_releases WHERE status = 'ok' AND id IN"
                              f" ({','.join('?' * len(chunk))})", chunk):
            counts[r["id"]] = Counter(t[0] for t in json.loads(r["tracklist"] or "[]"))
    out = []
    for (directory, album), ts in sorted(albums.items()):
        rid = Counter(t["mb_album_id"] for t in ts).most_common(1)[0][0]
        if rid not in counts:
            continue
        mine = [t for t in ts if t["mb_album_id"] == rid]
        was = [(disc_of(t["disc_number"]), num_of(t["track_number"])) for t in mine]
        now = placed(counts[rid], mine)
        if now == was:
            continue
        nd = len(counts[rid])
        tracks = [{"id": t["id"], "filename": t["filename"],
                   "disc_number": t["disc_number"] or "", "track_number": t["track_number"] or "",
                   "new_disc": f"{d}/{nd}", "new_track": f"{n}/{counts[rid][d]}"}
                  for t, (d, n) in zip(mine, now) if n]
        tracks = [t for t in tracks if (t["new_disc"], t["new_track"]) != (t["disc_number"], t["track_number"])]
        if tracks:
            out.append({"directory": directory, "album": album, "release": rid,
                        "tracks": sorted(tracks, key=lambda t: (int(t["new_disc"].split("/")[0]),
                                                                int(t["new_track"].split("/")[0])))})
    return out


def album_short(directory: str, album: str | None) -> int:
    """SQL: 1 when this folder + album lacks tracks its release has (refresh() first)."""
    return 1 if (directory, album or "") in _gaps else 0


def info(keys: set[tuple[str, str]]) -> dict[tuple[str, str], dict]:
    return {k: _gaps[k] for k in keys if k in _gaps}


def expected(conn, keys: set[tuple[str, str]]) -> dict[tuple[str, str], int]:
    """Each album's track count by its release (short or not): the album list's "of N"."""
    refresh(conn)
    out: dict[tuple[str, str], int] = {}
    if not keys:
        return out
    rows = conn.execute(
        "SELECT directory, COALESCE(album, '') AS a, mb_album_id, disc_number, track_number FROM tracks"
        " WHERE COALESCE(mb_album_id, '') != '' AND directory IN (SELECT value FROM json_each(?))",
        [json.dumps(sorted({d for d, _ in keys}))]).fetchall()
    per: dict[tuple[str, str], list] = {}
    for r in rows:
        if (r["directory"], r["a"]) in keys:
            per.setdefault((r["directory"], r["a"]), []).append(r)
    rids = {Counter(t["mb_album_id"] for t in ts).most_common(1)[0][0] for ts in per.values()}
    discs: dict[str, dict[int, int]] = {}
    for i in range(0, len(rids), 500):
        chunk = list(rids)[i:i + 500]
        for r in conn.execute(f"SELECT release_id, disc, tracks FROM mb_release_discs WHERE release_id IN"
                              f" ({','.join('?' * len(chunk))})", chunk):
            discs.setdefault(r["release_id"], {})[r["disc"]] = r["tracks"]
    for k, ts in per.items():
        rid = Counter(t["mb_album_id"] for t in ts).most_common(1)[0][0]
        if rid not in discs:
            continue
        if k in _gaps:
            out[k] = _gaps[k]["expected"]
        else:   # not short: the discs it holds
            out[k] = sum(discs[rid].get(d, 0) for d in {d for d, _ in placed(discs[rid], ts)}) or None
    return {k: v for k, v in out.items() if v}


# ── The backfill ──────────────────────────────────────────────────────────────

_wake: asyncio.Event | None = None


def wake() -> None:
    """After a full scan: look for new release ids now, not at the next poll."""
    if _wake is not None:
        _wake.set()


async def run(job_id: str, ids: list[str]) -> str:
    """Fetch these releases, JOB_GAP apart. 'done', 'cancelled' or 'outage'."""
    import musicbrainzngs
    from core.providers import musicbrainz as mbp
    from core.providers.mbpacer import PACER
    from core.tasks import _CANCEL, _update_job

    _update_job(job_id, status="running", phase="releases", total=len(ids), scanned=0, changed=0)
    done = kept = 0
    try:
        for rid in ids:
            if job_id in _CANCEL:
                _update_job(job_id, status="cancelled", phase=None, finished_at=time.time())
                return "cancelled"
            try:
                rel = await asyncio.to_thread(mbp.get_release, rid, True)
                kept += rel is not None
            except musicbrainzngs.WebServiceError as exc:
                if PACER.busy_streak >= OUTAGE_STREAK:
                    _update_job(job_id, status="paused", phase=None, finished_at=time.time(), scanned=done,
                                changed=kept, error="MusicBrainz isn't answering (HTTP 503s); trying again later")
                    logger.info("releases %s paused after %d: %s", job_id, done, exc)
                    return "outage"
                logger.info("release %s: %s", rid, exc)
            done += 1
            _update_job(job_id, scanned=done, changed=kept)
            await asyncio.sleep(JOB_GAP)
        _update_job(job_id, status="done", phase=None, finished_at=time.time(), scanned=done, changed=kept)
        logger.info("releases %s done: %d of %d kept", job_id, kept, done)
        return "done"
    except Exception as exc:
        _update_job(job_id, status="error", phase=None, finished_at=time.time(), error=str(exc))
        logger.exception("releases %s failed: %s", job_id, exc)
        return "error"
    finally:
        _CANCEL.discard(job_id)


async def backfill_loop() -> None:
    """Every 10 minutes (or woken by a full scan), fetch the releases due; after an outage, wait longer each time."""
    global _wake
    from core.tasks import active_scan, create_scan_job
    _wake = asyncio.Event()
    outages = 0
    await asyncio.sleep(60)            # let startup settle
    while True:
        delay = 600
        try:
            with db() as conn:
                ids = targets(conn)
            if ids and not active_scan("mb_releases"):
                outcome = await run(create_scan_job(kind="mb_releases"), ids)
                if outcome == "outage":
                    delay = RETRY_AFTER[min(outages, len(RETRY_AFTER) - 1)]
                    outages += 1
                elif outcome == "done":
                    outages = 0
        except Exception:
            logger.exception("release backfill")
        _wake.clear()
        if outages:                    # backing off: a scan doesn't cut the wait short
            await asyncio.sleep(delay)
            continue
        try:
            await asyncio.wait_for(_wake.wait(), delay)
        except asyncio.TimeoutError:
            pass
