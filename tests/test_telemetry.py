"""The step log: the local file, the copy handed to the exporter, and what is redacted."""
import json
import threading

import pytest

from helpers import TOKEN
from hermes_notekeeper import telemetry
from hermes_notekeeper.telemetry import Telemetry, summarize_args


def lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# ---- the local JSONL file ----------------------------------------------------------------------------

def test_emit_appends_one_json_line_with_the_standard_fields(tmp_path):
    log = tmp_path / "deep" / "logs" / "hermes-notekeeper.jsonl"
    tel = Telemetry(log, "scout")
    tel.emit({"event": "recall", "hits": 2, "path": "한국어/메모.md"})
    tel.emit({"event": "tool", "when": object(), "source": "overridden"})
    first, second = lines(log)
    assert first == {"_timestamp": first["_timestamp"], "profile": "scout", "source": "hermes-notekeeper",
                     "event": "recall", "hits": 2, "path": "한국어/메모.md"}
    assert first["_timestamp"].endswith("+00:00") and len(first["_timestamp"]) == len("2026-01-01T00:00:00.000+00:00")
    assert "한국어" in log.read_text(encoding="utf-8")                       # written as text, not \u escapes
    assert second["when"].startswith("<object object at") and second["source"] == "overridden"


def test_log_rotates_once_it_is_too_big(tmp_path, monkeypatch):
    monkeypatch.setattr(telemetry, "_MAX_LOG_BYTES", 200)
    log, old = tmp_path / "hermes-notekeeper.jsonl", tmp_path / "hermes-notekeeper.jsonl.1"
    tel = Telemetry(log, "scout")
    log.write_text('{"i": "small"}\n')
    tel.emit({"i": 1})
    assert [e["i"] for e in lines(log)] == ["small", 1] and not old.exists()      # under the limit: appended
    log.write_text('{"i": "big", "pad": "' + "x" * 300 + '"}\n')
    tel.emit({"i": 2})
    assert [e["i"] for e in lines(old)] == ["big"] and [e["i"] for e in lines(log)] == [2]
    log.write_text('{"i": "bigger", "pad": "' + "x" * 300 + '"}\n')
    tel.emit({"i": 3})
    assert [e["i"] for e in lines(old)] == ["bigger"]                             # one generation is kept
    assert sorted(p.name for p in tmp_path.iterdir()) == ["hermes-notekeeper.jsonl", "hermes-notekeeper.jsonl.1"]


def test_rotation_keeps_a_custom_file_name_recognisable(tmp_path, monkeypatch):
    monkeypatch.setattr(telemetry, "_MAX_LOG_BYTES", 10)
    log = tmp_path / "steps.log"
    log.write_text("x" * 50 + "\n")
    Telemetry(log, "scout").emit({"i": 1})
    assert sorted(p.name for p in tmp_path.iterdir()) == ["steps.log", "steps.log.1"]


@pytest.mark.parametrize("event", [None, "text", {"event": "x", 1: 2, ("a", "b"): 3}, {"n": float("nan")}])
def test_emit_never_raises_on_odd_events(tmp_path, event):
    Telemetry(tmp_path / "log.jsonl", "scout").emit(event)


def test_emit_never_raises_when_the_log_cannot_be_written(tmp_path):
    (tmp_path / "file").write_text("x")
    Telemetry(tmp_path / "file" / "sub" / "log.jsonl", "scout").emit({"event": "x"})   # parent is a file
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        Telemetry(locked / "log.jsonl", "scout").emit({"event": "x"})
    finally:
        locked.chmod(0o700)
    assert list(locked.iterdir()) == []


