"""
Real-audio round-trip tests. These require ffmpeg to synthesise fixtures and
are skipped when it is unavailable (they run in CI, which installs ffmpeg).
"""
import base64

import pytest

from core.tagger import read_tags, write_tags, read_cover, write_cover

# 1×1 transparent PNG
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)

FORMATS = [".mp3", ".flac", ".ogg", ".m4a"]


@pytest.mark.parametrize("ext", FORMATS)
def test_tag_write_read_roundtrip(make_audio, ext):
    path = make_audio(ext)
    write_tags(path, {
        "title": "So What", "artist": "Miles Davis", "album": "Kind of Blue",
        "year": "1959", "track_number": "3", "genre": "Jazz",
        "composer": "Miles Davis", "bpm": "132",
        "lyrics": "So what\nSo what", "compilation": "1",
    })
    tags = read_tags(path)
    assert tags["composer"] == "Miles Davis"
    assert tags["bpm"] == "132"
    assert tags["lyrics"] == "So what\nSo what"
    assert tags["compilation"] == "1"
    assert tags["title"] == "So What"
    assert tags["artist"] == "Miles Davis"
    assert tags["album"] == "Kind of Blue"
    assert tags["year"] == "1959"
    # MP4 may round-trip a track number as "3/0"; normalise before comparing.
    assert (tags["track_number"] or "").split("/")[0] == "3"
    assert tags["genre"] == "Jazz"
    assert tags["format"] != "unknown"
    assert tags["duration"] and tags["duration"] > 0
    # Audio-quality info read from the stream (fixtures are mono 44.1 kHz).
    assert tags["sample_rate"] == 44100
    assert tags["channels"] == 1
    assert tags["bitrate"] and tags["bitrate"] > 0


@pytest.mark.parametrize("ext", FORMATS)
def test_tag_deletion_via_empty_string(make_audio, ext):
    path = make_audio(ext)
    write_tags(path, {"title": "Temp"})
    assert read_tags(path)["title"] == "Temp"
    write_tags(path, {"title": ""})
    assert read_tags(path)["title"] in (None, "")


@pytest.mark.parametrize("ext", FORMATS)
def test_extended_fields_deletion(make_audio, ext):
    path = make_audio(ext)
    write_tags(path, {"lyrics": "keep", "compilation": "1"})
    assert read_tags(path)["lyrics"] == "keep"
    assert read_tags(path)["compilation"] == "1"
    write_tags(path, {"lyrics": "", "compilation": ""})
    tags = read_tags(path)
    assert tags["lyrics"] in (None, "")
    assert tags["compilation"] is None


@pytest.mark.parametrize("ext", FORMATS)
def test_cover_write_read_roundtrip(make_audio, ext):
    path = make_audio(ext)
    write_cover(path, "image/png", _PNG)
    result = read_cover(path)
    assert result is not None
    mime, data = result
    assert data == _PNG


@pytest.mark.parametrize("ext", FORMATS)
def test_multi_value_tags_keep_every_value(make_audio, ext):
    """Several native values (as Lidarr writes them) read back joined, and a
    '; '-joined value writes back as separate native values."""
    import mutagen
    path = make_audio(ext)
    f = mutagen.File(str(path), easy=True)
    if f.tags is None:
        f.add_tags()
    f.tags["genre"] = ["Folk", "Celtic"]
    f.save()
    assert read_tags(path)["genre"] == "Folk; Celtic"        # not just "Folk"

    write_tags(path, {"genre": "Trad; Folk ;", "artist": "Ann; Bob", "title": "A; B"})
    raw = mutagen.File(str(path), easy=True).tags
    assert list(raw["genre"]) == ["Trad", "Folk"]
    assert list(raw["artist"]) == ["Ann", "Bob"]
    assert list(raw["title"]) == ["A; B"]                    # single-value fields untouched
    assert read_tags(path)["genre"] == "Trad; Folk"


_MB = {"mb_track_id": "11111111-0000-0000-0000-000000000001", "mb_artist_id": "11111111-0000-0000-0000-000000000002",
       "mb_album_id": "11111111-0000-0000-0000-000000000003", "mb_album_artist_id": "11111111-0000-0000-0000-000000000004",
       "mb_release_group_id": "11111111-0000-0000-0000-000000000005",
       "mb_release_track_id": "11111111-0000-0000-0000-000000000006"}


@pytest.mark.parametrize("ext", FORMATS)
def test_musicbrainz_ids_roundtrip(make_audio, ext):
    """Every MB ID written is read back (they were written but never read before)."""
    path = make_audio(ext)
    write_tags(path, dict(_MB))
    assert {k: read_tags(path)[k] for k in _MB} == _MB
    write_tags(path, {"mb_release_group_id": ""})
    assert read_tags(path)["mb_release_group_id"] is None and read_tags(path)["mb_album_id"] == _MB["mb_album_id"]


@pytest.mark.parametrize("ext", FORMATS)
def test_label_roundtrip(make_audio, ext):
    """The record label, where Picard keeps it: TPUB / LABEL / the iTunes LABEL atom."""
    path = make_audio(ext)
    write_tags(path, {"label": "Columbia"})
    assert read_tags(path)["label"] == "Columbia"
    write_tags(path, {"label": ""})
    assert read_tags(path)["label"] is None


@pytest.mark.parametrize("ext", FORMATS)
def test_comment_roundtrip(make_audio, ext):
    """A comment reads and writes in every format (MP3: the COMM frame with no description)."""
    path = make_audio(ext)
    write_tags(path, {"comment": "ripped 2024"})
    assert read_tags(path)["comment"] == "ripped 2024"
    write_tags(path, {"comment": ""})
    assert read_tags(path)["comment"] is None


def test_mp3_comment_keeps_itunes_comments(make_audio):
    from mutagen.id3 import ID3, COMM
    path = make_audio(".mp3")
    write_tags(path, {"title": "x"})
    id3 = ID3(path)
    id3.add(COMM(encoding=3, lang="eng", desc="iTunNORM", text=["00000 0000"]))
    id3.save()
    write_tags(path, {"comment": "mine"})
    write_tags(path, {"comment": ""})
    assert [f.desc for f in ID3(path).getall("COMM")] == ["iTunNORM"]
