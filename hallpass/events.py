"""Event bus consumed by both the CLI printer and the dashboard (polling).

Event shape: {"seq": int, "ts": float, "type": str, ...data}
Types: act, card, log, tree, approval_pending, approval_resolved, purchase,
grinch, grinch_view, receipt_replay, story_done.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

from .redact import Redactor


class EventBus:
    def __init__(self, redactor: Redactor | None = None) -> None:
        self.redactor = redactor or Redactor()
        self.history: list[dict[str, Any]] = []
        self._subs: list[Callable[[dict[str, Any]], None]] = []
        self._lock = threading.Lock()

    def subscribe(self, fn: Callable[[dict[str, Any]], None]) -> None:
        self._subs.append(fn)

    def emit(self, type_: str, **data: Any) -> dict[str, Any]:
        with self._lock:
            ev = {"seq": len(self.history) + 1, "ts": time.time(), "type": type_}
            ev.update(self.redactor.scrub(data))
            self.history.append(ev)
        for fn in list(self._subs):
            fn(ev)
        return ev

    def since(self, seq: int) -> list[dict[str, Any]]:
        with self._lock:
            return [e for e in self.history if e["seq"] > seq]
