"""MP3 recording IDs: written to TXXX and UFID, read from either, and the repair."""
import json
import time

from mutagen.id3 import ID3, TXXX, UFID

from core import mp3ids
from core.tagger import UFID_OWNER, mp3_recording_ids, read_tags, write_tags
from tests.test_staging import _insert

REC, OLD = "11111111-0000-0000-0000-000000000001", "22222222-0000-0000-0000-000000000002"


def _frames(path, txxx=None, ufid=None):
    t = ID3(path)
    t.delall("TXXX:MusicBrainz Track Id")
    t.delall(f"UFID:{UFID_OWNER}")
    if txxx:
        t.add(TXXX(encoding=3, desc="MusicBrainz Track Id", text=[txxx]))
    if ufid:
        t.add(UFID(owner=UFID_OWNER, data=ufid.encode()))
    t.save(path)


def test_write_sets_both_and_clearing_removes_both(make_audio):
    p = make_audio(".mp3")
    write_tags(p, {"mb_track_id": REC})
    assert mp3_recording_ids(str(p)) == (REC, REC)
    write_tags(p, {"mb_track_id": ""})
    assert mp3_recording_ids(str(p)) == (None, None)


def test_read_prefers_txxx_then_ufid(make_audio):
    p = make_audio(".mp3")
    _frames(p, ufid=OLD)
    assert read_tags(p)["mb_track_id"] == OLD
    _frames(p, txxx=REC, ufid=OLD)
    assert read_tags(p)["mb_track_id"] == REC


def test_classify():
    assert mp3ids.classify(REC, None) == ("add_ufid", REC)
    assert mp3ids.classify(REC, OLD) == ("replace_ufid", REC)
    assert mp3ids.classify(None, OLD) == ("add_txxx", OLD)
    assert mp3ids.classify(REC, REC.upper()) is None and mp3ids.classify(None, None) is None


def _wait():
    for _ in range(200):
        if mp3ids.status()["status"] != "running":
            return mp3ids.status()
        time.sleep(0.02)
    raise AssertionError("still running")


def test_check_then_fix_writes_and_logs(client, make_audio, tmp_path, monkeypatch):
    from core.config import settings
    monkeypatch.setattr(settings, "config_dir", tmp_path)
    files = {}
    for name, txxx, ufid in (("a", REC, None), ("b", REC, OLD), ("c", None, OLD), ("d", REC, REC)):
        p = make_audio(".mp3")
        dst = tmp_path / f"{name}.mp3"
        p.rename(dst)
        _frames(dst, txxx, ufid)
        files[name] = dst
        _insert(dst)
    mp3ids.state.update(status="idle", found=[])
    assert client.post("/api/library/mp3-ids/fix").status_code == 400      # check first
    client.post("/api/library/mp3-ids/check")
    s = _wait()
    assert s["counts"] == {"add_ufid": 1, "replace_ufid": 1, "add_txxx": 1} and s["found_total"] == 3
    assert mp3_recording_ids(str(files["b"])) == (REC, OLD)                 # a check changes nothing

    client.post("/api/library/mp3-ids/fix")
    s = _wait()
    assert s["fixed"] == {"files": 3, "failed": []} and s["found_total"] == 0
    assert mp3_recording_ids(str(files["a"])) == (REC, REC)
    assert mp3_recording_ids(str(files["b"])) == (REC, REC)
    assert mp3_recording_ids(str(files["c"])) == (OLD, OLD)
    log = json.load(open(s["log"]))
    assert {(e["path"].rsplit("/", 1)[1], e["ufid"], e["now"]) for e in log} == {
        ("a.mp3", None, REC), ("b.mp3", OLD, REC), ("c.mp3", OLD, OLD)}
