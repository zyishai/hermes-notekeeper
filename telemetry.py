"""The step log: a local JSONL file and, if an exporter is given, a copy sent to it."""
import json
import logging
import os
import re
import threading
from datetime import UTC, datetime
from pathlib import Path

log = logging.getLogger(__name__)

_MAX_LOG_BYTES = 20 * 1024 * 1024


class Telemetry:
    def __init__(self, log_path: Path, profile: str, exporter=None):
        self.log_path = Path(log_path)
        self.profile = profile
        self.exporter = exporter
        self._warned = False
        self._lock = threading.Lock()

    def emit(self, event: dict) -> None:
        """Never raises, never blocks on the network."""
        try:
            event = {"_timestamp": datetime.now(UTC).isoformat(timespec="milliseconds"),
                     "profile": self.profile, "source": "hermes-notekeeper", **event}
            self._write(json.dumps(event, ensure_ascii=False, default=str))
        except Exception as exc:
            if not self._warned:
                self._warned = True
                log.warning("hermes-notekeeper: can't write to %s (%s)", self.log_path, type(exc).__name__)
        if self.exporter:
            self.exporter.put(event)

    def _write(self, line: str) -> None:
        with self._lock:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            if self.log_path.exists() and self.log_path.stat().st_size > _MAX_LOG_BYTES:
                self.log_path.replace(self.log_path.with_name(self.log_path.name + ".1"))
            fd = os.open(self.log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8", errors="replace") as fh:
                fh.write(line + "\n")

    def close(self) -> None:
        """Send what is still queued (the plugin is being unloaded)."""
        if self.exporter:
            self.exporter.close()


SECRET_PARTS = ("token", "secret", "password", "passwd", "passphrase", "apikey", "authorization", "cookie", "credential")
SECRET_WORDS = {"key", "auth", "pwd", "pass", "pin", "otp", "bearer"}   # whole words, so keywords and author stay readable
_PLAIN_NAMES = {"maxtokens", "sortkey"}
_REDACT_CHARS = 4000                    # enough for any log line, and keeps redacting a huge argument fast


def _secret_key(name) -> bool:
    """True if an argument name looks secret: api_key, sshkey, githubtoken, but not keywords or author."""
    text = str(name)
    low = text.lower()
    if re.sub(r"[^a-z]", "", low) in _PLAIN_NAMES:
        return False
    if any(part in low for part in SECRET_PARTS) or low.rstrip("s").endswith("key"):
        return True
    words = re.findall(r"[a-z0-9]+", re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", text).lower())
    return any(w in SECRET_WORDS or w.rstrip("s") in SECRET_WORDS for w in words)


def _hide_secrets(value):
    if isinstance(value, dict):
        return {k: "[redacted]" if _secret_key(k) else _hide_secrets(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_hide_secrets(v) for v in value]
    return value


def summarize_args(args, redact, limit: int = 300) -> str:
    """Tool arguments as short, redacted JSON for logs. Only their size if redacting fails."""
    try:
        text = json.dumps(_hide_secrets(args), ensure_ascii=False, default=str)
    except Exception:
        text = str(args)
    try:
        short = redact(text[:_REDACT_CHARS])
    except Exception:
        return f"[{len(text)} chars]"
    return short if len(short) <= limit and len(text) <= _REDACT_CHARS else short[:limit] + "…"
