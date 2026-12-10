"""
Tag read/write for MP3, FLAC, AAC/M4A, and OGG Vorbis via mutagen.

Uses mutagen's Easy* interfaces for a unified key namespace across formats.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import mutagen
from mutagen.easyid3 import EasyID3
from mutagen.easymp4 import EasyMP4, EasyMP4Tags

from core.multivalue import MULTI_FIELDS, join_values, split_values

# EasyMP4 doesn't register composer/bpm by default — add them so the MP4/M4A
# path handles the same field set as ID3 and Vorbis.
for _key, _atom in (("composer", "\xa9wrt"),):
    if _key not in EasyMP4.Get:
        EasyMP4.RegisterTextKey(_key, _atom)
if "bpm" not in EasyMP4.Get:
    EasyMP4.RegisterIntKey("bpm", "tmpo")
# The record label, where Picard keeps it: TPUB (MP3), LABEL (Vorbis comments:
# the easy key is the comment name), an iTunes freeform LABEL atom (MP4).
if "label" not in EasyID3.valid_keys:
    EasyID3.RegisterTextKey("label", "TPUB")
if "label" not in EasyMP4.Get:
    EasyMP4Tags.RegisterFreeformKey("label", "LABEL")
# MP3 comments: EasyID3 has no "comment" key, so without this an MP3's comment
# never showed and writing one failed. The plain comment is the COMM frame with
# no description; iTunes' own (iTunNORM, iTunSMPB...) have one and are kept.
if "comment" not in EasyID3.valid_keys:
    def _plain_comm(id3):
        return [k for k, f in id3.items() if k.startswith("COMM") and not f.desc]

    def _comm_get(id3, key):
        return [str(t) for k in _plain_comm(id3) for t in id3[k].text]

    def _comm_set(id3, key, value):
        from mutagen.id3 import COMM
        for k in _plain_comm(id3):
            del id3[k]
        id3.add(COMM(encoding=3, lang="eng", desc="", text=list(value)))

    def _comm_delete(id3, key):
        for k in _plain_comm(id3):
            del id3[k]

    EasyID3.RegisterKey("comment", _comm_get, _comm_set, _comm_delete)

AUDIO_EXTENSIONS = {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".oga"}
# Any audio file, tggr reads it or not: a folder holding one of these is never
# "empty", and these are never another file to move or delete with an album.
ANY_AUDIO = AUDIO_EXTENSIONS | {
    ".wav", ".wave", ".aif", ".aiff", ".aifc", ".m4p", ".m4b", ".mp4", ".alac", ".opus", ".wma", ".ape",
    ".wv", ".mpc", ".mp2", ".mka", ".dsf", ".dff", ".tta", ".shn", ".ra", ".ac3", ".dts", ".mid", ".midi",
}

# Mapping: internal field name → easy-tag key
_TO_EASY: dict[str, str] = {
    "title": "title",
    "artist": "artist",
    "album": "album",
    "album_artist": "albumartist",
    "year": "date",
    "genre": "genre",
    "track_number": "tracknumber",
    "disc_number": "discnumber",
    "comment": "comment",
    "composer": "composer",
    "bpm": "bpm",
    "label": "label",
}

_FROM_EASY: dict[str, str] = {v: k for k, v in _TO_EASY.items()}

# Fields that the Easy* interface can't handle uniformly, written per format
# below (lyrics = USLT/©lyr/VORBIS; compilation = TCMP/cpil/VORBIS).
_EXTENDED = ["lyrics", "compilation"]

# Canonical ordered list of editable tag fields (single source of truth).
TAG_FIELDS: list[str] = list(_TO_EASY) + _EXTENDED

# MusicBrainz ID fields — handled separately per format
_MB_TXXX = {
    "mb_track_id":        "MusicBrainz Track Id",
    "mb_artist_id":       "MusicBrainz Artist Id",
    "mb_album_id":        "MusicBrainz Album Id",
    "mb_album_artist_id": "MusicBrainz Album Artist Id",
    "mb_release_group_id": "MusicBrainz Release Group Id",
    "mb_release_track_id": "MusicBrainz Release Track Id",
}
_MB_VORBIS = {
    "mb_track_id":        "musicbrainz_trackid",
    "mb_artist_id":       "musicbrainz_artistid",
    "mb_album_id":        "musicbrainz_albumid",
    "mb_album_artist_id": "musicbrainz_albumartistid",
    "mb_release_group_id": "musicbrainz_releasegroupid",
    "mb_release_track_id": "musicbrainz_releasetrackid",
}
# Picard's names. "Track Id" is the RECORDING; "Release Track Id" the track on this release.
MB_FIELDS: list[str] = list(_MB_TXXX)

# ReplayGain, as rsgain writes it (core/replaygain.py): the same name in a TXXX
# frame, a Vorbis comment and an MP4 freeform atom. Read in either case.
_RG_NAMES = {
    "rg_track_gain": "REPLAYGAIN_TRACK_GAIN",
    "rg_track_peak": "REPLAYGAIN_TRACK_PEAK",
    "rg_album_gain": "REPLAYGAIN_ALBUM_GAIN",
    "rg_album_peak": "REPLAYGAIN_ALBUM_PEAK",
}
RG_FIELDS: list[str] = list(_RG_NAMES)

# What a CD rip records about its disc (griflab tools/cd-ripper): the disc ID
# as Picard names it, the table of contents in MusicBrainz's toc form, the
# disc's barcode (MCN), the track's ISRC, how the ripper named it (exact /
# near / none) and what cdparanoia had to repair. TXXX names for MP3 (an MP3
# ISRC in TSRC isn't read), Vorbis comments, MP4 freeform.
_DISC_TXXX = {
    "mb_disc_id":  "MusicBrainz Disc Id",
    "cd_toc":      "MUSICBRAINZ_TOC",
    "barcode":     "BARCODE",
    "isrc":        "ISRC",
    "rip_match":   "RIP_MATCH",
    "rip_quality": "RIP_QUALITY",
}
_DISC_VORBIS = {"mb_disc_id": "musicbrainz_discid", **{k: v.lower() for k, v in _DISC_TXXX.items() if k != "mb_disc_id"}}
DISC_FIELDS: list[str] = list(_DISC_TXXX)
# Read from the file only when asked (NULL in the DB = never read): undo
# leaves those alone.
READ_LATE_FIELDS: list[str] = RG_FIELDS + DISC_FIELDS

# Aurral's own record of what it downloaded (JSON: artistMbid, albumMbid = the
# release group, trackMbid = the recording it was asked for), written into its
# downloads as TXXX / Vorbis / MP4 freeform AURRAL_IDS, sometimes "AURRAL_IDS="-
# prefixed. Read only: core/integrations.py unmonitors that track in Aurral.
AURRAL_TAG = "AURRAL_IDS"


def _aurral_ids(raw) -> str | None:
    """The JSON text of an AURRAL_IDS value, or None when it isn't one."""
    import json
    text = (bytes(raw).decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw or "")).strip()
    if text.startswith(AURRAL_TAG + "="):
        text = text[len(AURRAL_TAG) + 1:]
    try:
        ids = json.loads(text)
    except ValueError:
        return None
    return json.dumps(ids, sort_keys=True) if isinstance(ids, dict) and ids.get("trackMbid") else None


