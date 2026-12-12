"""Leak check: run the whole demo with known fake secrets and scan every output
(stdout, Python logs, receipts DB, dashboard event stream) for them.

    make leakcheck        # exits 0 when clean, 1 on any leak
"""
from __future__ import annotations

import contextlib
import io
import json
import logging
import sys
import tempfile
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
warnings.filterwarnings("ignore", message=".*httpx.*")

from hallpass.broker import build_in_process  # noqa: E402
from hallpass.ntfy import MockApprover  # noqa: E402
from hallpass.op_client import MockOpClient  # noqa: E402
from hallpass.story import print_event, run_story, story_ok  # noqa: E402

KNOWN = {
    "CARD": "LEAKCHECK-CARD-9999-MISTLETOE",
    "TRACKING": "LEAKCHECK-TRACKING-COMET",
    "STORE_PASSWORD": "fake-store-pw-ho-ho-ho",  # must match the demo store's fake login
}


def main() -> int:
    logs = io.StringIO()
    handler = logging.StreamHandler(logs)
    logging.getLogger().addHandler(handler)
    logging.getLogger().setLevel(logging.DEBUG)
    out = io.StringIO()
    with tempfile.TemporaryDirectory() as d:
        db = Path(d) / "leak.db"
        op = MockOpClient(seed=dict(KNOWN))
        hp = build_in_process(db_path=str(db), approver=MockApprover(buzz_seconds=0), op=op)
        hp.bus.subscribe(print_event)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            results = run_story(hp)
        hp.receipts.close()
        secrets = list(KNOWN.values()) + [op.get_secret(op.source_env_id, "CARD"),
                                          op.items[op.store_item]["totp_seed"]]
        haystacks = {
            "stdout/stderr": out.getvalue(),
            "python logs": logs.getvalue(),
            "receipts db": db.read_bytes().decode("utf-8", "replace"),
            "dashboard events": json.dumps(hp.bus.history),
        }
    leaks = [(where, i) for where, text in haystacks.items() for i, s in enumerate(secrets) if s in text]
    print(f"story ok: {story_ok(results)}")
    for where, text in haystacks.items():
        print(f"  {where:<17} {len(text):>7} bytes scanned  {'LEAK' if any(w == where for w, _ in leaks) else 'clean'}")
    print(f"  {len(secrets)} secret values checked (incl. the rotated card and the TOTP seed)")
    if leaks or not story_ok(results):
        print("LEAKCHECK FAILED")
        return 1
    print("LEAKCHECK PASSED: no secret value appears anywhere.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
