"""scripts/seed_demo_vault.py against a fake `op`: values only on stdin, nothing secret printed."""
import importlib.util
import json
import subprocess
from pathlib import Path

from hallpass import config

spec = importlib.util.spec_from_file_location("seed", Path(__file__).resolve().parent.parent / "scripts/seed_demo_vault.py")
seed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(seed)

LOGIN_TEMPLATE = {"title": "", "category": "LOGIN", "fields": [
    {"id": "username", "type": "STRING", "purpose": "USERNAME", "label": "username", "value": ""},
    {"id": "password", "type": "CONCEALED", "purpose": "PASSWORD", "label": "password", "value": ""},
    {"id": "notesPlain", "type": "STRING", "purpose": "NOTES", "label": "notesPlain", "value": ""}]}
CARD_TEMPLATE = {"title": "", "category": "CREDIT_CARD", "fields": [
    {"id": "cardholder", "type": "STRING", "label": "cardholder name", "value": ""},
    {"id": "ccnum", "type": "CREDIT_CARD_NUMBER", "label": "number", "value": ""}]}
SECRETS = [config.FAKE_CARD, config.FAKE_TRACKING, config.FAKE_STORE_PASSWORD, config.FAKE_TOTP_SEED]


def field(item, fid):
    return next(f for f in item["fields"] if f["id"] == fid)["value"]


def test_build_items_fill_fake_values():
    login = seed.build_login_item(LOGIN_TEMPLATE)
    assert login["title"] == "North Pole Store" and field(login, "password") == config.FAKE_STORE_PASSWORD
    otp = next(f for f in login["fields"] if f["type"] == "OTP")["value"]
    assert otp.startswith("otpauth://totp/") and f"secret={config.FAKE_TOTP_SEED}" in otp
    assert LOGIN_TEMPLATE["fields"][1]["value"] == ""  # template not mutated
    assert field(seed.build_card_item(CARD_TEMPLATE), "ccnum") == config.FAKE_CARD
    assert field(seed.build_login_item({"fields": []}), "username") == config.STORE_USERNAME


class FakeOp:
    def __init__(self):
        self.seen, self.envs = [], []

    def __call__(self, argv, input=None, **kw):
        self.seen.append((argv, input))
        cmd = " ".join(a for a in argv[1:5] if not a.startswith("-"))
        rc, out = 0, ""
        if cmd.startswith("item get"):
            rc = 1  # items don't exist yet
        elif cmd.startswith("item template get Login"):
            out = json.dumps(LOGIN_TEMPLATE)
        elif cmd.startswith("item template get Credit"):
            out = json.dumps(CARD_TEMPLATE)
        elif cmd.startswith("item create"):
            out = json.dumps({"id": f"item{len(self.seen)}", "fields": json.loads(input)["fields"]})
        elif cmd.startswith("environment list"):
            out = json.dumps(self.envs)
        elif cmd.startswith("environment create"):
            self.envs.append({"id": "env_santa", "name": json.loads(input)["name"]})
            out = json.dumps({"id": "env_santa"})
        elif cmd.startswith("environment secret list"):
            out = "[]"
        return subprocess.CompletedProcess(argv, rc, stdout=out, stderr="")


def test_seed_main_uses_stdin_and_prints_ids_only(monkeypatch, capsys):
    fake = FakeOp()
    monkeypatch.delenv("OP_VAULT", raising=False)
    monkeypatch.setattr(subprocess, "run", fake)
    assert seed.main() == 0
    printed = capsys.readouterr().out
    assert "export HALLPASS_OP_VAULT=env_santa" in printed
    for argv, _ in fake.seen:
        assert "--value" not in argv
        for v in SECRETS:
            assert not any(v in a for a in argv)
    for v in SECRETS:
        assert v not in printed
    stdin_blobs = " ".join(i or "" for _, i in fake.seen)
    assert all(v in stdin_blobs for v in SECRETS)  # the values did go somewhere: stdin
    creates = [json.loads(i) for a, i in fake.seen if a[1:4] == ["environment", "secret", "create"]]
    assert creates == [{"value": config.FAKE_CARD}, {"value": config.FAKE_TRACKING}, {"value": config.FAKE_STORE_PASSWORD}]
    item_creates = [a for a, _ in fake.seen if a[1:3] == ["item", "create"]]
    assert all(a[3:6] == ["--vault", "Hall Pass Demo", "-"] for a in item_creates) and len(item_creates) == 2


def test_seed_refuses_when_not_signed_in(monkeypatch, capsys):
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", ""))
    assert seed.main() == 1
    assert "not signed in" in capsys.readouterr().out
