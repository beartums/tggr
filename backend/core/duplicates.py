"""
Duplicate tracks and albums.

Tracks are duplicates when they are likely the same recording more than once.
Each pair gets a likelihood (%) from its evidence:
- tags: the same cleaned-up title and first artist ("The", "feat. X",
  "(Remastered)" and the like ignored) AND lengths within TOLERANCE seconds,
  so a live take or a remix of the same song isn't one; more for the same
  album, much less when their MusicBrainz recording ids differ;
- musicbrainz: the same recording id;
- sound: chromaprint fingerprints (fpcalc, stored by the fingerprint job)
  that match, which catches copies whose tags disagree.
Pairs at or above the threshold setting merge into groups, each ranked
keeper-first: a library earlier in the keep order (duplicate_keep_libraries)
first, then the copy in the fuller album (so cleaning up doesn't leave gaps),
then lossless, bitrate, sample rate, size.

Albums are duplicates when the same cleaned-up album + album artist sits in
more than one folder.

refresh(conn) recomputes the groups; the dup_rank(id) / dup_album(directory)
SQL functions read the last result, so the Quality views and their counts
call refresh first.
"""
from __future__ import annotations

import json
import os
import re

from core.lyricsgroups import _base
from core.multivalue import split_values

TOLERANCE = 2.0          # seconds two copies' lengths may differ
LOSSLESS = {"flac", "alac", "wav", "aiff", "aif", "ape", "wv"}

# Fingerprints: compare this many values (~0.12 s each) at offsets up to
# SHIFT, and call it the same recording when SIMILAR of the bits agree.
COMPARE, SHIFT, SIMILAR = 120, 3, 0.85

_FEAT = re.compile(r"\s*[(\[]?\b(feat\.?|ft\.?|featuring)\s.*$", re.IGNORECASE)
_EDITION = re.compile(r"\s+-\s+[^-]*\b(remaster(ed)?|version|edit|mono|stereo|mix)\b.*$", re.IGNORECASE)
_PUNCT = re.compile(r"[^\w]+")


def norm_title(s: str | None) -> str:
    s = _EDITION.sub("", _FEAT.sub("", s or ""))
    return _PUNCT.sub(" ", _base(s).casefold()).strip()


def norm_artist(s: str | None) -> str:
    first = _FEAT.sub("", (split_values(s or "") or [""])[0]).casefold()
    first = re.sub(r"^the\s+", "", first.strip())
    return _PUNCT.sub(" ", first).strip()


def rank_key(r) -> tuple:
    """Bigger is better: lossless, then bitrate, sample rate, size."""
    return ((r["format"] or "").lower() in LOSSLESS, r["bitrate"] or 0, r["sample_rate"] or 0, r["size"] or 0)


# How likely two tracks are the same recording, from each kind of evidence (%).
# Independent kinds combine (1 - the product of the misses); the threshold
# (Settings: duplicate_min_likelihood, the Duplicate tracks view's ⚙) decides
# which pairs count.
TAGS_EXACT, TAGS_AT_TOLERANCE = 80.0, 70.0   # same title + artist, lengths 0 s / TOLERANCE apart
TAGS_NO_LENGTH = 50.0                        # same title + artist, a length unknown
SAME_ALBUM = 10.0                            # ... and the same cleaned-up album
OTHER_RECORDING = 25.0                       # ... but MusicBrainz says different recordings
SAME_RECORDING = 97.0                        # the same MusicBrainz recording id
SOUND_AT_SIMILAR, SOUND_IDENTICAL = 70.0, 99.0
DEFAULT_MIN = 60

Evidence = dict[tuple[int, int], dict[str, float]]   # (a, b), a < b -> {kind: %}


def _add(ev: Evidence, a: int, b: int, kind: str, pct: float) -> None:
    k = (a, b) if a < b else (b, a)
    ev.setdefault(k, {})
    ev[k][kind] = max(ev[k].get(kind, 0.0), pct)


def _by_tags(rows, ev: Evidence) -> None:
    buckets: dict[tuple, list] = {}
    for r in rows:
        k = (norm_title(r["title"]), norm_artist(r["artist"]))
        if all(k):
            buckets.setdefault(k, []).append(r)
    for members in buckets.values():
        if len(members) < 2 or len(members) > 200:
            continue
        for i, a in enumerate(members):
            for b in members[i + 1:]:
                da, db_ = a["duration"], b["duration"]
                if da is None or db_ is None:
                    pct = TAGS_NO_LENGTH
                else:
                    gap = abs(da - db_)
                    if gap > TOLERANCE:
                        continue
                    pct = TAGS_EXACT - (TAGS_EXACT - TAGS_AT_TOLERANCE) * gap / TOLERANCE
                if a["album"] and norm_title(a["album"]) == norm_title(b["album"]):
                    pct += SAME_ALBUM
                ma, mb = a["mb_track_id"], b["mb_track_id"]
                if ma and mb and ma != mb:
                    pct = min(pct, OTHER_RECORDING)
                _add(ev, a["id"], b["id"], "tags", pct)


