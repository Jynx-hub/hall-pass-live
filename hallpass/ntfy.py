"""Phone approvals. Owned by feat/ntfy-approvals.

Flow: Hall Pass posts to NTFY_TOPIC with two action buttons. Each button POSTs
"approve:<req_id>" / "deny:<req_id>" to NTFY_REPLY_TOPIC, which Hall Pass polls.
The dashboard's Approve/Deny buttons resolve the same ApprovalBook as a fallback.
MockApprover (mock mode) auto-approves after a short simulated buzz.

Messages never contain secrets: just who, what, how much, and the request id.
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Callable, Protocol

from . import config


class ApprovalBook:
    """Pending approvals, resolvable from any channel (phone, dashboard, mock)."""

    def __init__(self) -> None:
        self._pending: dict[str, dict] = {}
        self._events: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    def open(self, req_id: str, info: dict) -> None:
        with self._lock:
            self._pending[req_id] = {"req_id": req_id, "decision": None, **info}
            self._events[req_id] = threading.Event()

    def resolve(self, req_id: str, decision: str, via: str) -> bool:
        if decision not in ("approve", "deny"):
            return False
        with self._lock:
            p = self._pending.get(req_id)
            if not p or p["decision"]:
                return False
            p["decision"], p["via"] = decision, via
            self._events[req_id].set()
        return True

    def wait(self, req_id: str, timeout: float) -> dict | None:
        ev = self._events.get(req_id)
        if ev and ev.wait(timeout):
            return self._pending[req_id]
        return None

    def get(self, req_id: str) -> dict | None:
        return self._pending.get(req_id)

    def pending(self) -> list[dict]:
        with self._lock:
            return [dict(p) for p in self._pending.values() if not p["decision"]]


class Approver(Protocol):
    def request(self, req_id: str, title: str, message: str) -> None: ...
    def wait(self, req_id: str, book: ApprovalBook, timeout: float) -> dict | None: ...


class MockApprover:
    """Simulated phone: buzz, then auto-approve (dashboard buttons can beat it)."""

    def __init__(self, buzz_seconds: float = 1.5, decision: str = "approve") -> None:
        self.buzz_seconds = buzz_seconds
        self.decision = decision
        self.sent: list[dict] = []

    def request(self, req_id: str, title: str, message: str) -> None:
        self.sent.append({"req_id": req_id, "title": title, "message": message})

    def wait(self, req_id: str, book: ApprovalBook, timeout: float) -> dict | None:
        got = book.wait(req_id, self.buzz_seconds)
        if got:
            return got
        book.resolve(req_id, self.decision, via="mock-phone")
        return book.get(req_id)


class NtfyApprover:
    def __init__(self, server: str | None = None, topic: str | None = None, reply_topic: str | None = None,
                 http_post: Callable | None = None, http_get: Callable | None = None) -> None:
        import httpx

        self.server = (server or config.ntfy_server()).rstrip("/")
        self.topic = topic or os.environ["NTFY_TOPIC"]
        self.reply_topic = reply_topic or os.environ["NTFY_REPLY_TOPIC"]
        self._post = http_post or httpx.post
        self._get = http_get or httpx.get
        self._since: dict[str, int] = {}

    def actions_header(self, req_id: str) -> str:
        url = f"{self.server}/{self.reply_topic}"
        return (f"http, Approve, {url}, method=POST, body=approve:{req_id}, clear=true; "
                f"http, Deny, {url}, method=POST, body=deny:{req_id}, clear=true")

    def request(self, req_id: str, title: str, message: str) -> None:
        self._since[req_id] = int(time.time()) - 1
        self._post(f"{self.server}/{self.topic}", content=message.encode(),
                   headers={"Title": title, "Priority": "high", "Tags": "santa,lock",
                            "Actions": self.actions_header(req_id)}, timeout=10)

    @staticmethod
    def parse_reply(body: str, req_id: str) -> str | None:
        body = (body or "").strip()
        for decision in ("approve", "deny"):
            if body == f"{decision}:{req_id}":
                return decision
        return None

    def _poll_once(self, req_id: str) -> str | None:
        r = self._get(f"{self.server}/{self.reply_topic}/json",
                      params={"poll": "1", "since": str(self._since.get(req_id, 0))}, timeout=10)
        for line in r.text.splitlines():
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("event") == "message":
                d = self.parse_reply(msg.get("message", ""), req_id)
                if d:
                    return d
        return None

    def wait(self, req_id: str, book: ApprovalBook, timeout: float) -> dict | None:
        # TODO(feat/ntfy-approvals): switch to the /json stream endpoint for instant replies.
        deadline = time.time() + timeout
        while time.time() < deadline:
            got = book.wait(req_id, 2.0)  # dashboard fallback
            if got:
                return got
            try:
                d = self._poll_once(req_id)
            except Exception:
                d = None
            if d:
                book.resolve(req_id, d, via="phone")
                return book.get(req_id)
        return None


def get_approver() -> Approver:
    if config.is_real() and os.environ.get("NTFY_TOPIC") and os.environ.get("NTFY_REPLY_TOPIC"):
        return NtfyApprover()
    return MockApprover()
