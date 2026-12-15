from __future__ import annotations

import asyncio
import dataclasses
import re
import shutil
import urllib.error
import urllib.request

from fastapi import APIRouter, HTTPException

from core.config import settings
from core.database import db
from core import mblookups
from core.inference import infer_tags_from_path
from core.providers.musicbrainz import MusicBrainzProvider
from api.config import _load as load_app_settings, get_music_dirs


def _acoustid_key() -> str:
    """AppSettings key takes precedence over env var."""
    app_key = load_app_settings().acoustid_api_key
    return app_key or settings.acoustid_api_key

router = APIRouter()
_mb = MusicBrainzProvider()


@router.get("/status")
def lookup_status():
    """Report which lookup methods are available."""
    acoustid_key = _acoustid_key()
    fpcalc_available = bool(acoustid_key) and shutil.which("fpcalc") is not None
    return {
        "fpcalc_installed": shutil.which("fpcalc") is not None,
        "acoustid_configured": bool(acoustid_key),
        "fpcalc_available": fpcalc_available,
        "method": "acoustid" if (acoustid_key and fpcalc_available) else "text",
    }


def _real(v: str | None) -> str | None:
    """A tag value, unless it's a ripper's placeholder ("Unknown Album")."""
    return None if albummatch.is_placeholder(v) else v


@router.post("/search/{track_id}")
async def search_track(track_id: int):
    with db() as conn:
        row = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Track not found")

    tagged = await _tagged_recording(row)
    found = await _search_track(row)
    if tagged:
        found = [tagged] + [r for r in found if not (r.get("mb_track_id") == tagged["mb_track_id"]
                                                     and r.get("mb_album_id") == tagged["mb_album_id"])]
    return found


async def _tagged_recording(row) -> dict | None:
    """The recording (and release) the track is already tagged with, as a result
    marked "tagged": MusicBrainz IDs first, before any fingerprint or search."""
    rec = row["mb_track_id"]
    if not rec or not _UUID_RE.match(rec):
        return None
    r = await _mb.lookup_by_id(rec, prefer_release=row["mb_album_id"], prefer_album=_real(row["album"]))
    if not r:
        return None
    return {**{k: v for k, v in dataclasses.asdict(r).items() if k != "raw"}, "tagged": True}


async def _search_track(row) -> list[dict]:
    acoustid_key = _acoustid_key()
    if acoustid_key:
        if not shutil.which("fpcalc"):
            raise HTTPException(400, "fpcalc not found — install libchromaprint-tools to use AcoustID")
        try:
            from core.providers.acoustid_provider import AcoustIDProvider
            results = await AcoustIDProvider(acoustid_key).lookup(row["path"], _real(row["album"]))
            if results:
                return [
                    {k: v for k, v in dataclasses.asdict(r).items() if k != "raw"}
                    for r in results
                ]
        except RuntimeError as e:
            if "fpcalc" in str(e):
                raise HTTPException(400, str(e))
            # Fingerprint failed for this file — fall back to text search

    # Text search with duration for better accuracy
    results = await _mb.search(
        title=row["title"],
        artist=row["artist"],
        album=_real(row["album"]),
        duration=row["duration"],
    )

    # Supplement with Discogs when a token is configured
    discogs_token = load_app_settings().discogs_token
    if discogs_token:
        try:
            from core.providers.discogs import DiscogsProvider
            results += await DiscogsProvider(discogs_token).search(
                title=row["title"], artist=row["artist"], album=row["album"]
            )
        except Exception:
            pass  # Discogs is best-effort; never fail the whole lookup

    results.sort(key=lambda r: r.score, reverse=True)
    return [
        {k: v for k, v in dataclasses.asdict(r).items() if k != "raw"}
        for r in results
    ]


@router.get("/release-tags/{mb_album_id}")
async def release_tags(mb_album_id: str, mb_track_id: str = ""):
    """
    What a per-track match's release gives beyond the track search: its credited
    album artist, its genres and the track's composer (Auto-fix). The release is
    cached, so an album's tracks cost one MusicBrainz request.
    """
    rel = await asyncio.to_thread(_release, mb_album_id)
    await asyncio.to_thread(mbp.release_genre, rel)
    track = next((t for t in rel["tracks"] if mb_track_id and t["mb_track_id"] == mb_track_id), None)
    album = albummatch.album_tags(rel)        # album, album artist, (original) year, genre, release ids
    if track:
        album |= {"track_number": str(track["position"]), "disc_number": str(track["disc"]),
                  "composer": track["composer"], "mb_release_track_id": track.get("mb_release_track_id")}
    keys = ("album", "album_artist", "mb_album_artist_id", "mb_release_group_id", "year", "genre", "composer",
            "track_number", "disc_number", "mb_release_track_id")
    return {k: album.get(k) for k in keys}


@router.get("/releases/{mb_track_id}")
async def list_releases(mb_track_id: str):
    """List the releases/editions a recording appears on (for the edition picker)."""
    return await _mb.list_releases(mb_track_id)


