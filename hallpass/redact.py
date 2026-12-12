"""Defense in depth: every secret value Hall Pass touches is registered here,
and anything leaving the broker (events, receipts, model messages, tool
results) is scrubbed against it."""
from __future__ import annotations

import json
import threading
from typing import Any

MASK = "[REDACTED]"


class SecretLeak(RuntimeError):
    pass


class Redactor:
    def __init__(self) -> None:
        self._values: set[str] = set()
        self._lock = threading.Lock()

    def add(self, value: str | None) -> None:
        if value and len(value) >= 4:
            with self._lock:
                self._values.add(value)

    def contains(self, obj: Any) -> bool:
        text = obj if isinstance(obj, str) else json.dumps(obj, default=str)
        with self._lock:
            return any(v in text for v in self._values)

    def scrub(self, obj: Any) -> Any:
        if isinstance(obj, str):
            with self._lock:
                vals = sorted(self._values, key=len, reverse=True)
            for v in vals:
                if v in obj:
                    obj = obj.replace(v, MASK)
            return obj
        if isinstance(obj, dict):
            return {k: self.scrub(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [self.scrub(v) for v in obj]
        return obj

    def assert_clean(self, obj: Any, where: str) -> None:
        if self.contains(obj):
            raise SecretLeak(f"secret value would leak into {where}")