# Every field kept in a format's free-form tags.
_FREE_TXXX = {**_MB_TXXX, **_RG_NAMES, **_DISC_TXXX}
_FREE_VORBIS = {**_MB_VORBIS, **{k: v.lower() for k, v in _RG_NAMES.items()}, **_DISC_VORBIS}


def _joined(val: Any) -> str | None:
    """All values of a (possibly multi-value) tag as one '; '-joined string."""
    vals = val if isinstance(val, list) else ([] if val is None else [val])
    out = split_values("; ".join(str(v) for v in vals))
    return join_values(out) if out else None


def _first(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, list):
        return str(val[0]) if val else None
    return str(val)


def read_tags(path: str | Path, extended: bool = True) -> dict:
    """
    Return normalised tag fields + duration/format for an audio file.

    `extended` reads lyrics/compilation via a second (per-format) open; callers
    that don't need them (e.g. a scan with those tags disabled) can skip it.
    """
    f = mutagen.File(str(path), easy=True)
    if f is None:
        return {}

    tags = f.tags or {}
    result: dict = {internal: _first(tags.get(easy)) for easy, internal in _FROM_EASY.items()}
    # Multi-value fields keep EVERY value (Lidarr writes several genre frames;
    # keeping only the first silently dropped the rest, and the next save
    # wrote that loss back to the file). One string, "; "-joined.
    for internal in MULTI_FIELDS:
        result[internal] = _joined(tags.get(_TO_EASY[internal]))
    if extended:
        result.update(_read_extended(str(path)))
    else:
        result["lyrics"] = result["compilation"] = None
        art = read_cover(path)
        result.update(cover_info(art[1] if art else None))
    result.update(_read_mb_ids(str(path)))
    info = f.info
    result["duration"] = getattr(info, "length", None)
    result["format"] = _detect_format(str(path))
    result["sample_rate"] = getattr(info, "sample_rate", None)
    result["channels"] = getattr(info, "channels", None)
    bitrate = getattr(info, "bitrate", None)
    # FLAC and some lossless streams don't expose a bitrate — approximate it.
    if not bitrate and result["duration"]:
        try:
            bitrate = int(os.path.getsize(str(path)) * 8 / result["duration"])
        except OSError:
            bitrate = None
    result["bitrate"] = bitrate or None
    return result


