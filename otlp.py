"""Sends events as log records to an OpenTelemetry endpoint (OTLP over HTTP, JSON encoding).

The address and headers come from the standard OpenTelemetry variables in the bot's .env, read through Hermes:
  OTEL_EXPORTER_OTLP_ENDPOINT        base address, e.g. http://127.0.0.1:4318 (/v1/logs is added)
  OTEL_EXPORTER_OTLP_LOGS_ENDPOINT   full address for logs, used as it is
  OTEL_EXPORTER_OTLP_HEADERS         e.g. Authorization=Basic%20abc,x-team=notes
  OTEL_EXPORTER_OTLP_LOGS_HEADERS    used instead of the line above, for logs
"""
import atexit
import json
import logging
import queue
import threading
import time
import urllib.error
import urllib.request
from contextlib import suppress
from datetime import datetime
from urllib.parse import unquote

log = logging.getLogger(__name__)

THREAD_NAME = "hermes-notekeeper-otlp"
_PREFIX = "OTEL_EXPORTER_OTLP_"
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

def target():
    """(address, headers) to send logs to, or None if no http(s) endpoint is set."""
    url = _setting("LOGS_ENDPOINT") or _setting("ENDPOINT").rstrip("/") + "/v1/logs"
    if not url.startswith(("http://", "https://")):
        return None
    return url, _headers(_setting("LOGS_HEADERS") or _setting("HEADERS"))


def _setting(name: str) -> str:
    """One of the variables above, for the bot being served. Raises RuntimeError when Hermes can't tell which bot that is."""
    from agent.secret_scope import get_secret
    return (get_secret(_PREFIX + name) or "").strip()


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


class LateExporter:
    """An Exporter that looks up its address on the first event. Hermes can't always read a bot's .env
    while it loads plugins, but it can once the bot is answering. `serving()` says whether that bot, and
    not another one in the same gateway, is the one Hermes would answer for."""

    def __init__(self, serving=lambda: True):
        self._serving = serving
        self._exporter = None
        self._done = False              # the address was looked up, or close() was called
        self._lock = threading.Lock()

    def put(self, event: dict) -> None:
        if not self._done:
            self._connect()
        if self._exporter:
            self._exporter.put(event)

    def _connect(self) -> None:
        with self._lock:
            if self._done:
                return
            try:
                if not self._serving():
                    return
                found = target()
            except Exception as exc:    # too early: try again on the next event
                log.debug("hermes-notekeeper: can't read the log address yet (%s)", type(exc).__name__)
                return
            if found:
                self._exporter = Exporter(*found)
            else:
                log.warning("hermes-notekeeper: send_logs is on, but there is no address to send to. "
                            "Set %sLOGS_ENDPOINT in the bot's .env.", _PREFIX)
            self._done = True

    def close(self) -> None:
        with self._lock:
            self._done = True
        if self._exporter:
            self._exporter.close()


def _rejected(body: bytes):
    """(records refused, why) from the reply to a request that was accepted at least in part."""
    try:
        partial = json.loads(body)["partialSuccess"]
        return int(partial.get("rejectedLogRecords") or 0), partial.get("errorMessage") or "no reason given"
    except (ValueError, TypeError, KeyError, AttributeError):
        return 0, ""
