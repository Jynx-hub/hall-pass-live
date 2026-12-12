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

    def fake_run(argv, input=None, **kw):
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


# ---------------- op 2.43.0 syntax + defensive parsing ----------------
import json  # noqa: E402
import subprocess  # noqa: E402

from hallpass.op_client import (  # noqa: E402
    OpError, RealOpClient, parse_dotenv, parse_env_id, parse_env_list, parse_secret_names, parse_secret_value)


class FakeOp:
    """Stands in for subprocess.run; replies per subcommand, records argv + stdin."""

    def __init__(self, replies=None, rc=0):
        self.replies = replies or {}
        self.rc = rc
        self.seen = []

    def __call__(self, argv, input=None, **kw):
        self.seen.append((argv, input))
        key = " ".join(a for a in argv[1:5] if not a.startswith("-"))
        out = next((v for k, v in self.replies.items() if key.startswith(k)), "")
        if callable(out):
            out = out(argv)
        return subprocess.CompletedProcess(argv, self.rc, stdout=out, stderr="stderr with FAKE-LEAKY-VALUE")


@pytest.mark.parametrize("out", [
    '{"id": "abc123", "name": "x"}',
    '{"ID": "abc123", "Name": "x", "ContentVersion": 1}',
    '{"Id": "abc123"}',
    '[{"id": "abc123"}]',
    '{"environment": {"id": "abc123", "name": "x"}}',
    '{"environment_id": "abc123"}',
])
def test_parse_env_id_shapes(out):
    assert parse_env_id(out) == "abc123"


@pytest.mark.parametrize("out", ['{"name": "FAKE-ECHO"}', "FAKE-ECHO not json", "", "[]"])
def test_parse_env_id_fails_without_echoing(out):
    with pytest.raises(OpError) as e:
        parse_env_id(out)
    assert "FAKE-ECHO" not in str(e.value)


@pytest.mark.parametrize("out,want", [
    ('{"name": "CARD", "value": "v1", "concealed": true}', "v1"),
    ('{"Name": "CARD", "Value": "v1"}', "v1"),
    ('[{"name": "CARD", "value": "v1"}]', "v1"),
    ('{"secret": {"name": "CARD", "value": "v1"}}', "v1"),
    ('{"name": "CARD", "concealed": true}', None),
])
def test_parse_secret_value_shapes(out, want):
    assert parse_secret_value(out) == want


def test_parse_dotenv():
    assert parse_dotenv('CARD=v1\nexport TRACKING="v 2"\n# c\nX=\'q\'\n') == {"CARD": "v1", "TRACKING": "v 2", "X": "q"}


@pytest.mark.parametrize("out", [
    '[{"name": "TRACKING", "value": ""}, {"name": "CARD"}]',
    '[{"Name": "TRACKING"}, {"Name": "CARD"}]',
    '["TRACKING", "CARD"]',
    '{"secrets": [{"name": "TRACKING"}, {"name": "CARD"}]}',
    '{"CARD": "", "TRACKING": ""}',
])
def test_parse_secret_names_shapes(out):
    assert parse_secret_names(out) == ["CARD", "TRACKING"]


def test_parse_secret_names_empty():
    assert parse_secret_names("") == [] and parse_secret_names("[]") == []


def test_parse_env_list_shapes():
    for out in ('[{"id": "a", "name": "A"}, {"ID": "b", "Name": "B"}]',
                '{"environments": [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}]}'):
        assert [e["id"] for e in parse_env_list(out)] == ["a", "b"]
    assert parse_env_list("") == []


def test_real_op_client_argv_matches_op_2_43(monkeypatch):
    fake = FakeOp({"environment create": '{"id": "env_new"}',
                   "environment secret get": '{"name": "CARD", "value": "FAKE-V"}',
                   "environment secret list": '[{"name": "CARD"}]',
                   "environment list": '[{"id": "env_new", "name": "hallpass-x"}]',
                   "item get": "123456\n"})
    monkeypatch.setattr(subprocess, "run", fake)
    c = RealOpClient("env_src", "North Pole Store", vault="Hall Pass Demo")
    assert c.create_environment("hallpass-x") == "env_new"
    c.create_secret("env_new", "CARD", "FAKE-V")
    c.edit_secret("env_new", "CARD", "FAKE-V2")
    assert c.get_secret("env_new", "CARD") == "FAKE-V"
    assert c.list_secrets("env_new") == ["CARD"]
    assert c.list_environments() == [{"id": "env_new", "name": "hallpass-x"}]
    c.delete_secret("env_new", "CARD")
    c.delete_environment("env_new")
    assert c.get_otp("North Pole Store") == "123456"
    argvs = [a for a, _ in fake.seen]
    stdins = [json.loads(i) if i else None for _, i in fake.seen]
    assert argvs[0] == ["op", "environment", "create", "-", "--format=json"] and stdins[0] == {"name": "hallpass-x"}
    assert argvs[1][:7] == ["op", "environment", "secret", "create", "CARD", "-", "--environment"]
    assert stdins[1] == {"value": "FAKE-V"}  # concealed is the CLI default; no extra JSON fields
    assert argvs[2][:6] == ["op", "environment", "secret", "edit", "CARD", "-"] and stdins[2] == {"value": "FAKE-V2"}
    assert "--reveal" in argvs[3] and "--format=json" in argvs[3]
    assert argvs[4] == ["op", "environment", "secret", "list", "env_new", "--format=json"]  # no --reveal
    assert argvs[6] == ["op", "environment", "secret", "delete", "CARD", "--environment", "env_new"]
    assert argvs[7] == ["op", "environment", "delete", "-"] and stdins[7] == {"id": "env_new"}
    assert argvs[8] == ["op", "item", "get", "North Pole Store", "--otp", "--vault", "Hall Pass Demo"]
    for argv in argvs:
        assert "--value" not in argv and not any("FAKE-V" in a for a in argv)