def _by_recording(rows, ev: Evidence) -> None:
    buckets: dict[str, list] = {}
    for r in rows:
        if r["mb_track_id"]:
            buckets.setdefault(r["mb_track_id"].strip().lower(), []).append(r)
    for members in buckets.values():
        if len(members) < 2 or len(members) > 50:     # one id on many files: mis-tagged
            continue
        for i, a in enumerate(members):
            for b in members[i + 1:]:
                _add(ev, a["id"], b["id"], "musicbrainz", SAME_RECORDING)


def _similar(a: list[int], b: list[int]) -> float:
    best = 0.0
    for off in range(-SHIFT, SHIFT + 1):
        x, y = (a[off:], b) if off >= 0 else (a, b[-off:])
        n = min(len(x), len(y), COMPARE)
        if n < 30:
            continue
        diff = sum(((x[i] ^ y[i]) & 0xFFFFFFFF).bit_count() for i in range(n))
        best = max(best, 1 - diff / (32 * n))
    return best


def _by_sound(conn, ev: Evidence) -> None:
    rows = conn.execute(
        "SELECT f.track_id, f.fp, t.duration FROM fingerprints f JOIN tracks t ON t.id = f.track_id "
        "WHERE f.fp != '' AND f.mtime = t.mtime").fetchall()
    fps = {r["track_id"]: (json.loads(r["fp"]), r["duration"] or 0) for r in rows}
    # Candidates share several exact values (their top 20 bits) early on.
    index: dict[int, list[int]] = {}
    for tid, (fp, _) in fps.items():
        for v in set(x >> 12 for x in fp[8:72]):
            index.setdefault(v, []).append(tid)
    shared: dict[tuple[int, int], int] = {}
    for ids in index.values():
        if len(ids) > 200:          # silence and the like: matches everything
            continue
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                k = (a, b) if a < b else (b, a)
                shared[k] = shared.get(k, 0) + 1
    for (a, b), n in shared.items():
        if n < 4 or abs(fps[a][1] - fps[b][1]) > TOLERANCE + 1:
            continue
        s = _similar(fps[a][0], fps[b][0])
        if s >= SIMILAR:
            _add(ev, a, b, "sound", SOUND_AT_SIMILAR + (SOUND_IDENTICAL - SOUND_AT_SIMILAR) * (s - SIMILAR) / (1 - SIMILAR))


def likelihood(kinds: dict[str, float]) -> int:
    miss = 1.0
    for pct in kinds.values():
        miss *= 1 - min(pct, 99.0) / 100
    return round(100 * (1 - miss))


def keep_order() -> list[str]:
    """Libraries whose copies are kept first (Duplicate tracks ⚙), then the rest."""
    try:
        from api.config import _load
        return [os.path.normpath(p) for p in _load().duplicate_keep_libraries]
    except Exception:
        return []


def keep_both() -> list[list[str]]:
    """Album folders kept as both (Compare albums): not duplicates of each other."""
    try:
        from api.config import _load
        return [[os.path.normpath(d) for d in ds] for ds in _load().duplicate_keep_both]
    except Exception:
        return []


def _both_index(sets: list[list[str]]) -> dict[str, set[int]]:
    idx: dict[str, set[int]] = {}
    for i, ds in enumerate(sets):
        for d in ds:
            idx.setdefault(d, set()).add(i)
    return idx


def library_of(directory: str, roots: list[str]) -> str | None:
    """The library root holding this folder (the longest that matches)."""
    hit = None
    for r in roots:
        if (directory == r or directory.startswith(r + "/")) and (hit is None or len(r) > len(hit)):
            hit = r
    return hit


def album_key(r) -> str:
    """A folder + its cleaned-up album: the copies that make up one album."""
    return f"{r['directory']}\n{norm_title(r['album'])}" if norm_title(r["album"]) else ""


def placement(rows) -> tuple[dict[int, str | None], dict[str, int]]:
    """Each track's library, and how many tracks share each album_key."""
    from api.config import get_library_roots
    roots = [os.path.normpath(str(r)) for r in get_library_roots()]
    lib, mates = {}, {}
    for r in rows:
        lib[r["id"]] = library_of(r["directory"], roots)
        k = album_key(r)
        if k:
            mates[k] = mates.get(k, 0) + 1
    return lib, mates