def write_tags(path: str | Path, updates: dict) -> None:
    """
    Write tag updates to an audio file.
    Only keys present in `updates` are changed; others are left untouched.
    Pass None or "" for a key to delete that tag.
    """
    from core import integrations; integrations.changed(path)   # Navidrome/MA rescan, debounced
    f = mutagen.File(str(path), easy=True)
    if f is None:
        raise ValueError(f"Cannot open audio file: {path}")
    if f.tags is None:
        f.add_tags()

    for internal_key, easy_key in _TO_EASY.items():
        if internal_key not in updates:
            continue
        val = updates[internal_key]
        if val is None or val == "":
            if easy_key in f.tags:
                del f.tags[easy_key]
        elif internal_key in MULTI_FIELDS:
            # "; "-joined in the app -> one native value per item in the file.
            f.tags[easy_key] = split_values(str(val)) or [str(val)]
        else:
            f.tags[easy_key] = [str(val)]

    f.save()

    mb_updates = {k: updates[k] for k in _FREE_TXXX if k in updates}
    if mb_updates:
        _write_mb_ids(str(path), mb_updates)

    if any(k in updates for k in _EXTENDED):
        _write_extended(str(path), updates)


def _write_mb_ids(path: str, mb_updates: dict) -> None:
    """Write MusicBrainz ID and ReplayGain fields using format-specific raw APIs."""
    ext = Path(path).suffix.lower()

    if ext == ".mp3":
        from mutagen.id3 import ID3, TXXX
        try:
            tags = ID3(path)
        except Exception:
            tags = ID3()
        for field, val in mb_updates.items():
            desc = _FREE_TXXX[field]
            tags.delall(f"TXXX:{desc}")
            tags.delall(f"TXXX:{desc.lower()}")
            if val:
                tags.add(TXXX(encoding=3, desc=desc, text=[val]))
            if field == "mb_track_id":
                _set_ufid(tags, val)
        tags.save(path)

    elif ext in (".flac", ".ogg", ".oga", ".opus"):
        f = mutagen.File(path)   # Vorbis comments: keys ignore case
        if f.tags is None:
            f.add_tags()
        for field, val in mb_updates.items():
            key = _FREE_VORBIS[field]
            if val:
                f[key] = [val]
            elif key in f:
                del f[key]
        f.save()

    elif ext in (".m4a", ".aac"):
        from mutagen.mp4 import MP4, MP4FreeForm
        f = MP4(path)
        if f.tags is None:
            f.add_tags()
        for field, val in mb_updates.items():
            key = f"----:com.apple.iTunes:{_FREE_TXXX[field]}"
            for k in {key, key.lower().replace("----:com.apple.itunes:", "----:com.apple.iTunes:")}:
                if k in f.tags:
                    del f.tags[k]
            if val:
                f.tags[key] = [MP4FreeForm(val.encode())]
        f.save()


# An MP3's recording ID lives in two places: Picard's TXXX "MusicBrainz Track Id"
# and the UFID frame owned by musicbrainz.org. Players and Aurral (music-metadata)
# read only the UFID, so tggr writes both and reads TXXX, falling back to UFID.
UFID_OWNER = "http://musicbrainz.org"


