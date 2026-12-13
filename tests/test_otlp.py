"""Sending the step log to an OpenTelemetry endpoint."""
import atexit
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from hermes_notekeeper import otlp
from hermes_notekeeper.otlp import Exporter, LateExporter, target

AT = "2026-01-02T03:04:05.678+00:00"
CLOSED = "http://127.0.0.1:9/v1/logs"        # nothing listens on the discard port


def event(**fields):
    return {"_timestamp": AT, "event": "recall", **fields}


def wait_for(condition, seconds=10.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def exporter(otlp_server):
    sender = Exporter(otlp_server.url + "/v1/logs", {"Authorization": "Basic abc"})
    yield sender
    sender.close()


# ---- where to send ---------------------------------------------------------------------------------------

def test_nothing_is_sent_without_an_endpoint():
    assert target() is None


@pytest.mark.parametrize("settings, url", [
    ({"ENDPOINT": "http://c:4318"}, "http://c:4318/v1/logs"),
    ({"ENDPOINT": "https://c/api/default/"}, "https://c/api/default/v1/logs"),
    ({"LOGS_ENDPOINT": "http://c/custom"}, "http://c/custom"),
    ({"LOGS_ENDPOINT": "http://c/custom", "ENDPOINT": "http://other"}, "http://c/custom"),
])
def test_the_address_follows_the_opentelemetry_rules(monkeypatch, settings, url):
    for name, value in settings.items():
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_" + name, value)
    assert target() == (url, {})


@pytest.mark.parametrize("address", ["file:///etc/passwd", "localhost:4317", "ftp://c"])
def test_only_web_addresses_are_used(monkeypatch, address):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", address)
    assert target() is None


def test_headers_are_decoded_and_the_ones_for_logs_win(monkeypatch):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://c")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "Authorization=Basic%20YTpi==, stream-name = steps ,broken,=x")
    assert target()[1] == {"Authorization": "Basic YTpi==", "stream-name": "steps"}
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_LOGS_HEADERS", "x-team=notes")
    assert target()[1] == {"x-team": "notes"}


def test_an_empty_value_counts_as_not_set(monkeypatch):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_LOGS_ENDPOINT", "")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", " http://c ")
    assert target() == ("http://c/v1/logs", {})


# ---- when the address is looked up -----------------------------------------------------------------------

@pytest.fixture
def bot_env(monkeypatch):
    """The bot's .env as Hermes hands it out. While `known` is off, Hermes can't tell which bot is asking."""
    bot = SimpleNamespace(known=True, env={}, reads=0)

    def get_secret(name, default=None):
        bot.reads += 1
        if not bot.known:
            raise RuntimeError("no profile secret scope active")
        return bot.env.get(name, default)

    monkeypatch.setitem(sys.modules, "agent.secret_scope", SimpleNamespace(get_secret=get_secret))
    return bot


def test_the_address_is_looked_up_once_hermes_knows_the_bot(bot_env, otlp_server):
    bot_env.env["OTEL_EXPORTER_OTLP_LOGS_ENDPOINT"] = otlp_server.url + "/v1/logs"
    bot_env.known = False
    sender = LateExporter()
    assert bot_env.reads == 0
    sender.put(event(i=1))                      # too early: only in the local log
    bot_env.known = True
    sender.put(event(i=2))
    reads = bot_env.reads
    sender.put(event(i=3))
    sender.close()
    assert [r["i"] for r in otlp_server.records] == [2, 3] and bot_env.reads == reads


def test_the_address_is_not_looked_up_while_another_bot_is_served(bot_env, otlp_server):
    bot_env.env["OTEL_EXPORTER_OTLP_LOGS_ENDPOINT"] = otlp_server.url + "/v1/logs"
    served = ["other"]
    sender = LateExporter(lambda: served[0] == "mine")
    sender.put(event(i=1))
    assert bot_env.reads == 0
    served[0] = "mine"
    sender.put(event(i=2))
    sender.close()
    assert [r["i"] for r in otlp_server.records] == [2]


def test_a_missing_address_is_reported_once(bot_env, caplog):
    sender = LateExporter()
    sender.put(event(i=1))
    reads = bot_env.reads
    sender.put(event(i=2))
    sender.close()
    assert caplog.text.count("OTEL_EXPORTER_OTLP_LOGS_ENDPOINT") == 1 and bot_env.reads == reads


def test_nothing_is_sent_after_close(bot_env, otlp_server):
    bot_env.env["OTEL_EXPORTER_OTLP_LOGS_ENDPOINT"] = otlp_server.url
    sender = LateExporter()
    sender.close()
    sender.put(event())
    assert bot_env.reads == 0 and not otlp_server.requests


