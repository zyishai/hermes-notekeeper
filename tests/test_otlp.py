"""Sending the step log to an OpenTelemetry endpoint."""
import atexit
import threading
import time

import pytest

from hermes_notekeeper import otlp
from hermes_notekeeper.otlp import Exporter, target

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

def test_nothing_is_sent_without_an_endpoint(tmp_path):
    assert target() is None and target(tmp_path / "missing.env") is None and target(tmp_path) is None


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


def test_settings_from_the_env_file(tmp_path):
    env = tmp_path / ".env"
    env.write_bytes("\ufeffexport OTEL_EXPORTER_OTLP_ENDPOINT = 'http://c # d' # ours\n# comment\n\nnot a pair\n"
                    "OPENAI_API_KEY=sk-not-ours\nOTEL_EXPORTER_OTLP_HEADERS=a=b#1   # mine\n".encode())
    assert target(env) == ("http://c # d/v1/logs", {"a": "b#1"})


def test_the_environment_wins_over_the_file_and_empty_values_do_not(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("OTEL_EXPORTER_OTLP_ENDPOINT=http://from-file\nOTEL_EXPORTER_OTLP_HEADERS=a=file\n")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://from-env")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "")
    assert target(env) == ("http://from-env/v1/logs", {"a": "file"})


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
