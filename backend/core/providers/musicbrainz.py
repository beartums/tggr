from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

import musicbrainzngs

from core.multivalue import join_values
from core.providers.base import MetadataProvider, TrackMetadata

from core.providers import mbpacer

musicbrainzngs.set_useragent("tggr", "0.3.0", "https://github.com/beartums/tggr")
# MusicBrainz asks for at most one request per second: mbpacer keeps to it,
# backing off on 503s, for every request tggr makes.
mbpacer.install()

_MB_INCLUDES = ["artists", "releases", "release-groups"]
# MusicBrainz takes release-groups on a recording lookup (each release's type,
# used to pick the album over singles); musicbrainzngs refused it client-side,
# so every recording lookup failed and Auto-fix got only title/artist/id.
if "release-groups" not in musicbrainzngs.musicbrainz.VALID_INCLUDES["recording"]:
    musicbrainzngs.musicbrainz.VALID_INCLUDES["recording"].append("release-groups")


def _with_retry(fn, *args, **kwargs):
    """Call a musicbrainzngs function. Retrying is mbpacer's (spaced, backing off), not here."""
    return fn(*args, **kwargs)


def _norm_title(s: str | None) -> str:
    return " ".join("".join(c if c.isalnum() else " " for c in (s or "").lower()).split())


def pick_release(releases: list[dict], prefer_album: str | None = None, prefer_id: str | None = None) -> dict:
    """
    The release a recording's tags should come from: the one the file is
    already tagged with (prefer_id), else the one titled like the file's album
    tag, else an official album over compilations, singles and bootlegs,
    earliest first. MusicBrainz lists them in no useful order.
    """
    if prefer_id:
        same = next((r for r in releases if r.get("id") == prefer_id), None)
        if same:
            return same
    want = _norm_title(prefer_album)

    def rank(rel: dict) -> tuple:
        rg = rel.get("release-group") or {}
        secondary = set(rg.get("secondary-type-list") or [])
        return (_norm_title(rel.get("title")) != want if want else True,
                rg.get("primary-type", rg.get("type")) != "Album",
                "Compilation" in secondary or rg.get("type") == "Compilation",
                rel.get("status", "Official") != "Official",
                rel.get("date") or "9999")
    return min(releases, key=rank) if releases else {}


def recording_to_metadata(rec: dict, *, source: str, score: float, prefer_album: str | None = None,
                          prefer_release: str | None = None) -> TrackMetadata:
    """Convert a MusicBrainz recording dict into a normalised TrackMetadata."""
    release = pick_release(rec.get("release-list") or [], prefer_album, prefer_release)
    credit = (rec.get("artist-credit") or [{}])[0]
    artist_info = credit.get("artist", {}) if isinstance(credit, dict) else {}
    release_credits = release.get("artist-credit") or []
    release_credit = release_credits[0] if release_credits else {}
    album_artist_info = release_credit.get("artist", {}) if isinstance(release_credit, dict) else {}
    medium = (release.get("medium-list") or [{}])[0]
    track = (medium.get("track-list") or [{}])[0]
    track_number = track.get("number") or str(track.get("position", "")) or None
    disc_number = str(medium.get("position", "")) if medium.get("position") else None
    return TrackMetadata(
        title=rec.get("title"),
        artist=artist_info.get("name"),
        album=release.get("title"),
        album_artist=album_artist_info.get("name") or artist_info.get("name"),
        year=(release.get("date") or "")[:4] or None,
        track_number=track_number,
        disc_number=disc_number,
        mb_track_id=rec.get("id"),
        mb_artist_id=artist_info.get("id"),
        mb_album_id=release.get("id"),
        mb_album_artist_id=album_artist_info.get("id"),
        source=source,
        score=score,
        raw=rec,
    )


