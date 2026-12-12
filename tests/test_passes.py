import pytest

from hallpass.op_client import MockOpClient
from hallpass.passes import KeyNotOnPass, PassInactive, PassManager, SubsetViolation


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def mgr():
    clock = Clock()
    return PassManager(MockOpClient(), clock=clock), clock


def test_sub_pass_must_be_subset_of_keys():
    m, _ = mgr()
    root = m.issue_root("chief elf", {"CARD", "STORE_LOGIN"}, {"CARD": 5000})
    with pytest.raises(SubsetViolation):
        m.issue_sub(root.pass_id, "delivery elf", {"TRACKING"})


def test_sub_pass_limit_cannot_exceed_parent_and_inherits():
    m, _ = mgr()
    root = m.issue_root("chief elf", {"CARD", "STORE_LOGIN"}, {"CARD": 5000})
    with pytest.raises(SubsetViolation):
        m.issue_sub(root.pass_id, "gift elf", {"CARD"}, {"CARD": 9000})
    child = m.issue_sub(root.pass_id, "gift elf", {"CARD"})
    assert child.limits == {"CARD": 5000}


def test_pass_env_holds_only_its_keys():
    m, _ = mgr()
    root = m.issue_root("chief elf", {"CARD", "STORE_LOGIN", "TRACKING"}, {})
    d = m.issue_sub(root.pass_id, "delivery elf", {"TRACKING"})
    assert m.op.list_secrets(d.env_id) == ["TRACKING"]
    with pytest.raises(KeyNotOnPass):
        m.read_secret(d.pass_id, "CARD")


def test_cascade_revoke_deletes_environments():
    m, _ = mgr()
    root = m.issue_root("chief elf", {"CARD", "STORE_LOGIN", "TRACKING"}, {})
    g = m.issue_sub(root.pass_id, "gift elf", {"CARD"})
    h = m.issue_sub(g.pass_id, "helper elf", {"CARD"})
    d = m.issue_sub(root.pass_id, "delivery elf", {"TRACKING"})
    revoked = m.revoke(root.pass_id)
    assert set(revoked) == {root.pass_id, g.pass_id, h.pass_id, d.pass_id}
    for p in (root, g, h, d):
        assert p.status == "revoked"
        assert p.env_id not in m.op.envs
    with pytest.raises(PassInactive):
        m.issue_sub(root.pass_id, "x elf", {"CARD"})


def test_expiry_and_child_cannot_outlive_parent():
    m, clock = mgr()
    root = m.issue_root("chief elf", {"CARD"}, {}, ttl=60)
    child = m.issue_sub(root.pass_id, "gift elf", {"CARD"}, ttl=600)
    assert child.expires_at == root.expires_at
    clock.t += 61
    with pytest.raises(PassInactive):
        m.read_secret(child.pass_id, "CARD")
    assert root.status == child.status == "expired"
    assert root.env_id not in m.op.envs


def test_mock_op_never_puts_values_on_argv():
    m, _ = mgr()
    m.issue_root("chief elf", {"CARD", "STORE_LOGIN", "TRACKING"}, {})
    flat = " ".join(" ".join(c) for c in m.op.calls)
    for v in m.op.envs[m.op.source_env_id]["secrets"].values():
        assert v not in flat


def test_real_op_client_sends_values_on_stdin(monkeypatch):
    import subprocess

    from hallpass.op_client import RealOpClient

    seen = []

    def fake_run(argv, input=None, capture_output=None, text=None):
        seen.append((argv, input))
        return subprocess.CompletedProcess(argv, 0, stdout='{"id":"env_x","value":"v"}', stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    c = RealOpClient("env_src", "item_store")
    c.create_secret("env_x", "CARD", "SUPER-SECRET-VALUE")
    c.edit_secret("env_x", "CARD", "ROTATED-SECRET-VALUE")
    for argv, stdin in seen:
        assert "SUPER-SECRET-VALUE" not in " ".join(argv)
        assert "ROTATED-SECRET-VALUE" not in " ".join(argv)
    assert "SUPER-SECRET-VALUE" in seen[0][1]
    assert seen[0][0][:5] == ["op", "environment", "secret", "create", "CARD"]
    assert "-" in seen[0][0] and "--environment" in seen[0][0]