def test_concurrent_emits_do_not_interleave_lines(tmp_path):
    log = tmp_path / "log.jsonl"
    tel = Telemetry(log, "scout")
    threads = [threading.Thread(target=lambda n=n: [tel.emit({"n": n, "i": i, "pad": "x" * 500}) for i in range(50)])
               for n in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(lines(log)) == 400


def test_the_log_is_readable_by_its_owner_only(tmp_path):
    log = tmp_path / "log.jsonl"
    Telemetry(log, "scout").emit({"i": 1})
    assert log.stat().st_mode & 0o777 == 0o600


def test_a_log_that_cannot_be_written_is_reported_once(tmp_path, caplog):
    (tmp_path / "file").write_text("x")
    tel = Telemetry(tmp_path / "file" / "log.jsonl", "scout")
    tel.emit({"i": 1})
    tel.emit({"i": 2})
    assert caplog.text.count("can't write to") == 1


# ---- the copy that is sent ------------------------------------------------------------------------------

class _Exporter:
    def __init__(self):
        self.events, self.closed = [], False

    def put(self, event):
        self.events.append(event)

    def close(self):
        self.closed = True


def test_the_exporter_gets_what_the_log_gets(tmp_path):
    log, exporter = tmp_path / "log.jsonl", _Exporter()
    tel = Telemetry(log, "scout", exporter)
    tel.emit({"event": "recall", "hits": 2})
    tel.close()
    assert exporter.events == lines(log) and exporter.closed


def test_events_are_sent_even_if_the_local_log_fails(tmp_path):
    (tmp_path / "file").write_text("x")
    exporter = _Exporter()
    Telemetry(tmp_path / "file" / "log.jsonl", "scout", exporter).emit({"i": 1})
    assert exporter.events[0]["i"] == 1 and exporter.events[0]["_timestamp"]


def test_close_without_an_exporter_is_fine(tmp_path):
    Telemetry(tmp_path / "log.jsonl", "scout").close()


# ---- summarize_args ----------------------------------------------------------------------------------------

def test_summarize_args_redacts_by_name_then_by_content_then_cuts():
    def redact(text):
        return text.replace(TOKEN, "[REDACTED]")

    out = summarize_args({"command": f"curl -H 'authorization: {TOKEN}'", "password": "hunter2", "query": "한국어"}, redact)
    assert out == '{"command": "curl -H \'authorization: [REDACTED]\'", "password": "[redacted]", "query": "한국어"}'
    long = summarize_args({"text": "x" * 500}, redact)
    assert len(long) == 301 and long.endswith("…")
    assert summarize_args({"text": "x" * 288}, redact) == json.dumps({"text": "x" * 288})   # exactly 300: not cut


@pytest.mark.parametrize("args, expected", [
    (None, "null"), ("plain text", '"plain text"'), ([1, "a"], '[1, "a"]'), ({"k": object}, '{"k": "<class \'object\'>"}'),
    ({1: "a"}, '{"1": "a"}'),
])
def test_summarize_args_accepts_anything(args, expected):
    assert summarize_args(args, lambda s: s) == expected


@pytest.mark.parametrize("name, secret", [
    ("api_key", True), ("apiKey", True), ("API-KEY", True), ("keys", True), ("ssh_keys", True), ("auth", True),
    ("basicAuth", True), ("Authorization", True), ("session_cookie", True), ("credentials", True), ("passwd", True),
    ("secret_note", True), ("tokens_used", True), ("pwd", True), ("passphrase", True), ("otp", True), ("sshkey", True),
    ("max_tokens", False), ("compass", False), ("opinion", False),
    ("keywords", False), ("author", False), ("authors", False), ("path", False), ("query", False),
    ("keyboard", False), ("summary", False),
])
def test_which_argument_names_count_as_secret(name, secret):
    assert telemetry._secret_key(name) is secret


def test_nested_secret_names_are_redacted():
    out = summarize_args({"config": {"api_key": "plain-looking-value", "name": "x"}}, lambda s: s)
    assert "plain-looking-value" not in out


def test_a_huge_argument_is_cut_before_redacting():
    seen = []
    summarize_args({"text": "x" * 1_000_000}, lambda s: seen.append(len(s)) or s)
    assert seen == [telemetry._REDACT_CHARS]


def test_only_the_size_is_logged_when_redacting_fails():
    assert summarize_args({"text": "diary"}, lambda s: 1 / 0) == "[17 chars]"