def _set_ufid(tags, val: str | None) -> None:
    from mutagen.id3 import UFID
    tags.delall(f"UFID:{UFID_OWNER}")
    if val:
        tags.add(UFID(owner=UFID_OWNER, data=str(val).encode()))


def mp3_recording_ids(path: str) -> tuple[str | None, str | None]:
    """An MP3's recording ID as (TXXX, UFID); None where missing. Raises when unreadable."""
    from mutagen.id3 import ID3
    tags = ID3(path)
    frames = tags.getall(f"TXXX:{_MB_TXXX['mb_track_id']}") or tags.getall(f"TXXX:{_MB_TXXX['mb_track_id'].lower()}")
    txxx = str(frames[0].text[0]).strip() if frames and frames[0].text else None
    u = tags.getall(f"UFID:{UFID_OWNER}")
    ufid = u[0].data.decode("utf-8", "replace").strip() if u and u[0].data else None
    return txxx or None, ufid or None


def set_mp3_recording_id(path: str, val: str) -> None:
    """Write the recording ID to both the TXXX frame and the UFID."""
    _write_mb_ids(path, {"mb_track_id": val})


def _read_mb_ids(path: str) -> dict:
    """The MusicBrainz IDs and ReplayGain values from their format-specific tags. Never raises."""
    out: dict = dict.fromkeys([*MB_FIELDS, *RG_FIELDS, *DISC_FIELDS, "aurral_ids"])
    ext = Path(path).suffix.lower()
    try:
        if ext == ".mp3":
            from mutagen.id3 import ID3
            tags = ID3(path)
            for field, desc in _FREE_TXXX.items():
                frames = tags.getall(f"TXXX:{desc}") or tags.getall(f"TXXX:{desc.lower()}")
                if frames and frames[0].text:
                    out[field] = str(frames[0].text[0]) or None
            if not out["mb_track_id"]:
                u = tags.getall(f"UFID:{UFID_OWNER}")
                if u and u[0].data:
                    out["mb_track_id"] = u[0].data.decode("utf-8", "replace").strip() or None
            frames = tags.getall(f"TXXX:{AURRAL_TAG}") or tags.getall(f"TXXX:{AURRAL_TAG.lower()}")
            if frames and frames[0].text:
                out["aurral_ids"] = _aurral_ids(frames[0].text[0])
        elif ext in (".flac", ".ogg", ".oga", ".opus"):
            f = mutagen.File(path)
            if f is not None and f.tags is not None:
                for field, key in _FREE_VORBIS.items():
                    vals = f.tags.get(key)
                    if vals:
                        out[field] = str(vals[0]) or None
                vals = f.tags.get(AURRAL_TAG.lower())
                if vals:
                    out["aurral_ids"] = _aurral_ids(vals[0])
        elif ext in (".m4a", ".aac"):
            from mutagen.mp4 import MP4
            f = MP4(path)
            t = f.tags or {}
            for field, desc in _FREE_TXXX.items():
                vals = t.get(f"----:com.apple.iTunes:{desc}") or t.get(f"----:com.apple.iTunes:{desc.lower()}")
                if vals:
                    v = vals[0]   # MP4FreeForm is bytes
                    out[field] = (bytes(v).decode("utf-8", "replace") if isinstance(v, bytes) else str(v)) or None
            vals = t.get(f"----:com.apple.iTunes:{AURRAL_TAG}")
            if vals:
                out["aurral_ids"] = _aurral_ids(vals[0])
    except Exception:
        pass
    return out


def read_disc_tags(path: str) -> dict:
    """The file's disc tags (DISC_FIELDS), "" for each it doesn't have."""
    got = _read_mb_ids(path)
    return {f: got.get(f) or "" for f in DISC_FIELDS}


def read_replaygain(path: str) -> dict:
    """The file's ReplayGain values, "" for each it doesn't have."""
    got = _read_mb_ids(path)
    return {f: got.get(f) or "" for f in RG_FIELDS}


