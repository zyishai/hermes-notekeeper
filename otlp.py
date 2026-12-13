"""Sends events as log records to an OpenTelemetry endpoint (OTLP over HTTP, JSON encoding).

The address and headers come from the standard OpenTelemetry variables. Hermes does not export the
bot's .env into the process environment, so they are also read from that file; real environment
variables win.
  OTEL_EXPORTER_OTLP_ENDPOINT        base address, e.g. http://127.0.0.1:4318 (/v1/logs is added)
  OTEL_EXPORTER_OTLP_LOGS_ENDPOINT   full address for logs, used as it is
  OTEL_EXPORTER_OTLP_HEADERS         e.g. Authorization=Basic%20abc,x-team=notes
  OTEL_EXPORTER_OTLP_LOGS_HEADERS    used instead of the line above, for logs
"""
import atexit
import json
import logging
import queue
import re
import threading
import time
import urllib.error
import urllib.request
from contextlib import suppress
from datetime import datetime
from os import environ
from pathlib import Path
from urllib.parse import unquote

log = logging.getLogger(__name__)

THREAD_NAME = "hermes-notekeeper-otlp"
_PREFIX = "OTEL_EXPORTER_OTLP_"
_NAMES = {_PREFIX + name for name in ("ENDPOINT", "LOGS_ENDPOINT", "HEADERS", "LOGS_HEADERS")}
_INFO = 9                               # OpenTelemetry's severity number for INFO
_BATCH = 200
_COLLECT_S = 2.0
_FLUSH_S = 5.0
_TIMEOUT_S = 3


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A followed redirect would turn the POST into a GET, losing the logs and passing the headers on."""

    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirects)


# ---- settings ----------------------------------------------------------------------------------------

def target(env_file=None):
    """(address, headers) to send logs to, or None if no http(s) endpoint is set."""
    env = _variables(env_file)
    base = env.get(_PREFIX + "ENDPOINT", "").rstrip("/")
    url = env.get(_PREFIX + "LOGS_ENDPOINT") or f"{base}/v1/logs"
    if not url.startswith(("http://", "https://")):
        return None
    return url, _headers(env.get(_PREFIX + "LOGS_HEADERS") or env.get(_PREFIX + "HEADERS", ""))


def _variables(env_file) -> dict:
    found = {}
    if env_file:
        with suppress(OSError):
            for raw in Path(env_file).expanduser().read_text(encoding="utf-8-sig", errors="replace").splitlines():
                name, equals, value = raw.strip().removeprefix("export ").partition("=")
                if equals and name.strip() in _NAMES:
                    found[name.strip()] = _env_value(value.strip())
    return found | {name: environ[name] for name in _NAMES if environ.get(name)}


def _env_value(raw: str) -> str:
    """A .env value without its quotes or a trailing comment."""
    if raw[:1] in ("'", '"') and (end := raw.find(raw[0], 1)) != -1:
        return raw[1:end]
    return re.split(r"\s#", raw, maxsplit=1)[0].strip()


def _headers(text: str) -> dict:
    """Headers from `name=value,name=value`, where values may be percent-encoded."""
    pairs = (item.partition("=") for item in text.split(","))
    return {name.strip(): unquote(value.strip()) for name, equals, value in pairs if equals and name.strip()}


# ---- encoding ----------------------------------------------------------------------------------------

def _value(value) -> dict:
    """`value` as an OTLP AnyValue."""
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, dict):
        return {"kvlistValue": {"values": _attributes(value)}}
    if isinstance(value, (list, tuple)):
        return {"arrayValue": {"values": [_value(v) for v in value]}}
    return {"stringValue": str(value).encode("utf-8", errors="replace").decode()}


def _attributes(values: dict) -> list:
    return [{"key": str(k), "value": _value(v)} for k, v in values.items() if v is not None]


def _record(event: dict) -> dict:
    at_ms = round(datetime.fromisoformat(event["_timestamp"]).timestamp() * 1000)
    return {"timeUnixNano": f"{at_ms}000000", "severityNumber": _INFO, "severityText": "INFO",
            "body": _value(event.get("event", "")),
            "attributes": _attributes({k: v for k, v in event.items() if k != "_timestamp"})}


def encode(events) -> bytes:
    """The body of an OTLP logs request. Each event needs an ISO `_timestamp`; its other fields become attributes."""
    return json.dumps({"resourceLogs": [{
        "resource": {"attributes": _attributes({"service.name": "hermes-notekeeper"})},
        "scopeLogs": [{"scope": {"name": "hermes-notekeeper"}, "logRecords": [_record(e) for e in events]}],
    }]}).encode()


# ---- sending -----------------------------------------------------------------------------------------

class Exporter:
    """Sends events from a background thread. When the queue is full or the endpoint is down, events
    are dropped, so the agent never waits."""

    def __init__(self, url: str, headers: dict):
        self.dropped = 0
        self._url = url
        self._headers = {"User-Agent": "hermes-notekeeper", **headers, "Content-Type": "application/json"}
        self._closed = False
        self._warned = False
        self._queue = queue.Queue(maxsize=2000)
        self._send_lock = threading.Lock()
        threading.Thread(target=self._ship, name=THREAD_NAME, daemon=True).start()
        atexit.register(self.flush)

    def put(self, event: dict) -> None:
        if self._closed:
            return
        try:
            self._queue.put_nowait(event)
        except queue.Full:
            self.dropped += 1

    def _send(self, batch) -> None:
        try:
            request = urllib.request.Request(self._url, data=encode(batch), method="POST", headers=self._headers)
            with _OPENER.open(request, timeout=_TIMEOUT_S) as response:
                rejected, reason = _rejected(response.read())
        except Exception as exc:
            # Other errors may quote a header, which can hold a password.
            rejected, reason = len(batch), str(exc) if isinstance(exc, OSError) else type(exc).__name__
        self.dropped += rejected
        if rejected and not self._warned:
            self._warned = True
            log.warning("hermes-notekeeper: the OpenTelemetry endpoint didn't accept the step log (%s); "
                        "it is still written to the local file", reason)

    def _ship(self) -> None:
        running = True
        while running:
            batch = [self._queue.get()]
            with self._send_lock:
                deadline = time.monotonic() + _COLLECT_S
                while batch[-1] is not None and len(batch) < _BATCH and time.monotonic() < deadline:
                    try:
                        batch.append(self._queue.get(timeout=max(deadline - time.monotonic(), 0.01)))
                    except queue.Empty:
                        break
                if batch[-1] is None:                   # close() was called
                    batch.pop()
                    running = False
                if batch:
                    self._send(batch)

    def flush(self) -> None:
        """Send whatever is still queued (runs at exit, so one-shot runs don't lose their last events)."""
        deadline = time.monotonic() + _FLUSH_S
        if not self._send_lock.acquire(timeout=_FLUSH_S):
            return
        try:
            while time.monotonic() < deadline:
                batch = []
                while len(batch) < _BATCH and not self._queue.empty():
                    batch.append(self._queue.get_nowait())
                if not batch:
                    break
                self._send(batch)
        except queue.Empty:
            pass
        finally:
            self._send_lock.release()

    def close(self) -> None:
        """Send what is queued and stop the background thread."""
        if not self._closed:
            self._closed = True
            self.flush()
            with suppress(queue.Full):
                self._queue.put(None, timeout=1)
            atexit.unregister(self.flush)


def _rejected(body: bytes):
    """(records refused, why) from the reply to a request that was accepted at least in part."""
    try:
        partial = json.loads(body)["partialSuccess"]
        return int(partial.get("rejectedLogRecords") or 0), partial.get("errorMessage") or "no reason given"
    except (ValueError, TypeError, KeyError, AttributeError):
        return 0, ""
