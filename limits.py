"""A limit on moves, deletes and emptying edits, counted over the last 24 hours."""
import json
import math
import os
import threading
import time
from contextlib import suppress
from pathlib import Path

_DAY = 24 * 3600


class LimitReached(Exception):
    def __init__(self, limit: int, hours: int):
        super().__init__(f"{limit} notes were already moved, deleted or emptied in the last 24 hours, which is the "
                         f"limit. Moving, deleting and emptying notes is allowed again within {hours} "
                         f"hour{'s' if hours > 1 else ''}.")


class DailyLimit:
    """The times of recent destructive changes, kept in a file so restarts and other processes of the
    same bot share one limit. Callers hold the vault's git lock while they reserve."""

    def __init__(self, file):
        self._file = Path(file)
        self._lock = threading.Lock()

    def reserve(self, limit: int) -> float:
        """Count one change now and return its time; raises LimitReached if there is no room."""
        with self._lock:
            now = time.time()
            times = self._recent(now)
            if limit and len(times) >= limit:
                wait = min(times[-limit] + _DAY - now, _DAY)
                raise LimitReached(limit, math.ceil(wait / 3600))
            self._save([*times, now])
            return now

    def release(self, reserved: float) -> None:
        """Give back a reservation whose change was not saved."""
        with self._lock, suppress(OSError):
            times = self._recent(time.time())
            if reserved in times:
                times.remove(reserved)
                self._save(times)

    def _recent(self, now: float) -> list:
        try:
            data = json.loads(self._file.read_text(encoding="utf-8"))
            return sorted(float(t) for t in data if float(t) > now - _DAY) if isinstance(data, list) else []
        except (OSError, ValueError, TypeError):
            return []

    def _save(self, times: list) -> None:
        self._file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._file.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(times), encoding="utf-8")
        os.replace(tmp, self._file)