def _read_extended(path: str) -> dict:
    """Read lyrics/compilation via format-specific frames. Never raises."""
    ext = Path(path).suffix.lower()
    out: dict = {"lyrics": None, "compilation": None, **cover_info(None)}
    try:
        if ext == ".mp3":
            from mutagen.id3 import ID3
            tags = ID3(path)
            apic = tags.getall("APIC")
            out.update(cover_info(apic[0].data if apic else None))
            uslt = tags.getall("USLT")
            if uslt:
                out["lyrics"] = uslt[0].text
            tcmp = tags.getall("TCMP")
            if tcmp and tcmp[0].text and str(tcmp[0].text[0]) not in ("0", ""):
                out["compilation"] = "1"
        elif ext in (".m4a", ".aac"):
            from mutagen.mp4 import MP4
            f = MP4(path)
            covr = f.get("covr")
            out.update(cover_info(bytes(covr[0]) if covr else None))
            lyr = f.get("\xa9lyr")
            out["lyrics"] = lyr[0] if lyr else None
            out["compilation"] = "1" if f.get("cpil") else None
        elif ext in (".flac", ".ogg", ".oga"):
            f = mutagen.File(path)
            pics = getattr(f, "pictures", None)
            if pics:
                out.update(cover_info(pics[0].data))
            elif f.get("metadata_block_picture"):
                import base64
                from mutagen.flac import Picture
                out.update(cover_info(Picture(base64.b64decode(f["metadata_block_picture"][0])).data))
            lyr = f.get("lyrics")
            out["lyrics"] = lyr[0] if lyr else None
            comp = f.get("compilation")
            out["compilation"] = "1" if (comp and str(comp[0]) not in ("0", "")) else None
    except Exception:
        pass
    return out


def _write_extended(path: str, updates: dict) -> None:
    """Write lyrics/compilation using format-specific frames."""
    ext = Path(path).suffix.lower()
    has_lyr, lyrics = "lyrics" in updates, updates.get("lyrics")
    has_cmp, comp = "compilation" in updates, updates.get("compilation")

    if ext == ".mp3":
        from mutagen.id3 import ID3, USLT, TCMP
        try:
            tags = ID3(path)
        except Exception:
            tags = ID3()
        if has_lyr:
            tags.delall("USLT")
            if lyrics:
                tags.add(USLT(encoding=3, lang="eng", desc="", text=lyrics))
        if has_cmp:
            tags.delall("TCMP")
            if comp:
                tags.add(TCMP(encoding=3, text=["1"]))
        tags.save(path)

    elif ext in (".m4a", ".aac"):
        from mutagen.mp4 import MP4
        f = MP4(path)
        if f.tags is None:
            f.add_tags()
        if has_lyr:
            if lyrics:
                f["\xa9lyr"] = [lyrics]
            elif "\xa9lyr" in f:
                del f["\xa9lyr"]
        if has_cmp:
            if comp:
                f["cpil"] = True
            elif "cpil" in f:
                del f["cpil"]
        f.save()

    elif ext in (".flac", ".ogg", ".oga"):
        f = mutagen.File(path)
        if has_lyr:
            if lyrics:
                f["lyrics"] = [lyrics]
            elif "lyrics" in f:
                del f["lyrics"]
        if has_cmp:
            if comp:
                f["compilation"] = ["1"]
            elif "compilation" in f:
                del f["compilation"]
        f.save()


def _detect_format(path: str) -> str:
    return {
        ".mp3": "mp3",
        ".flac": "flac",
        ".m4a": "aac",
        ".aac": "aac",
        ".ogg": "ogg",
        ".oga": "ogg",
    }.get(Path(path).suffix.lower(), "unknown")


def is_audio_file(path: str | Path) -> bool:
    return Path(path).suffix.lower() in AUDIO_EXTENSIONS


def image_size(data: bytes) -> tuple[int | None, int | None]:
    """(width, height) from an image's header; (None, None) if unreadable."""
    try:
        from io import BytesIO
        from PIL import Image
        return Image.open(BytesIO(data)).size
    except Exception:  # noqa: BLE001
        return None, None


def cover_info(data: bytes | None) -> dict:
    """has_cover + cover_width/height/bytes columns for embedded art `data` (None = none)."""
    if not data:
        return {"has_cover": 0, "cover_width": None, "cover_height": None, "cover_bytes": None}
    w, h = image_size(data)
    return {"has_cover": 1, "cover_width": w, "cover_height": h, "cover_bytes": len(data)}