class MusicBrainzProvider(MetadataProvider):
    name = "musicbrainz"

    async def search(
        self,
        *,
        title: str | None = None,
        artist: str | None = None,
        album: str | None = None,
        track_number: str | None = None,
        duration: float | None = None,
    ) -> list[TrackMetadata]:
        return await asyncio.to_thread(
            self._search_sync, title=title, artist=artist, album=album, duration=duration
        )

    def _search_sync(
        self,
        title: str | None,
        artist: str | None,
        album: str | None,
        duration: float | None = None,
    ) -> list[TrackMetadata]:
        params: dict = {
            "recording": title or "",
            "artist": artist or "",
            "release": album or "",
            "limit": 10,
        }
        if duration:
            tol = 5000  # ±5 seconds in milliseconds
            dur_ms = int(duration * 1000)
            params["dur"] = f"[{dur_ms - tol} TO {dur_ms + tol}]"
        try:
            resp = _with_retry(musicbrainzngs.search_recordings, **params)
        except Exception:
            return []
        return [
            recording_to_metadata(
                rec,
                source="musicbrainz",
                score=int(rec.get("ext:score", 0)) / 100.0,
                prefer_album=album,
            )
            for rec in resp.get("recording-list", [])
        ]

    async def lookup_by_id(self, recording_id: str, prefer_release: str | None = None,
                           prefer_album: str | None = None) -> TrackMetadata | None:
        return await asyncio.to_thread(self._lookup_sync, recording_id, prefer_release, prefer_album)

    def _lookup_sync(self, recording_id: str, prefer_release: str | None = None,
                     prefer_album: str | None = None) -> TrackMetadata | None:
        try:
            resp = _with_retry(musicbrainzngs.get_recording_by_id, recording_id, includes=_MB_INCLUDES)
        except Exception:
            return None
        rec = resp.get("recording") or {}
        if not rec.get("id"):
            return None
        return recording_to_metadata(rec, source="musicbrainz", score=1.0,
                                     prefer_album=prefer_album, prefer_release=prefer_release)

    async def list_releases(self, recording_id: str) -> list[dict]:
        return await asyncio.to_thread(self._releases_sync, recording_id)

    def _releases_sync(self, recording_id: str) -> list[dict]:
        """Return the distinct releases (editions) a recording appears on."""
        try:
            resp = _with_retry(
                musicbrainzngs.get_recording_by_id,
                recording_id, includes=["releases", "media", "release-groups"],
            )
        except Exception:
            return []
        out = []
        for rel in resp.get("recording", {}).get("release-list", []):
            medium = (rel.get("medium-list") or [{}])[0]
            out.append({
                "mb_album_id": rel.get("id"),
                "album": rel.get("title"),
                "year": (rel.get("date") or "")[:4] or None,
                "country": rel.get("country"),
                "format": medium.get("format"),
                "track_count": medium.get("track-count"),
            })
        return out


# ── Releases (album-level matching, core/albummatch.py) ───────────────────────

_RELEASE_CACHE: dict[str, tuple[float, dict]] = {}
_RELEASE_TTL = 900.0


def _candidate(rel: dict, score: float | None = None) -> dict:
    media = rel.get("medium-list") or []
    return {
        "mb_album_id": rel.get("id"),
        "album": rel.get("title"),
        "artist": rel.get("artist-credit-phrase"),
        "date": rel.get("date"),
        "country": rel.get("country"),
        "formats": sorted({m.get("format") for m in media if m.get("format")}),
        "discs": len(media) or None,
        "tracks": int(rel["medium-track-count"]) if rel.get("medium-track-count") else
                  sum(int(m.get("track-count") or 0) for m in media) or None,
        "type": (rel.get("release-group") or {}).get("primary-type") or (rel.get("release-group") or {}).get("type"),
        "rg_id": (rel.get("release-group") or {}).get("id"),
        "score": score if score is not None else int(rel.get("ext:score", 0)) / 100.0,
    }


def search_releases(album: str | None, artist: str | None, limit: int = 15, offset: int = 0) -> list[dict]:
    """Release candidates for an album title and/or artist, best first; `offset`
    pages on (Match album's Find more)."""
    params: dict = {"limit": limit}
    if offset:
        params["offset"] = offset
    if album:
        params["release"] = album
    if artist:
        params["artist"] = artist
    if not album and not artist:
        return []
    try:
        resp = _with_retry(musicbrainzngs.search_releases, **params)
    except Exception:
        return []
    return [_candidate(rel) for rel in resp.get("release-list", [])]


def find_artist(name: str) -> tuple[str, str | None]:
    """
    ("linked", mbid) when exactly one MusicBrainz artist has this exact name
    (ignoring case); ("ambiguous", None) when several do; ("unknown", None)
    when none does (or the search failed).
    """
    # The quoted phrase: unquoted, the words are searched apart and a common
    # name ("John Smith") comes back as popular Johns instead of its 22 namesakes.
    phrase = name.replace("\\", "\\\\").replace('"', '\\"')
    try:
        resp = _with_retry(musicbrainzngs.search_artists, query=f'artist:"{phrase}"', limit=25)
    except Exception:
        return "unknown", None
    want = name.casefold().strip()
    same = [a for a in resp.get("artist-list", []) if (a.get("name") or "").casefold().strip() == want]
    if len(same) == 1:
        return "linked", same[0]["id"]
    return ("ambiguous" if same else "unknown"), None