def album_sets(groups: list[list[int]], key: dict[int, str], sizes: dict[str, int]) -> list[list[str]]:
    """
    Albums (album_key) that duplicate each other, two or more each: two are
    joined when at least half the smaller one's tracks have a copy in the
    other, so a compilation sharing a song or two doesn't chain unrelated
    albums together.
    """
    shared: dict[tuple[str, str], int] = {}
    for g in groups:
        ks = sorted({key[t] for t in g if key.get(t)})
        for i, a in enumerate(ks):
            for b in ks[i + 1:]:
                shared[(a, b)] = shared.get((a, b), 0) + 1
    parent: dict[str, str] = {}

    def find(a: str) -> str:
        while parent.setdefault(a, a) != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a
    for (a, b), n in shared.items():
        if n * 2 >= min(sizes.get(a, 1), sizes.get(b, 1)):
            parent[find(b)] = find(a)
    sets: dict[str, list[str]] = {}
    for k in parent:
        sets.setdefault(find(k), []).append(k)
    return [sorted(v) for v in sets.values() if len(v) > 1]


def minimum() -> int:
    """The threshold setting (Duplicate tracks ⚙)."""
    try:
        from api.config import _load
        return int(_load().duplicate_min_likelihood)
    except Exception:
        return DEFAULT_MIN


def scored(conn, min_pct: int | None = None) -> tuple[list[list[int]], dict[int, dict]]:
    """
    Duplicate groups (track ids, each keeper-first, by artist and title) from
    the pairs at least min_pct likely, and per track in a group its best pair:
    {"pct", "kinds": {kind: %}, "with": other track id}.
    """
    floor = minimum() if min_pct is None else min_pct
    rows = {r["id"]: r for r in conn.execute(
        "SELECT id, title, artist, album, directory, mb_track_id, duration, format, bitrate, sample_rate, size FROM tracks")}
    ev: Evidence = {}
    _by_tags(rows.values(), ev)
    _by_recording(rows.values(), ev)
    _by_sound(conn, ev)
    parent: dict[int, int] = {}

    def find(x):
        while parent.get(x, x) != x:
            parent[x] = parent.get(parent[x], parent[x])
            x = parent[x]
        return x

    both = _both_index(keep_both())
    best: dict[int, dict] = {}
    for (a, b), kinds in ev.items():
        pct = likelihood(kinds)
        if pct < floor or a not in rows or b not in rows:
            continue
        da, db_ = rows[a]["directory"], rows[b]["directory"]
        if da != db_ and both.get(da, set()) & both.get(db_, set()):
            continue                 # albums kept as both
        parent.setdefault(a, a)
        parent.setdefault(b, b)
        parent[find(b)] = find(a)
        for x, y in ((a, b), (b, a)):
            if pct > best.get(x, {}).get("pct", -1):
                best[x] = {"pct": pct, "kinds": {k: round(v) for k, v in kinds.items()}, "with": y}
    groups: dict[int, list[int]] = {}
    for x in parent:
        groups.setdefault(find(x), []).append(x)
    lib, mates = placement(rows.values())
    order = keep_order()

    def keeper(i):
        r = rows[i]
        pos = order.index(lib[i]) if lib[i] in order else len(order)
        return (-pos, mates.get(album_key(r), 1), *rank_key(r))
    out = [sorted(g, key=keeper, reverse=True) for g in groups.values() if len(g) > 1]
    out.sort(key=lambda g: (norm_artist(rows[g[0]]["artist"]), norm_title(rows[g[0]]["title"])))
    return out, best


def compute(conn, min_pct: int | None = None) -> list[list[int]]:
    """Duplicate groups (track ids), each keeper-first."""
    return scored(conn, min_pct)[0]


def albums(conn) -> list[list[str]]:
    """Folders holding the same album (cleaned-up album + album artist), two or more each."""
    seen: dict[tuple, set] = {}
    for r in conn.execute("SELECT DISTINCT directory, album, COALESCE(NULLIF(album_artist, ''), artist) AS aa "
                          "FROM tracks WHERE album IS NOT NULL AND album != ''"):
        k = (norm_title(r["album"]), norm_artist(r["aa"]))
        if k[0]:
            seen.setdefault(k, set()).add(r["directory"])
    kept = [set(ds) for ds in keep_both()]
    return [sorted(d) for d in seen.values() if len(d) > 1 and not any(d <= k for k in kept)]


# Last computed: track id -> its group's position; folder -> its album group's.
_rank: dict[int, int] = {}
_folders: dict[str, int] = {}
_groups: list[list[int]] = []
_best: dict[int, dict] = {}