def read_cover(path: str | Path) -> tuple[str, bytes] | None:
    """Return (mime_type, image_data) for the embedded cover art, or None."""
    p = str(path)
    ext = Path(path).suffix.lower()
    try:
        if ext == ".mp3":
            from mutagen.id3 import ID3, APIC
            f = ID3(p)
            for tag in f.values():
                if isinstance(tag, APIC):
                    return tag.mime, tag.data

        elif ext == ".flac":
            from mutagen.flac import FLAC
            f = FLAC(p)
            if f.pictures:
                pic = f.pictures[0]
                return pic.mime, pic.data

        elif ext in (".m4a", ".aac"):
            from mutagen.mp4 import MP4, MP4Cover
            f = MP4(p)
            if f.tags and "covr" in f.tags:
                cover = f.tags["covr"][0]
                mime = "image/jpeg" if cover.imageformat == MP4Cover.FORMAT_JPEG else "image/png"
                return mime, bytes(cover)

        elif ext in (".ogg", ".oga"):
            from mutagen.oggvorbis import OggVorbis
            from mutagen.flac import Picture
            import base64
            f = OggVorbis(p)
            if "metadata_block_picture" in f:
                pic_data = base64.b64decode(f["metadata_block_picture"][0])
                pic = Picture(pic_data)
                return pic.mime, pic.data

    except Exception:
        pass
    return None


def write_cover(path: str | Path, mime_type: str, image_data: bytes) -> None:
    """Write (or replace) the embedded cover art for an audio file."""
    from core import integrations; integrations.changed(path)   # Navidrome/MA rescan, debounced
    p = str(path)
    ext = Path(path).suffix.lower()

    if ext == ".mp3":
        from mutagen.id3 import ID3, APIC
        try:
            f = ID3(p)
        except Exception:
            from mutagen.id3 import ID3NoHeaderError
            f = ID3()
        f.delall("APIC")
        f.add(APIC(encoding=3, mime=mime_type, type=3, desc="Cover", data=image_data))
        f.save(p)

    elif ext == ".flac":
        from mutagen.flac import FLAC, Picture
        f = FLAC(p)
        f.clear_pictures()
        pic = Picture()
        pic.type = 3
        pic.mime = mime_type
        pic.data = image_data
        pic.width = pic.height = pic.depth = pic.colors = 0
        f.add_picture(pic)
        f.save()

    elif ext in (".m4a", ".aac"):
        from mutagen.mp4 import MP4, MP4Cover
        f = MP4(p)
        if f.tags is None:
            f.add_tags()
        fmt = MP4Cover.FORMAT_JPEG if mime_type == "image/jpeg" else MP4Cover.FORMAT_PNG
        f.tags["covr"] = [MP4Cover(image_data, imageformat=fmt)]
        f.save()

    elif ext in (".ogg", ".oga"):
        from mutagen.oggvorbis import OggVorbis
        from mutagen.flac import Picture
        import base64
        f = OggVorbis(p)
        pic = Picture()
        pic.type = 3
        pic.mime = mime_type
        pic.data = image_data
        pic.width = pic.height = pic.depth = pic.colors = 0
        f["metadata_block_picture"] = [base64.b64encode(pic.write()).decode("ascii")]
        f.save()

    else:
        raise ValueError(f"Cover art not supported for format: {ext}")


def remove_cover(path: str | Path) -> None:
    """Remove all embedded cover art from an audio file."""
    from core import integrations; integrations.changed(path)   # Navidrome/MA rescan, debounced
    p = str(path)
    ext = Path(path).suffix.lower()
    if ext == ".mp3":
        from mutagen.id3 import ID3
        f = ID3(p)
        f.delall("APIC")
        f.save(p)
    elif ext == ".flac":
        from mutagen.flac import FLAC
        f = FLAC(p)
        f.clear_pictures()
        f.save()
    elif ext in (".m4a", ".aac"):
        from mutagen.mp4 import MP4
        f = MP4(p)
        if f.tags and "covr" in f.tags:
            del f.tags["covr"]
            f.save()
    elif ext in (".ogg", ".oga"):
        from mutagen.oggvorbis import OggVorbis
        f = OggVorbis(p)
        if "metadata_block_picture" in f:
            del f["metadata_block_picture"]
            f.save()
    else:
        raise ValueError(f"cover art not supported for {ext}")
