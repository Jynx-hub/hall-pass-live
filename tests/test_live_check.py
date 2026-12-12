"""Covers scripts/live_check.py's step logic in mock mode: MockOpClient + a fake LLM, in-process store."""
import importlib.util
import json
from pathlib import Path

from agents.llm import GuardedLLM
from hallpass import config
from hallpass.op_client import MockOpClient, OpError
from hallpass.redact import Redactor

spec = importlib.util.spec_from_file_location("live_check", Path(__file__).resolve().parent.parent / "scripts/live_check.py")
live_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(live_check)

ALL_SET = {"OP_SERVICE_ACCOUNT_TOKEN": True, "op whoami": True, "XAI_API_KEY": True, "HALLPASS_OP_VAULT": True,
           "HALLPASS_STORE_ITEM": True, "OP_VAULT": True}


class FakeGrok:
    model = "grok-4.7"

    def __init__(self):
        self.seen = []

    def complete(self, messages, tools=None, json_mode=False):
        self.seen.append(json.dumps([messages, tools]))
        return {"content": None, "tool_calls": [{"id": "c1", "name": "revoke_pass",
                                                 "arguments": {"pass_id": "pass_livecheck_001"}}]}


def run(op, env=ALL_SET, llm=None):
    lines, red = [], Redactor()
    status = live_check.run_checks(op, env, llm=llm, out=lines.append, redactor=red)
    return status, "\n".join(lines), red


def test_all_steps_pass_with_mock_op_and_fake_llm():
    op, inner = MockOpClient(), FakeGrok()
    red = Redactor()
    lines = []
    status = live_check.run_checks(op, ALL_SET, llm=GuardedLLM(inner, red), out=lines.append, redactor=red)
    text = "\n".join(lines)
    assert status == {n: "PASS" for n in range(1, 9)}, text
    assert "match: yes" in text and "old key HTTP 401, new key HTTP 200" in text
    assert "tool chosen: revoke_pass" in text and "model grok-4.7" in text
    assert set(op.envs) == {op.source_env_id}  # everything it created is gone; Santa's Vault untouched
    assert op.get_secret(op.source_env_id, "CARD") == config.FAKE_CARD
    secrets = set(red._values) | {config.FAKE_CARD, config.FAKE_TRACKING, config.FAKE_STORE_PASSWORD,
                                  config.FAKE_TOTP_SEED}
    assert len(secrets) >= 8
    for v in secrets:
        assert v not in text and v not in "".join(inner.seen)


def test_missing_env_fails_step1_and_skips_what_it_cannot_do():
    env = {k: False for k in ALL_SET}
    status, text, _ = run(MockOpClient(), env=env)
    assert status[1] == "FAIL" and "XAI_API_KEY=unset" in text and "op whoami=no" in text
    assert status[2] == "FAIL" and status[3] == status[4] == status[5] == status[6] == "SKIP"
    assert status[7] == "SKIP" and status[8] == "SKIP"


def test_failure_mid_way_still_cleans_up():
    op = MockOpClient()
    real_list = op.list_secrets

    def flaky_list(env_id):  # fails for the sub-pass's Environment (step 4) and the cascade check after it
        if op.envs.get(env_id, {}).get("name", "").startswith("hallpass-pass_002"):
            raise OpError("op environment secret list failed (exit 1)")
        return real_list(env_id)

    op.list_secrets = flaky_list
    status, text, _ = run(op, llm=GuardedLLM(FakeGrok(), Redactor()))
    assert status[4] == "FAIL" and status[5] == "PASS", text
    assert set(op.envs) == {op.source_env_id}  # finally-block cleanup removed the throwaway Environments


def test_rotation_failure_is_reported_not_raised():
    op = MockOpClient()

    class BrokenStore:
        def __init__(self):
            self.inner = live_check.local_store()

        def __getattr__(self, n):
            return getattr(self.inner, n)

        def rotate_key(self, *a):
            pass  # store never re-keyed: old key keeps working -> step 5 must FAIL

    lines = []
    status = live_check.run_checks(op, ALL_SET, store_factory=BrokenStore, out=lines.append)
    assert status[5] == "FAIL" and "old key HTTP 200" in "\n".join(lines)
    assert status[6] == "PASS"