@router.post("/infer/{track_id}")
def infer_from_path(track_id: int):
    """Propose tags parsed from the file's path/name (source='filename')."""
    with db() as conn:
        row = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Track not found")
    inferred = infer_tags_from_path(row["path"], get_music_dirs())
    if not inferred:
        return None
    return {
        "title":        inferred.get("title"),
        "artist":       inferred.get("artist"),
        "album":        inferred.get("album"),
        "album_artist": inferred.get("album_artist"),
        "year":         inferred.get("year"),
        "track_number": inferred.get("track_number"),
        "disc_number":  inferred.get("disc_number"),
        "mb_track_id":  None,
        "mb_artist_id": None,
        "mb_album_id":  None,
        "mb_album_artist_id": None,
        "score":        0.5,
        "source":       "filename",
    }


_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_MAX_COVER_BYTES = 20 * 1024 * 1024  # 20 MB


def _fetch_caa(mb_album_id: str, size: int = 1200) -> tuple[str, bytes]:
    """
    Fetch the front cover from the Cover Art Archive. Raises on failure.
    A sized JPEG (250/500/1200) first -- originals can be 8 MB PNGs; 0 = the original.
    """
    if size:
        try:
            return _fetch_caa_url(f"https://coverartarchive.org/release/{mb_album_id}/front-{size}")
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
    return _fetch_caa_url(f"https://coverartarchive.org/release/{mb_album_id}/front")


def _caa_size(size: int) -> int:
    """The smallest Cover Art Archive size (250/500/1200) at least `size`; 0 = the original."""
    return next((c for c in (250, 500, 1200) if size and size <= c), 0)


