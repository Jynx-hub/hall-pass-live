import pytest

from hallpass.receipts import Receipts
from hallpass.redact import Redactor


def test_replay_in_order(tmp_path):
    r = Receipts(str(tmp_path / "r.db"))
    for i, k in enumerate(["pass_issued", "key_request", "pass_denied", "approval_granted",
                           "pass_revoked", "key_rotated", "purchase"]):
        r.record(k, actor="elf", n=i)
    kinds = [x["kind"] for x in r.replay()]
    assert kinds == ["pass_issued", "key_request", "pass_denied", "approval_granted",
                     "pass_revoked", "key_rotated", "purchase"]
    assert [x["detail"]["n"] for x in r.replay()] == list(range(7))


def test_receipts_refuse_secret_fields_and_values(tmp_path):
    red = Redactor()
    red.add("FAKE-SECRET-123")
    r = Receipts(str(tmp_path / "r.db"), red)
    with pytest.raises(ValueError):
        r.record("x", value="anything")
    r.record("x", msg="leaking FAKE-SECRET-123 here")
    assert "FAKE-SECRET-123" not in str(r.all())
