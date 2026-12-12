"""LEAK CHECK: run the whole story with known fake secrets and prove none of them
shows up in stdout, logs, the receipts DB, or the dashboard event stream."""
import json
import logging

from hallpass.broker import build_in_process
from hallpass.ntfy import MockApprover
from hallpass.op_client import MockOpClient
from hallpass.story import print_event, run_story, story_ok

KNOWN = {
    "CARD": "LEAKTEST-CARD-5555-ELFSHELF",
    "TRACKING": "LEAKTEST-TRACKING-RUDOLPH",
    "STORE_PASSWORD": "fake-store-pw-ho-ho-ho",  # must match the demo store
}


def test_full_demo_leaks_nothing(tmp_path, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    op = MockOpClient(seed=dict(KNOWN))
    db = tmp_path / "leak.db"
    hp = build_in_process(db_path=str(db), approver=MockApprover(buzz_seconds=0), op=op)
    hp.bus.subscribe(print_event)
    results = run_story(hp)
    assert story_ok(results)
    rotated = op.get_secret(op.source_env_id, "CARD")
    secrets = list(KNOWN.values()) + [rotated, op.items[op.store_item]["totp_seed"]]
    hp.receipts.close()

    out = capsys.readouterr()
    haystacks = {
        "stdout": out.out + out.err,
        "logs": caplog.text,
        "receipts_db": db.read_bytes().decode("utf-8", "replace"),
        "events": json.dumps(hp.bus.history),
    }
    for where, text in haystacks.items():
        for s in secrets:
            assert s not in text, f"secret leaked into {where}"