_state: tuple | None = None


def refresh(conn) -> None:
    """Recompute, unless nothing that matters changed since the last time."""
    global _rank, _folders, _state, _groups, _best
    from core.config import settings
    floor = minimum()
    state = (str(settings.config_dir), floor, tuple(keep_order()), repr(keep_both()), *conn.execute(
        "SELECT (SELECT COUNT(*) FROM tracks), (SELECT MAX(COALESCE(tagged_at, 0)) FROM tracks), "
        "(SELECT MAX(scanned_at) FROM tracks), (SELECT COUNT(*) FROM fingerprints), (SELECT TOTAL(mtime) FROM fingerprints), "
        "(SELECT COALESCE(SUM(id), 0) FROM tracks)").fetchone())
    if state == _state:
        return
    _groups, _best = scored(conn, floor)
    _rank = {tid: i for i, g in enumerate(_groups) for tid in g}
    _folders = {d: i for i, g in enumerate(albums(conn)) for d in g}
    _state = state


def dup_rank(track_id):
    return _rank.get(track_id)


def dup_album(directory):
    return _folders.get(directory)


def info(track_ids) -> dict[int, dict]:
    """
    For the list's ⧉ mark (after refresh): each of these tracks that has a
    duplicate -> {"pct", "kinds", "keeper": is it its group's keeper,
    "others": the rest of its group's ids, keeper first}.
    """
    out = {}
    for tid in track_ids:
        i = _rank.get(tid)
        if i is None:
            continue
        g = _groups[i]
        out[tid] = {**_best.get(tid, {}), "keeper": g[0] == tid, "others": [x for x in g if x != tid]}
    return out


def _short(path: str) -> str:
    from core.config import settings
    root = os.path.normpath(str(settings.music_dir))
    return os.path.relpath(path, root) if path.startswith(root + "/") else path


def preview(conn, selection: list[dict], proposed: dict[int, dict]) -> dict[int, dict]:
    """
    Which of the selection's tracks would be duplicates once `proposed`
    (track id -> {title, artist, album, mb_track_id}) is written, by tags and
    MusicBrainz recording (fingerprints don't change with tags, so they're
    left out). `selection` is the tracks as staged. Per track that would be:
    {"pct", "new": not one before, "with": [{id, path, title, album, pct, new,
    in_selection}], best first}.
    """
    floor = minimum()
    sel = {t["id"]: dict(t) for t in selection}
    after = {i: {**t, **{k: v for k, v in proposed.get(i, {}).items() if v}} for i, t in sel.items()}
    want_tags = {(norm_title(t["title"]), norm_artist(t["artist"])) for d in (sel, after) for t in d.values()}
    want_mb = {(t.get("mb_track_id") or "").strip().lower() for d in (sel, after) for t in d.values()} - {""}
    others = [dict(r) for r in conn.execute(
        "SELECT id, title, artist, album, directory, filename, mb_track_id, duration FROM tracks")
        if r["id"] not in sel and ((norm_title(r["title"]), norm_artist(r["artist"])) in want_tags
                                   or (r["mb_track_id"] or "").strip().lower() in want_mb)]

    def pairs(mine: dict[int, dict]) -> dict[tuple[int, int], int]:
        ev: Evidence = {}
        rows = others + list(mine.values())
        _by_tags(rows, ev)
        _by_recording(rows, ev)
        return {k: likelihood(v) for k, v in ev.items() if (k[0] in sel or k[1] in sel)}

    before, now = pairs(sel), pairs(after)
    both = _both_index(keep_both())
    info_of = {r["id"]: r for r in others} | after
    out: dict[int, dict] = {}
    for (a, b), pct in now.items():
        if pct < floor:
            continue
        da, db_ = info_of[a].get("directory"), info_of[b].get("directory")
        if da and db_ and da != db_ and both.get(os.path.normpath(da), set()) & both.get(os.path.normpath(db_), set()):
            continue
        new = before.get((a, b), 0) < floor
        for x, y in ((a, b), (b, a)):
            if x not in sel:
                continue
            o = info_of[y]
            e = out.setdefault(x, {"pct": 0, "new": False, "with": []})
            e["with"].append({"id": y, "path": _short(os.path.join(o.get("directory") or "", o.get("filename") or "")),
                              "title": o.get("title"), "album": o.get("album"), "pct": pct, "new": new,
                              "in_selection": y in sel})
            e["pct"] = max(e["pct"], pct)
            e["new"] = e["new"] or new
    for e in out.values():
        e["with"].sort(key=lambda w: -w["pct"])
        del e["with"][8:]
    return out