def test_real_get_secret_falls_back_to_dotenv(monkeypatch):
    fake = FakeOp({"environment secret get": lambda argv: "CARD=FAKE-DOT\n" if "--format=dotenv" in argv
                   else '{"name": "CARD"}'})
    monkeypatch.setattr(subprocess, "run", fake)
    assert RealOpClient("s", "i").get_secret("env", "CARD") == "FAKE-DOT"


def test_real_op_errors_never_echo_output(monkeypatch):
    monkeypatch.setattr(subprocess, "run", FakeOp({"environment secret get": '{"value": "FAKE-LEAKY-VALUE"}'}, rc=1))
    with pytest.raises(OpError) as e:
        RealOpClient("s", "i").get_secret("env", "CARD")
    assert "FAKE-LEAKY-VALUE" not in str(e.value) and "exit 1" in str(e.value)


def test_get_op_client_real_needs_ids(monkeypatch):
    from hallpass.op_client import get_op_client

    monkeypatch.setenv("HALLPASS_MODE", "real")
    monkeypatch.delenv("HALLPASS_OP_VAULT", raising=False)
    with pytest.raises(OpError):
        get_op_client()
    monkeypatch.setenv("HALLPASS_OP_VAULT", "env_src")
    monkeypatch.setenv("HALLPASS_STORE_ITEM", "North Pole Store")
    monkeypatch.setenv("OP_VAULT", "Elsewhere")
    c = get_op_client()
    assert isinstance(c, RealOpClient) and c.vault == "Elsewhere" and c.source_env_id == "env_src"


# ---------------- subset + cascade against MockOpClient ----------------
def test_grandchild_is_subset_of_child_not_just_root():
    m, _ = mgr()
    root = m.issue_root("chief elf", {"CARD", "STORE_LOGIN", "TRACKING"}, {"CARD": 20000})
    gift = m.issue_sub(root.pass_id, "gift elf", {"CARD", "STORE_LOGIN"}, {"CARD": 5000})
    with pytest.raises(SubsetViolation):
        m.issue_sub(gift.pass_id, "helper elf", {"TRACKING"})  # root has it, the child doesn't
    with pytest.raises(SubsetViolation):
        m.issue_sub(gift.pass_id, "helper elf", {"CARD"}, {"CARD": 6000})
    n_envs = len(m.op.envs)
    with pytest.raises(SubsetViolation):
        m.issue_sub(gift.pass_id, "helper elf", {"CARD", "STORE_LOGIN", "TRACKING"})
    assert len(m.op.envs) == n_envs  # a denied sub-pass never touches 1Password


def test_cascade_deletes_children_environments_before_parent():
    m, _ = mgr()
    root = m.issue_root("chief elf", {"CARD", "STORE_LOGIN", "TRACKING"}, {})
    g = m.issue_sub(root.pass_id, "gift elf", {"CARD"})
    h = m.issue_sub(g.pass_id, "helper elf", {"CARD"})
    d = m.issue_sub(root.pass_id, "delivery elf", {"TRACKING"})
    m.op.calls.clear()
    m.revoke(root.pass_id)
    deleted = [c[2] for c in m.op.calls if c[:2] == ["environment", "delete"]]
    assert deleted.index(h.env_id) < deleted.index(g.env_id) < deleted.index(root.env_id)
    assert deleted.index(d.env_id) < deleted.index(root.env_id)
    assert sorted(deleted) == sorted({root.env_id, g.env_id, h.env_id, d.env_id})
    assert set(m.op.envs) == {m.op.source_env_id}


def test_revoking_child_leaves_parent_and_sibling():
    m, _ = mgr()
    root = m.issue_root("chief elf", {"CARD", "TRACKING"}, {})
    g = m.issue_sub(root.pass_id, "gift elf", {"CARD"})
    d = m.issue_sub(root.pass_id, "delivery elf", {"TRACKING"})
    assert m.revoke(g.pass_id) == [g.pass_id]
    assert root.status == d.status == "active" and root.env_id in m.op.envs


def test_failed_secret_copy_deletes_half_built_environment():
    m, _ = mgr()
    del m.op.envs[m.op.source_env_id]["secrets"]["TRACKING"]
    before = set(m.op.envs)
    with pytest.raises(OpError):
        m.issue_root("chief elf", {"CARD", "TRACKING"}, {})
    assert set(m.op.envs) == before


def test_cascade_continues_when_one_delete_fails():
    m, _ = mgr()
    root = m.issue_root("chief elf", {"CARD", "TRACKING"}, {})
    g = m.issue_sub(root.pass_id, "gift elf", {"CARD"})
    real_delete = m.op.delete_environment

    def flaky(env_id):
        if env_id == g.env_id:
            raise OpError("op environment delete failed (exit 1)")
        real_delete(env_id)

    m.op.delete_environment = flaky
    assert set(m.revoke(root.pass_id)) == {root.pass_id, g.pass_id}
    assert m.delete_failures == [g.pass_id] and root.env_id not in m.op.envs
