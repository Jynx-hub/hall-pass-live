"""Receipts: an append-only SQLite log of every request, with NO secret values.

Only names, pass ids, amounts and outcomes are stored. Field names that smell
like secrets are refused outright, and every value is scrubbed by the Redactor.

CLI:  python -m hallpass.receipts replay [db_path]
"""
from __future__ import annotations

import json
import sqlite3
import sys
import threading
import time
from typing import Any

from . import config
from .redact import Redactor

FORBIDDEN_FIELDS = {"value", "secret", "password", "otp", "code", "token", "card_key", "key_value"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS receipts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  kind TEXT NOT NULL,
  actor TEXT,
  pass_id TEXT,
  detail TEXT NOT NULL
)
"""


class Receipts:
    def __init__(self, path: str | None = None, redactor: Redactor | None = None) -> None:
        self.path = path or config.db_path()
        self.redactor = redactor or Redactor()
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.execute(SCHEMA)
        self._conn.commit()

    def record(self, kind: str, actor: str | None = None, pass_id: str | None = None, **detail: Any) -> int:
        bad = FORBIDDEN_FIELDS & set(detail)
        if bad:
            raise ValueError(f"receipts never store secret-looking fields: {sorted(bad)}")
        payload = json.dumps(self.redactor.scrub(detail), sort_keys=True, default=str)
        self.redactor.assert_clean(payload, "receipts")
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO receipts (ts, kind, actor, pass_id, detail) VALUES (?, ?, ?, ?, ?)",
                (time.time(), kind, actor, pass_id, payload),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def all(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, ts, kind, actor, pass_id, detail FROM receipts ORDER BY id"
            ).fetchall()
        return [
            {"id": r[0], "ts": r[1], "kind": r[2], "actor": r[3], "pass_id": r[4], "detail": json.loads(r[5])}
            for r in rows
        ]

    def replay(self):
        """Yield receipts in the exact order they happened."""
        yield from self.all()

    def close(self) -> None:
        self._conn.close()


def format_receipt(r: dict[str, Any]) -> str:
    who = r["actor"] or "-"
    pid = r["pass_id"] or "-"
    detail = ", ".join(f"{k}={v}" for k, v in r["detail"].items())
    return f"#{r['id']:>3} {r['kind']:<18} actor={who:<14} pass={pid:<14} {detail}"


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] != "replay":
        print("usage: python -m hallpass.receipts replay [db_path]")
        return 2
    rec = Receipts(argv[2] if len(argv) > 2 else None)
    for r in rec.replay():
        print(format_receipt(r))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