def releases_in_group(rg_id: str, limit: int = 50) -> list[dict]:
    """Every release (edition) in a release group: the albums tracks tagged with
    that group can be, before any search."""
    try:
        resp = _with_retry(musicbrainzngs.browse_releases, release_group=rg_id, limit=limit,
                           includes=["artist-credits", "media", "release-groups"])
    except Exception:
        return []
    return [_candidate(rel, 1.0) for rel in resp.get("release-list") or []]


def releases_by_discid(discid: str) -> list[dict]:
    """The releases MusicBrainz has this disc ID on (exact; no TOC fuzzing)."""
    try:
        resp = _with_retry(musicbrainzngs.get_releases_by_discid, discid, includes=["artists"], cdstubs=False)
    except Exception:
        return []
    return [_candidate(rel, 1.0) for rel in (resp.get("disc") or {}).get("release-list") or []]


def releases_with_recording(title: str, artist: str | None, limit: int = 25) -> list[dict]:
    """Releases containing a recording with this title (+ artist): 'which album is this track on?'"""
    params = {"recording": title, "limit": limit}
    if artist:
        params["artist"] = artist
    try:
        resp = _with_retry(musicbrainzngs.search_recordings, **params)
    except Exception:
        return []
    out, seen = [], set()
    for rec in resp.get("recording-list", []):
        score = int(rec.get("ext:score", 0)) / 100.0
        for rel in rec.get("release-list", []):
            if rel.get("id") in seen:
                continue
            seen.add(rel.get("id"))
            c = _candidate(rel, score)
            c["artist"] = c["artist"] or rec.get("artist-credit-phrase")
            out.append(c)
    return out[:40]


def _credit_name(name: str | None) -> str | None:
    """MusicBrainz's special artists: "[traditional]" -> "Traditional"; "[unknown]" and the like -> None."""
    if name and name.startswith("[") and name.endswith("]"):
        inner = name[1:-1].strip()
        return inner.capitalize() if inner.lower() in ("traditional", "anonymous") else None
    return name


def _composers(rec: dict) -> str | None:
    """The recording's song credits: its composers, else its writers ("A; B")."""
    found: dict[str, list[str]] = {"composer": [], "writer": []}
    for wr in rec.get("work-relation-list") or []:
        if wr.get("type") != "performance":
            continue
        for ar in (wr.get("work") or {}).get("artist-relation-list") or []:
            name = _credit_name((ar.get("artist") or {}).get("name"))
            if ar.get("type") in found and name and name not in found[ar["type"]]:
                found[ar["type"]].append(name)
    names = found["composer"] or found["writer"]
    return join_values(names) if names else None


_GENRES: set[str] | None = None
_SMALL = {"and", "of", "n", "the", "a", "in", "for", "to"}


def _genre_names(tag_list: list[dict], most: int = 3) -> list[str]:
    """
    MusicBrainz tags that are on its genre list (not "seen live" or moods),
    the most voted first: those with at least half the top count, up to `most`.
    """
    global _GENRES
    if _GENRES is None:
        p = Path(__file__).with_name("mb_genres.txt")
        _GENRES = {g.strip().lower() for g in p.read_text().splitlines() if g.strip()}
    tags = sorted(((int(t.get("count") or 0), t.get("name", "").lower()) for t in tag_list
                   if t.get("name", "").lower() in _GENRES), reverse=True)
    if not tags or tags[0][0] < 1:
        return []
    keep = [n for c, n in tags if c >= max(1, tags[0][0] / 2)][:most]
    title = lambda n: " ".join(w if i and w in _SMALL else w[:1].upper() + w[1:] for i, w in enumerate(n.split(" ")))
    return [title(n) for n in keep]