def test_events_arriving_together_share_one_exporter(bot_env, otlp_server):
    bot_env.env["OTEL_EXPORTER_OTLP_LOGS_ENDPOINT"] = otlp_server.url + "/v1/logs"
    sender, start = LateExporter(), threading.Barrier(8)

    def put(i):
        start.wait()
        sender.put(event(i=i))

    threads = [threading.Thread(target=put, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    sender.close()
    assert sorted(r["i"] for r in otlp_server.records) == list(range(8))


# ---- what is sent ----------------------------------------------------------------------------------------

def test_events_become_log_records(otlp_server, exporter):
    exporter.put(event(hits=2, ok=True, took=1.5, path="한국어/메모.md", errors=[], nested={"a": [1, "b"]}, gone=None))
    exporter.flush()
    (request,), (record,) = otlp_server.requests, otlp_server.records
    assert request["path"] == "/v1/logs" and request["headers"]["Content-Type"] == "application/json"
    assert request["headers"]["Authorization"] == "Basic abc"
    assert record == {"service": "hermes-notekeeper", "ns": 1767323045678000000, "severity": 9, "body": "recall", "event": "recall",
                      "hits": 2, "ok": True, "took": 1.5, "path": "한국어/메모.md", "errors": [], "nested": {"a": [1, "b"]}}


def test_broken_text_does_not_stop_the_batch(otlp_server, exporter):
    exporter.put(event(path="bad \ud800 name", other=object))
    exporter.flush()
    assert otlp_server.records[0]["path"] == "bad ? name" and exporter.dropped == 0


# ---- when it is sent -------------------------------------------------------------------------------------

def test_a_full_batch_is_sent_at_once(otlp_server, exporter):
    for i in range(200):
        exporter.put(event(i=i))
    assert wait_for(lambda: len(otlp_server.records) == 200)
    assert len(otlp_server.requests) == 1 and [r["i"] for r in otlp_server.records] == list(range(200))


def test_close_sends_the_rest_and_stops_the_thread(otlp_server):
    before = set(threading.enumerate())
    sender = Exporter(otlp_server.url, {})
    thread, = (t for t in threading.enumerate() if t.name == otlp.THREAD_NAME and t not in before)
    sender.put(event(i=1))
    sender.close()
    sender.close()
    sender.put(event(i=2))
    assert [r["i"] for r in otlp_server.records] == [1] and wait_for(lambda: not thread.is_alive())


# ---- when the endpoint can't take it ---------------------------------------------------------------------

@pytest.mark.parametrize("status, reply, dropped, reason", [
    (500, b"", 2, "HTTP Error 500"),
    (401, b"", 2, "HTTP Error 401"),
    (200, b'{"partialSuccess":{"rejectedLogRecords":"1","errorMessage":"too old"}}', 1, "too old"),
    (200, b"not json", 0, ""),
    (200, b"[]", 0, ""),
    (204, b"", 0, ""),
])
def test_refused_records_are_counted_and_reported_once(otlp_server, exporter, caplog, status, reply, dropped, reason):
    otlp_server.status, otlp_server.reply = status, reply
    exporter.put(event(i=1))
    exporter.put(event(i=2))
    exporter.flush()
    assert wait_for(lambda: len(otlp_server.records) == 2) and wait_for(lambda: exporter.dropped == dropped)
    exporter.put(event(i=3))
    exporter.flush()
    assert caplog.text.count("didn't accept") == (1 if dropped else 0) and reason in caplog.text


def test_redirects_are_not_followed(otlp_server, exporter, caplog):
    otlp_server.status, otlp_server.reply_headers = 302, {"Location": otlp_server.url + "/elsewhere"}
    exporter.put(event())
    exporter.flush()
    assert wait_for(lambda: exporter.dropped == 1) and [r["path"] for r in otlp_server.requests] == ["/v1/logs"]


def test_a_header_that_cannot_be_sent_is_not_quoted_in_the_warning(otlp_server, caplog):
    sender = Exporter(otlp_server.url, {"Authorization": "Basic hunter2\nx"})
    sender.put(event())
    sender.close()
    assert sender.dropped == 1 and "didn't accept" in caplog.text and "hunter2" not in caplog.text


def test_a_dead_endpoint_never_slows_the_agent_down():
    sender = Exporter(CLOSED, {})
    start = time.monotonic()
    for i in range(500):
        sender.put(event(i=i))
    assert time.monotonic() - start < 1.0
    atexit.unregister(sender.flush)


def test_a_full_queue_drops_new_events_without_blocking(monkeypatch):
    monkeypatch.setattr(Exporter, "_ship", lambda self: None)               # a sender that never drains the queue
    sender = Exporter(CLOSED, {})
    for i in range(2005):
        sender.put(event(i=i))
    assert sender.dropped == 5
    atexit.unregister(sender.flush)