def _fetch_caa_url(url: str) -> tuple[str, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "tggr/0.3.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        mime = resp.headers.get("Content-Type", "image/jpeg").split(";")[0].strip()
        data = resp.read(_MAX_COVER_BYTES + 1)
    if len(data) > _MAX_COVER_BYTES:
        raise ValueError("cover art exceeds 20 MB")
    if not mime.startswith("image/"):
        raise ValueError(f"unexpected content type: {mime}")
    return mime, data


@router.post("/cover/{track_id}")
async def apply_cover_from_mb(track_id: int, mb_album_id: str):
    """Fetch cover art from Cover Art Archive and stage it for the track."""
    # mb_album_id is interpolated into the outbound URL — require a real UUID.
    if not _UUID_RE.match(mb_album_id):
        raise HTTPException(400, "Invalid MusicBrainz album id")
    with db() as conn:
        row = conn.execute("SELECT path FROM tracks WHERE id = ?", (track_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Track not found")
    try:
        mime, data = await asyncio.to_thread(_fetch_caa, mb_album_id)
    except urllib.error.HTTPError as e:
        raise HTTPException(e.code, f"Cover Art Archive returned {e.code}")
    except Exception as e:
        raise HTTPException(502, f"Failed to fetch cover art: {e}")
    from api.tags import _finish
    with db() as conn:
        full = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
        step = staging.Step(conn, "Cover art from MusicBrainz (1 track)")
        covers.stage_track(conn, full, mime, data, load_app_settings().cover_embed_size, step)
        res = _finish(conn, step, [track_id])
    return {"ok": True, **res}


# ── Album-level match (core/albummatch.py) ────────────────────────────────────

from typing import Optional

from pydantic import BaseModel

from difflib import SequenceMatcher

from core import albummatch, covers, duplicates, staging
from core.providers import musicbrainz as mbp


class AlbumSearch(BaseModel):
    track_ids: list[int]
    album: Optional[str] = None      # override the selection's own values
    artist: Optional[str] = None
    by: str = "album"                # album | artist (releases by the artist) | track (releases containing it)
    track: Optional[str] = None      # title for by="track"
    source: str = "auto"             # auto (tags; Unknown/missing -> folder names) | names | tags
    release: Optional[str] = None    # a release to put first (one just added to MusicBrainz)
    limit: Optional[int] = None      # releases to fetch (album search); default: Settings album_search_fetch
    offset: int = 0                  # Find more: the next page, only new releases, nothing pinned
    mbid: Optional[str] = None       # a MusicBrainz release / release group ID or link: it comes before everything


_MBID_RE = re.compile(r"(?:(release|release-group)/)?([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})")


def _parse_mbid(text: str) -> tuple[str | None, str]:
    """'release' / 'release-group' (None: a bare ID, either) and the ID, from an ID or a musicbrainz.org link."""
    m = _MBID_RE.search(text or "")
    if not m:
        raise HTTPException(400, "Not a MusicBrainz release ID or link")
    return m.group(1), m.group(2).lower()


async def _by_mbid(text: str, album: str | None, n_tracks: int) -> list[dict]:
    """The release the ID names, then the other editions of its release group
    (or, for a release group ID, its editions, likeliest first)."""
    kind, mbid = _parse_mbid(text)
    rel = await asyncio.to_thread(mbp.get_release, mbid) if kind != "release-group" else None
    if kind == "release" and not rel:
        raise HTTPException(404, f"MusicBrainz has no release {mbid}")
    out: list[dict] = []
    group = mbid
    if rel:
        out.append({"mb_album_id": mbid, "album": rel["album"], "artist": rel["album_artist"],
                    "date": rel["date"], "country": rel["country"], "formats": [],
                    "discs": rel["discs"], "tracks": len(rel["tracks"]), "type": None,
                    "rg_id": rel.get("rg_id"), "score": 1.0, "by_mbid": True})
        group = rel.get("rg_id")
    eds = await asyncio.to_thread(mbp.releases_in_group, group) if group else []
    if not rel and not eds:
        raise HTTPException(404, f"MusicBrainz has no release or release group {mbid}")
    eds = [{**c, "same_group": True, **({} if rel else {"by_mbid": True})} for c in eds if c["mb_album_id"] != mbid]
    return out + albummatch.prefer_close(eds, album or (rel or {}).get("album"), n_tracks)


async def _pinned(req: "AlbumSearch", tracks: list[dict]) -> list[dict]:
    """
    Candidates that come before any search: the release just added (req.release),
    then the releases MusicBrainz has the rip's disc ID on -- an exact match.
    """
    out: list[dict] = []
    if req.release and _UUID_RE.match(req.release):
        rel = await asyncio.to_thread(mbp.get_release, req.release, False, True)   # just added or edited there
        if rel:
            out.append({"mb_album_id": req.release, "album": rel["album"], "artist": rel["album_artist"],
                        "date": rel["date"], "country": rel["country"], "formats": [], "discs": rel["discs"],
                        "tracks": len(rel["tracks"]), "type": None, "score": 1.0, "added": True})
    disc = _common(tracks, "mb_disc_id")
    if disc:
        for c in await asyncio.to_thread(mbp.releases_by_discid, disc):
            if all(c["mb_album_id"] != o["mb_album_id"] for o in out):
                out.append({**c, "by_disc_id": True})
    # MusicBrainz IDs the tracks already have: their release, then the other
    # editions of their release group, before anything found by name.
    tagged = _common(tracks, "mb_album_id")
    if tagged and _UUID_RE.match(tagged) and all(o["mb_album_id"] != tagged for o in out):
        rel = await asyncio.to_thread(mbp.get_release, tagged)
        if rel:
            out.append({"mb_album_id": tagged, "album": rel["album"], "artist": rel["album_artist"],
                        "date": rel["date"], "country": rel["country"], "formats": [],
                        "discs": rel["discs"], "tracks": len(rel["tracks"]), "type": None,
                        "rg_id": rel.get("rg_id"), "score": 1.0, "tagged": True})
    group = _common(tracks, "mb_release_group_id")
    if group and _UUID_RE.match(group):
        same = [c for c in await asyncio.to_thread(mbp.releases_in_group, group)
                if all(c["mb_album_id"] != o["mb_album_id"] for o in out)]
        out += albummatch.prefer_close([{**c, "same_group": True} for c in same], _common(tracks, "album"), len(tracks))
    for o in out:
        if group and o.get("rg_id") == group:
            o["same_group"] = True
    return out


def _selection(conn, ids: list[int]) -> list[dict]:
    """The selected tracks as staged (what a match should compare against)."""
    from api.tags import _rows
    rows = _rows(conn, ids)
    entries = staging.load(conn, [r["id"] for r in rows])
    return [staging.effective(r, entries.get(r["id"])) for r in rows]


def _common(tracks: list[dict], field: str) -> str | None:
    vals = [t.get(field) for t in tracks if not albummatch.is_placeholder(t.get(field))]
    return max(set(vals), key=vals.count) if vals else None


def _from_names(tracks: list[dict]) -> list[dict]:
    """The selection as its folder and file names say: album, artist, title (other fields kept)."""
    from api.config import get_library_roots
    from core.fileops import root_for
    roots = get_library_roots()
    out = []
    for t in tracks:
        album, artist = albummatch.names_from_path(t["path"], root_for(t["path"], roots))
        out.append({**t, "album": album, "album_artist": artist, "artist": artist,
                    "title": albummatch.name_title(t)})
    return out


def _artist_releases(artist: str, tracks: list[dict]) -> list[dict]:
    """
    "Which of this artist's releases holds these tracks?" A bare artist search
    returns whatever MusicBrainz scores highest (often obscure uploads), so
    instead look up releases by the artist containing each of your titles
    (up to 6) and order them by how many of your titles each holds.
    """
    titles = list(dict.fromkeys(albummatch.local_title(t) for t in tracks if albummatch.local_title(t)))[:6]
    if not titles:
        return mbp.search_releases(None, artist, 40)
    hits: dict[str, int] = {}
    cands: dict[str, dict] = {}
    want = albummatch._norm(artist)
    for title in titles:
        for c in mbp.releases_with_recording(title, artist):
            # MusicBrainz's artist filter is fuzzy: drop covers / other artists.
            got = albummatch._norm(c.get("artist"))
            if got and want not in got and SequenceMatcher(None, want, got).ratio() < 0.6:
                continue
            hits[c["mb_album_id"]] = hits.get(c["mb_album_id"], 0) + 1
            cands.setdefault(c["mb_album_id"], c)
    ranked = sorted(cands.values(), key=lambda c: (-hits[c["mb_album_id"]], c.get("type") != "Album",
                                                   abs((c.get("tracks") or 999) - len(tracks))))
    for c in ranked:
        c["titles_found"] = hits[c["mb_album_id"]]
    return ranked[:40]


@router.post("/album/search")
async def album_search(req: AlbumSearch):
    """Release candidates for the selection; one its files already name comes first.
    None at all: the tracks are remembered as not on MusicBrainz (core/mblookups.py)."""
    res = await _album_search(req)
    if not res["candidates"]:
        with db() as conn:
            mblookups.record(conn, req.track_ids)
    return res


class MbMissing(BaseModel):
    track_ids: list[int]


@router.post("/mb-missing")
def mark_mb_missing(req: MbMissing):
    """Mark tracks not on MusicBrainz (none of the releases offered is theirs)."""
    with db() as conn:
        mblookups.record(conn, req.track_ids)
    return {"marked": len(req.track_ids)}


def _score_first() -> int:
    from api.config import _load as load_app_settings
    return load_app_settings().album_search_score


async def _album_search(req: AlbumSearch) -> dict:
    with db() as conn:
        tracks = _selection(conn, req.track_ids)
    if not tracks:
        raise HTTPException(400, "No tracks")
    names = _from_names(tracks)
    if req.source == "names":
        tracks = names
    fallback = req.source == "auto"
    album = req.album if req.album is not None else (
        _common(tracks, "album") or (_common(names, "album") if fallback else None))
    artist = req.artist if req.artist is not None else (
        _common(tracks, "album_artist") or _common(tracks, "artist") or (_common(names, "artist") if fallback else None))
    if req.by == "track":
        title = (req.track or "").strip()
        if not title:
            raise HTTPException(400, "No track title to search for")
        found = await asyncio.to_thread(mbp.releases_with_recording, title, artist)
        return {"album": album, "artist": artist, "track": title, "by": "track", "source": req.source,
                "local_tracks": len(tracks), "candidates": found, "score_first": _score_first()}
    if req.by == "artist":
        if not artist:
            raise HTTPException(400, "No artist to search for -- type one")
        found = await asyncio.to_thread(_artist_releases, artist, tracks)
        return {"album": album, "artist": artist, "by": "artist", "source": req.source, "local_tracks": len(tracks),
                "candidates": found, "score_first": _score_first()}
    pinned = await _pinned(req, tracks) if not req.offset else []
    if req.mbid and req.mbid.strip() and not req.offset:
        first = await _by_mbid(req.mbid, album, len(tracks))
        ids = {c["mb_album_id"] for c in first}
        pinned = first + [c for c in pinned if c["mb_album_id"] not in ids]
    if not album and pinned:
        return {"album": album, "artist": artist, "by": "album", "source": req.source,
                "local_tracks": len(tracks), "candidates": pinned, "score_first": _score_first()}
    if not album:
        raise HTTPException(400, "No album name to search for -- type one, or try " +
                            ("tags" if req.source == "names" else "folder names" if req.source == "tags" else "naming the folder"))
    # 40, not 15: the obvious edition is often below MusicBrainz's top 15, and
    # prefer_close brings it up into the dozen the dialog scores.
    from api.config import _load as load_app_settings
    app = load_app_settings()
    limit = max(5, min(100, req.limit or app.album_search_fetch))
    found = await asyncio.to_thread(mbp.search_releases, album, artist, limit, req.offset)
    page = {"fetch": limit, "offset": req.offset, "more": len(found) >= limit, "score_first": app.album_search_score}
    found = albummatch.prefer_close(found, album, len(tracks))
    if req.offset:                   # Find more: just the next page
        return {"album": album, "artist": artist, "by": "album", "source": req.source,
                "local_tracks": len(tracks), "candidates": found, **page}
    ids = {c["mb_album_id"] for c in pinned}
    found = pinned + [c for c in found if c["mb_album_id"] not in ids]
    return {"album": album, "artist": artist, "by": "album", "source": req.source, "local_tracks": len(tracks),
            "candidates": found, **page}


class AlbumMatch(BaseModel):
    track_ids: list[int]
    mb_album_id: str


def _release(mb_album_id: str) -> dict:
    if not _UUID_RE.match(mb_album_id):
        raise HTTPException(400, "Invalid MusicBrainz album id")
    rel = mbp.get_release(mb_album_id)
    if not rel:
        raise HTTPException(502, "MusicBrainz didn't return that release")
    return rel


@router.post("/album/match")
async def album_match(req: AlbumMatch):
    """Proposed pairing of the selection with one release, with each pair's tag changes."""
    rel = await asyncio.to_thread(_release, req.mb_album_id)
    await asyncio.to_thread(mbp.release_genre, rel)
    with db() as conn:
        tracks = _selection(conn, req.track_ids)
    pairs = albummatch.match(tracks, rel["tracks"])
    items = []
    for t in sorted(tracks, key=lambda t: (albummatch._int(t.get("disc_number")) or 1,
                                           albummatch._int(t.get("track_number")), t["filename"])):
        key, sc = pairs[t["id"]]
        mb = next((r for r in rel["tracks"] if r["key"] == key), None)
        items.append({"id": t["id"], "filename": t["filename"], "title": t.get("title"),
                      "title_similarity": round(albummatch.title_similarity(t, mb), 3) if mb else None,
                      "artist": t.get("artist"), "track_number": t.get("track_number"),
                      "genre": t.get("genre"), "composer": t.get("composer"),
                      "disc_number": t.get("disc_number"), "duration": t.get("duration"),
                      "key": key, "score": sc, "by_id": albummatch.id_match(t, mb) if mb else None,
                      "mb": {f: t.get(f) for f in albummatch.MB_IDS if t.get(f)}})
    by_key = {r["key"]: r for r in rel["tracks"]}
    proposed = {i["id"]: {"title": by_key[i["key"]].get("title"), "artist": by_key[i["key"]].get("artist"),
                          "album": rel.get("album"), "mb_track_id": by_key[i["key"]].get("mb_track_id")}
                for i in items if i["key"] in by_key}
    with db() as conn:
        dups = duplicates.preview(conn, tracks, proposed)
    for i in items:
        if i["id"] in dups:
            i["dup"] = dups[i["id"]]
    used = {i["key"] for i in items if i["key"]}
    release = {k: v for k, v in rel.items() if k not in ("tracks", "tag_list")}
    current = {f: _common(tracks, f) for f in ("album", "album_artist", "year", "genre",
                                               "mb_album_id", "mb_release_group_id", "mb_album_artist_id")}
    return {"release": release, "release_tracks": rel["tracks"], "items": items, "current": current,
            "unmatched": [t["key"] for t in rel["tracks"] if t["key"] not in used]}


@router.post("/album/score")
async def album_score(req: AlbumMatch):
    """One candidate's fit to the selection -- the dialog ranks candidates by this."""
    rel = await asyncio.to_thread(_release, req.mb_album_id)
    with db() as conn:
        tracks = _selection(conn, req.track_ids)
    q = albummatch.quality(tracks, rel["tracks"])
    return {"mb_album_id": req.mb_album_id, **{k: v for k, v in q.items() if k != "pairs"}}


class AlbumApply(BaseModel):
    mb_album_id: str
    pairs: dict[int, str]                    # track id -> release track key
    fields: list[str] = list(albummatch.FIELDS)
    original_year: bool = True
    cover: bool = False
    keep: list[str] = []                     # fields only filled where empty (genre, composer)
    unpaired: list[int] = []                 # tracks on no release track: album-level fields only
    genre: Optional[str] = None              # the genres to write instead of the release's (some left out)


def release_changes(conn, rel: dict, pairs: dict[int, str], unpaired: list[int], fields,
                    original_year: bool = True, keep=(), genre: str | None = None):
    """
    The tag changes a release gives each track, against the tags as staged:
    (rows by id, [(row, {field: value})] for tracks with something to change,
    errors). Also used by workflows (core/workflows.py).
    """
    from api.tags import _rows
    by_key = {t["key"]: t for t in rel["tracks"]}
    errors: list[dict] = []
    targets = {**{tid: by_key.get(key) for tid, key in pairs.items()}, **{tid: None for tid in unpaired}}
    rows = {r["id"]: r for r in _rows(conn, list(targets))}
    entries = staging.load(conn, list(rows))
    todo = []
    for tid, mb in targets.items():
        row = rows.get(tid)
        if not row or (tid in pairs and not mb):
            errors.append({"id": tid, "error": "unknown track or release track"})
            continue
        eff = staging.effective(row, entries.get(tid))
        tags = albummatch.tags_for(rel, mb, original_year)
        if genre is not None:
            tags = {k: v for k, v in tags.items() if k != "genre"} | ({"genre": genre} if genre.strip() else {})
        change = {f: tags[f] for f in fields if f in tags and (eff.get(f) or "") != tags[f]
                  and not (f in keep and (eff.get(f) or "").strip())}
        if change:
            todo.append((row, change))
    return rows, todo, errors


@router.post("/album/apply")
async def album_apply(req: AlbumApply):
    """Stage the chosen pairs' tags and (optionally) cover art as one step."""
    from api.tags import _finish
    rel = await asyncio.to_thread(_release, req.mb_album_id)
    if "genre" in req.fields:
        await asyncio.to_thread(mbp.release_genre, rel)
    fields = [f for f in req.fields if f in albummatch.FIELDS]
    if not fields and not req.cover:
        raise HTTPException(400, "Nothing chosen: pick tags or cover art")
    # Cover art is fetched first (network), then staged with the tags as one step.
    cfg = load_app_settings()
    art: dict[str, tuple[str, bytes]] = {}
    if req.cover:
        try:
            if cfg.cover_target in ("folder", "both"):
                art["folder"] = await asyncio.to_thread(_fetch_caa, req.mb_album_id, _caa_size(cfg.cover_folder_size))
            if cfg.cover_target in ("tracks", "both"):
                art["tracks"] = await asyncio.to_thread(_fetch_caa, req.mb_album_id, _caa_size(cfg.cover_embed_size))
        except Exception as e:  # noqa: BLE001
            art = {}
            cover_error = f"cover art: {e}"
        else:
            cover_error = None
    covered = folders = 0
    with db() as conn:
        rows, todo, errors = release_changes(conn, rel, req.pairs, req.unpaired, fields,
                                             req.original_year, req.keep, req.genre)
        if req.cover and cover_error:
            errors.append({"id": None, "error": cover_error})
        res: dict = {"staged": True}
        step = staging.Step(conn, f"MusicBrainz: {rel['album']} ({len(todo) or len(rows)} tracks)")
        for row, change in todo:
            staging.stage_edit(conn, row, change, step)
        if "folder" in art and rows:
            for d in {r["directory"] for r in rows.values()}:
                try:
                    covers.stage_folder(conn, d, *art["folder"], cfg.cover_folder_size, step)
                    folders += 1
                except Exception as e:  # noqa: BLE001
                    errors.append({"id": None, "error": f"folder cover: {e}"})
        if "tracks" in art:
            for row in rows.values():
                try:
                    covers.stage_track(conn, row, *art["tracks"], cfg.cover_embed_size, step)
                    covered += 1
                except Exception as e:  # noqa: BLE001 -- report per file
                    errors.append({"id": row["id"], "error": f"cover: {e}"})
        if todo or covered or folders:
            res = _finish(conn, step, list({*(r["id"] for r, _ in todo), *(rows if covered or folders else [])}))
    return {**res, "changed": len(todo), "covers": covered, "folder_covers": folders,
            "errors": errors + res.get("errors", [])}


# ─── CD rips: disc IDs, adding a release, what the rip recorded ──────────────

def _disc_key(r) -> tuple[str, str, str]:
    """One disc: folder, album, disc number (no number = disc 1)."""
    return (r["directory"], r["album"] or "", (str(r["disc_number"] or "1").split("/")[0] or "1"))


def _discs(conn, ids: list[int]) -> dict[tuple, list[dict]]:
    """The selected tracks by disc, with whether the selection holds the whole disc."""
    from api.tags import _rows
    groups: dict[tuple, list[dict]] = {}
    for r in _rows(conn, ids):
        groups.setdefault(_disc_key(r), []).append(dict(r))
    return groups


def _whole(conn, key: tuple, got: list[dict]) -> bool:
    rows = conn.execute("SELECT album, disc_number, directory FROM tracks WHERE directory = ?", (key[0],)).fetchall()
    return sum(1 for r in rows if _disc_key(r) == key) == len(got)


class TrackIds(BaseModel):
    track_ids: list[int]


VERIFY_MAX = 15     # MusicBrainz allows ~1 request/s; a request must finish inside the proxy's 30 s


@router.post("/disc-ids")
async def fill_disc_ids(req: TrackIds):
    """
    Work out each selected disc's MusicBrainz disc ID and TOC from its tracks'
    exact lengths (core/discid.py) and stage them, for rips made before the
    ripper tagged them. Discs that already have one are left alone. The first
    few are checked against MusicBrainz.
    """
    from api.tags import _finish
    from core.discid import from_lengths
    from core.tagger import DISC_FIELDS, read_disc_tags
    if not req.track_ids:
        raise HTTPException(400, "No track IDs provided")
    with db() as conn:
        groups = _discs(conn, req.track_ids)
        results, todo = [], []
        for key, g in groups.items():
            name = key[1] or key[0].rsplit("/", 1)[-1]
            if len(groups) > 1 and any(k[:2] == key[:2] and k != key for k in groups):
                name += f" (disc {key[2]})"
            if all(r.get("mb_disc_id") for r in g):
                results.append({"album": name, "status": "has one", "disc_id": g[0]["mb_disc_id"]})
                continue
            if not _whole(conn, key, g):
                results.append({"album": name, "status": "skipped", "why": "select the whole disc"})
                continue
            got = from_lengths(g)
            if isinstance(got, str):
                results.append({"album": name, "status": "skipped", "why": got})
                continue
            res = {"album": name, "status": "staged", "disc_id": got[0], "toc": got[1],
                   "mb_album_id": _common(g, "mb_album_id")}
            results.append(res)
            todo.append((res, g))
    for res, _ in todo[:VERIFY_MAX]:
        rels = await asyncio.to_thread(mbp.releases_by_discid, res["disc_id"])
        res["on_musicbrainz"] = [c["mb_album_id"] for c in rels]
        res["matches_album"] = bool(res["mb_album_id"]) and res["mb_album_id"] in res["on_musicbrainz"]
    if not todo:
        return {"results": results, "staged": False}
    with db() as conn:
        n = sum(len(g) for _, g in todo)
        step = staging.Step(conn, f"Disc IDs from track lengths for {len(todo)} disc{'s' if len(todo) != 1 else ''}")
        for res, g in todo:
            for t in g:
                cur = read_disc_tags(t["path"])     # what the file holds: Review's "old", undo's target
                conn.execute(f"UPDATE tracks SET {', '.join(f'{f} = ?' for f in DISC_FIELDS)} WHERE id = ?",
                             [*(cur[f] for f in DISC_FIELDS), t["id"]])
                row = conn.execute("SELECT * FROM tracks WHERE id = ?", (t["id"],)).fetchone()
                staging.stage(conn, row, {"mb_disc_id": res["disc_id"], "cd_toc": res["toc"]}, step=step)
        out = _finish(conn, step, [t["id"] for _, g in todo for t in g])
    return {"results": results, "tracks": n, **out}


ARTIST_LOOKUPS = 20     # ~1 s each at MusicBrainz's rate: stay inside the proxy's 30 s (when mb-seed looks them up itself)


def _credit(prefix: str, names: str | None, ids: dict[str, str]) -> list[tuple[str, str]]:
    """
    artist_credit fields for a "; "-joined artist value ("A", "A & B", "A, B & C"),
    with each artist's MBID when known, so the release editor has it linked.
    """
    from core.multivalue import split_values
    parts = split_values(names or "") if names else []
    out = []
    for i, p in enumerate(parts):
        out.append((f"{prefix}artist_credit.names.{i}.name", p))
        out.append((f"{prefix}artist_credit.names.{i}.artist.name", p))
        if ids.get(p):
            out.append((f"{prefix}artist_credit.names.{i}.mbid", ids[p]))
        if i < len(parts) - 1:
            out.append((f"{prefix}artist_credit.names.{i}.join_phrase", " & " if i == len(parts) - 2 else ", "))
    return out


class Seed(BaseModel):
    track_ids: list[int]
    redirect_uri: Optional[str] = None
    # What the browser already looked up, one /mb-artist at a time: name -> {status, mbid}.
    # Given, mb-seed makes no MusicBrainz calls, so it can't outlast the proxy's 30 s.
    artists: Optional[dict[str, dict]] = None


class ArtistName(BaseModel):
    name: str


@router.post("/mb-seed")
def mb_seed(req: Seed):
    """
    The fields that open MusicBrainz's Add release page filled in from one
    album (https://musicbrainz.org/doc/Development/Release_Editor_Seeding):
    the browser POSTs them to /release/add, the user reviews and submits.
    Seeding has no disc ID field: it's attached once the release exists
    (disc-info's attach_url; the app offers it when MusicBrainz sends you back).
    """
    with db() as conn:
        groups = _discs(conn, req.track_ids)
    albums = {k[:2] for k in groups}
    if len(albums) != 1:
        raise HTTPException(400, "Select one album")
    tracks = [t for g in groups.values() for t in g]
    album = _common(tracks, "album") or next(iter(albums))[0].rsplit("/", 1)[-1]
    album_artist = _common(tracks, "album_artist") or _common(tracks, "artist")
    artists = _artist_ids(tracks, album_artist, req.artists)
    f: list[tuple[str, str]] = [("name", album), ("status", "official")]
    f += _credit("", album_artist, artists["ids"])
    year = (_common(tracks, "year") or "")[:4]
    if year.isdigit():
        f.append(("events.0.date.year", year))
    barcode = _common(tracks, "barcode")
    if barcode:
        f.append(("barcode", barcode))
    for m, key in enumerate(sorted(groups, key=lambda k: int(k[2]) if k[2].isdigit() else 0)):
        g = sorted(groups[key], key=lambda t: int(str(t["track_number"] or 0).split("/")[0] or 0)
                   if str(t["track_number"] or "0").split("/")[0].isdigit() else 0)
        p = f"mediums.{m}."
        f.append((p + "format", "CD"))       # mediums are numbered by their index: no position field
        for i, t in enumerate(g):
            tp = f"{p}track.{i}."
            f.append((tp + "name", t["title"] or t["filename"].rsplit(".", 1)[0]))
            f.append((tp + "number", str(t["track_number"] or i + 1).split("/")[0]))
            if t.get("duration"):
                f.append((tp + "length", str(round(t["duration"] * 1000))))
            if t.get("artist") and t["artist"] != album_artist:
                f += _credit(tp, t["artist"], artists["ids"])
            if t.get("mb_track_id"):
                f.append((tp + "recording", t["mb_track_id"]))
    f.append(("edit_note", "Added with tggr from a CD rip (FLAC): titles and order from the tags, lengths from the files."))
    if req.redirect_uri:
        f.append(("redirect_uri", req.redirect_uri))
    return {"action": "https://musicbrainz.org/release/add", "album": album, "fields": f,
            "artists": {k: v for k, v in artists.items() if k != "ids"}}


def _artist_names(tracks: list[dict], album_artist: str | None) -> tuple[dict[str, str], list[str]]:
    """Every artist the release credits, and the MBIDs the tags already give (a lone artist's mb_artist_id / mb_album_artist_id)."""
    from core.multivalue import split_values
    ids: dict[str, str] = {}
    names: list[str] = []
    for a, mbid in [(album_artist, _common(tracks, "mb_album_artist_id")),
                    *((t.get("artist"), t.get("mb_artist_id")) for t in tracks)]:
        parts = split_values(a or "") if a else []
        if len(parts) == 1 and mbid and _UUID_RE.match(mbid):
            ids.setdefault(parts[0], mbid)
        names += [p for p in parts if p not in names]
    return ids, names


def _artist_ids(tracks: list[dict], album_artist: str | None, found: dict[str, dict] | None = None) -> dict:
    """
    An MBID for each artist the release credits, so the release editor arrives
    with them linked: from the tags when the files were matched before, else
    MusicBrainz's one artist with exactly that name. Several with that name, or
    none: left for you. `found` is what the browser looked up already (no calls
    here then); without it the first ARTIST_LOOKUPS are looked up here.
    """
    ids, names = _artist_names(tracks, album_artist)
    out = {"ids": ids, "linked": len([n for n in names if n in ids]), "ambiguous": [], "unknown": [], "unchecked": []}
    todo = [n for n in names if n not in ids]
    if found is not None:
        for n in todo:
            r = found.get(n)
            if not r:
                out["unchecked"].append(n)
            elif r.get("mbid") and _UUID_RE.match(str(r["mbid"])):
                ids[n] = r["mbid"]
                out["linked"] += 1
            else:
                out["ambiguous" if r.get("status") == "ambiguous" else "unknown"].append(n)
        return out
    for n in todo[:ARTIST_LOOKUPS]:
        status, mbid = mbp.find_artist(n)
        if mbid:
            ids[n] = mbid
            out["linked"] += 1
        else:
            out[status].append(n)
    out["unchecked"] = todo[ARTIST_LOOKUPS:]
    return out


@router.post("/mb-seed/artists")
def mb_seed_artists(req: TrackIds):
    """The artists Add to MusicBrainz still has to look up (not linked by the tags): fast, no MusicBrainz calls."""
    with db() as conn:
        groups = _discs(conn, req.track_ids)
    tracks = [t for g in groups.values() for t in g]
    album_artist = _common(tracks, "album_artist") or _common(tracks, "artist")
    ids, names = _artist_names(tracks, album_artist)
    return {"lookup": [n for n in names if n not in ids], "linked": len([n for n in names if n in ids])}


@router.post("/mb-artist")
def mb_artist(req: ArtistName):
    """One artist name -> MusicBrainz's one artist with exactly that name, if there is one."""
    status, mbid = mbp.find_artist(req.name)
    return {"status": status, "mbid": mbid}


@router.post("/disc-info")
def disc_info(req: TrackIds):
    """What a rip recorded about its disc(s), with MusicBrainz links that use it."""
    import urllib.parse
    with db() as conn:
        groups = _discs(conn, req.track_ids)
    tracks = [t for g in groups.values() for t in g]
    mb_album_id = _common(tracks, "mb_album_id")
    discs = []
    for key, g in sorted(groups.items(), key=lambda kv: kv[0]):
        disc_id, toc = _common(g, "mb_disc_id"), _common(g, "cd_toc")
        attach = None
        if disc_id and toc:
            attach = "https://musicbrainz.org/cdtoc/attach?" + urllib.parse.urlencode(
                {"id": disc_id, "tracks": len(toc.split()) - 3, "toc": toc})
        discs.append({"disc": key[2], "disc_id": disc_id, "toc": toc, "attach_url": attach})
    ordered = sorted(tracks, key=lambda t: (_disc_key(t)[2].zfill(3), str(t["track_number"] or "").split("/")[0].zfill(3)))
    isrcs = [t.get("isrc") or "" for t in ordered]
    isrc_url = None
    if mb_album_id and any(isrcs):
        q = {"mbid": mb_album_id, **{f"isrc{i + 1}": v for i, v in enumerate(isrcs) if v}}
        isrc_url = "https://magicisrc.kepstin.ca/?" + urllib.parse.urlencode(q)
    trouble = [{"title": t["title"] or t["filename"], "quality": t["rip_quality"]} for t in ordered
               if t.get("rip_quality") not in (None, "", "clean")]
    matches = sorted({t["rip_match"] for t in tracks if t.get("rip_match")})
    return {"discs": discs, "barcode": _common(tracks, "barcode"), "isrcs": sum(1 for v in isrcs if v),
            "isrc_url": isrc_url, "rip_match": matches, "trouble": trouble,
            "ripped": any(t.get("rip_quality") for t in tracks), "mb_album_id": mb_album_id}