def release_genre(rel: dict) -> str | None:
    """The release's genres ("Folk; Celtic"): its tags, else the album artist's. Kept on the (cached) release."""
    if "genre" not in rel:
        names = _genre_names(rel.get("tag_list") or [])
        if not names and rel.get("mb_album_artist_id"):
            try:
                art = _with_retry(musicbrainzngs.get_artist_by_id, rel["mb_album_artist_id"], includes=["tags"])
                names = _genre_names((art.get("artist") or {}).get("tag-list") or [])
            except Exception:
                names = []
        rel["genre"] = join_values(names) or None
        if rel.get("mb_album_id"):
            _keep(rel["mb_album_id"], rel)       # the artist's genres too: not asked again
    return rel["genre"]


def get_release(mb_album_id: str, strict: bool = False, fresh: bool = False) -> dict | None:
    """
    One release with every track (cached: the match and the apply both need
    it), kept in core/mbreleases.py for missing tracks -- and read back from
    there for REFRESH_DAYS, so ranking a search's candidates asks MusicBrainz
    only for releases tggr hasn't seen. None when MusicBrainz has no such
    release, or (unless `strict`, which raises) can't be reached. `strict`
    is the refresh job: it always asks MusicBrainz, as does `fresh` (a release
    just added or edited there).
    """
    hit = _RELEASE_CACHE.get(mb_album_id)
    if hit and time.time() - hit[0] < _RELEASE_TTL and not fresh:
        return hit[1]
    if not (strict or fresh):
        try:
            from core import mbreleases
            got = mbreleases.kept(mb_album_id)
        except Exception:
            logging.getLogger("tggr.musicbrainz").exception("reading kept release %s", mb_album_id)
            got = None
        if got:
            _RELEASE_CACHE[mb_album_id] = (time.time(), got)
            return got
    try:
        resp = _with_retry(musicbrainzngs.get_release_by_id, mb_album_id,
                           includes=["recordings", "artist-credits", "release-groups", "media", "tags",
                                     "recording-level-rels", "work-rels", "work-level-rels", "artist-rels"])
    except musicbrainzngs.ResponseError:
        _keep(mb_album_id, None)
        return None
    except Exception:
        if strict:
            raise
        return None
    rel = resp.get("release") or {}
    credits = [c for c in rel.get("artist-credit") or [] if isinstance(c, dict)]
    aa_id = credits[0]["artist"]["id"] if credits and credits[0].get("artist") else None
    rg = rel.get("release-group") or {}
    out = {
        "mb_album_id": rel.get("id"),
        "album": rel.get("title"),
        "album_artist": rel.get("artist-credit-phrase"),
        "mb_album_artist_id": aa_id,
        "date": rel.get("date"),
        "barcode": rel.get("barcode") or None,
        "original_year": (rg.get("first-release-date") or "")[:4] or None,
        "year": (rel.get("date") or "")[:4] or None,
        "country": rel.get("country"),
        "rg_id": rg.get("id"),
        # Voted tags: the release's own, else its release group's (where most votes are).
        "tag_list": rel.get("tag-list") or rg.get("tag-list") or [],
        "tracks": [],
        "media": [],
    }
    for medium in rel.get("medium-list") or []:
        disc = int(medium.get("position") or 1)
        out["media"].append({"disc": disc, "format": medium.get("format"),
                             "tracks": len(medium.get("track-list") or [])})
        for t in medium.get("track-list") or []:
            rec = t.get("recording") or {}
            rcred = [c for c in rec.get("artist-credit") or [] if isinstance(c, dict)]
            length = t.get("length") or rec.get("length")
            out["tracks"].append({
                "key": f"{disc}-{t.get('position')}",
                "disc": disc,
                "position": int(t.get("position") or 0),
                "number": t.get("number"),
                "title": t.get("title") or rec.get("title"),
                "artist": t.get("artist-credit-phrase") or rec.get("artist-credit-phrase") or out["album_artist"],
                "mb_artist_id": rcred[0]["artist"]["id"] if rcred and rcred[0].get("artist") else aa_id,
                "mb_track_id": rec.get("id"),
                "mb_release_track_id": t.get("id"),
                "duration": int(length) / 1000 if length else None,
                "composer": _composers(rec),
            })
    out["discs"] = len({t["disc"] for t in out["tracks"]})
    _RELEASE_CACHE[mb_album_id] = (time.time(), out)
    _keep(mb_album_id, out)
    return out


def _keep(mb_album_id: str, rel: dict | None) -> None:
    """Every release fetched is kept for missing tracks; never fails the lookup."""
    try:
        from core import mbreleases
        mbreleases.store(mb_album_id, rel)
    except Exception:
        logging.getLogger("tggr.musicbrainz").exception("keeping release %s", mb_album_id)
