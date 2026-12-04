"""Settings → Log (core/logbuffer.py)."""
import logging

from core.logbuffer import RingHandler, redact


def test_redact():
    assert redact("GET /x?apikey=abc123&q=1") == "GET /x?apikey=***&q=1"
    assert redact("mailtos://me:hunter2@gmail.com") == "mailtos://me:***@gmail.com"
    assert redact("https://discord.com/api/webhooks/123/AbC-xyz") == "https://discord.com/api/webhooks/123/***"
    assert redact("discord://123/AbC-xyz") == "discord://123/***"
    assert redact("rest.view?u=admin&t=deadbeef&s=salt") == "rest.view?u=admin&t=***&s=***"


def test_ring_filters_and_follows():
    h = RingHandler(keep=3)
    lg = logging.getLogger("tggr.test.ring")
    lg.addHandler(h)
    lg.setLevel(logging.DEBUG)
    lg.propagate = False
    try:
        lg.debug("one")
        lg.info("two token=xyz")
        lg.warning("three")
        lg.error("four")
        r = h.query()
        assert [x["msg"] for x in r["records"]] == ["two token=***", "three", "four"]   # kept 3
        assert [x["msg"] for x in h.query(level="WARNING")["records"]] == ["three", "four"]
        assert [x["msg"] for x in h.query(q="FOUR")["records"]] == ["four"]
        last = r["last"]
        lg.info("five")
        assert [x["msg"] for x in h.query(after=last)["records"]] == ["five"]
    finally:
        lg.removeHandler(h)


def test_logs_api(client):
    logging.getLogger("tggr.test.api").warning("hello from the test")
    r = client.get("/api/logs", params={"q": "hello from the test"}).json()
    assert [x["msg"] for x in r["records"]] == ["hello from the test"]
    assert "hello from the test" in client.get("/api/logs/download").text
