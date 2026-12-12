import time

import pytest
from fastapi.testclient import TestClient

from hallpass import approvals_token, config, totp
from store.app import create_app
from store.client import StoreClient

SECRET = b"test-approval-secret"


@pytest.fixture(autouse=True)
def _no_real_store_login(monkeypatch):
    """A real-mode shell must not leak in: these tests never reach a real `op`."""
    for name in ("HALLPASS_STORE_ITEM", "STORE_PASSWORD", "STORE_TOTP_SEED", "OP_VAULT"):
        monkeypatch.delenv(name, raising=False)


def client():
    sc = StoreClient(TestClient(create_app(approval_secret=SECRET)))
    sc._admin = lambda: {"X-Hallpass-Admin": approvals_token.admin_header(secret=SECRET)}
    sc.register_key("CARD", config.FAKE_CARD)
    return sc


def login(sc):
    status, session = sc.login(config.FAKE_STORE_PASSWORD, totp.code_for(config.FAKE_TOTP_SEED))
    assert status == 200
    return session


def test_totp_login_requires_valid_code():
    sc = client()
    assert sc.login(config.FAKE_STORE_PASSWORD, "000000")[0] == 401
    assert sc.login("wrong", totp.code_for(config.FAKE_TOTP_SEED))[0] == 401
    assert login(sc)


def test_under_limit_purchase_ok_and_bad_card_401():
    sc = client()
    s = login(sc)
    assert sc.purchase(s, config.FAKE_CARD, "o1", "socks", 2000)[0] == 200
    assert sc.purchase(s, "not-the-card", "o2", "socks", 2000)[0] == 401
    assert sc.purchase("bogus-session", config.FAKE_CARD, "o3", "socks", 2000)[0] == 401


def test_over_limit_needs_valid_hmac_token():
    sc = client()
    s = login(sc)
    assert sc.purchase(s, config.FAKE_CARD, "o9", "drone", 12000)[0] == 402
    good = approvals_token.mint("o9", 12000, secret=SECRET)
    assert sc.purchase(s, config.FAKE_CARD, "o9", "drone", 12000, good)[0] == 200


def test_tampered_and_expired_tokens_rejected():
    tok = approvals_token.mint("o5", 12000, secret=SECRET)
    order, amount, exp, sig = tok.split(".")
    assert approvals_token.verify(tok, "o5", 12000, secret=SECRET) == (True, "ok")
    assert approvals_token.verify(f"{order}.99999.{exp}.{sig}", "o5", 99999, secret=SECRET)[1] == "bad_signature"
    assert approvals_token.verify(tok, "o5", 13000, secret=SECRET)[1] == "mismatch"
    assert approvals_token.verify(tok, "o5", 12000, secret=b"other")[1] == "bad_signature"
    old = approvals_token.mint("o5", 12000, ttl=10, secret=SECRET, now=time.time() - 100)
    assert approvals_token.verify(old, "o5", 12000, secret=SECRET)[1] == "expired"
    sc = client()
    s = login(sc)
    assert sc.purchase(s, config.FAKE_CARD, "o5", "drone", 12000, f"{order}.12000.{exp}.{'0'*64}")[0] == 402


def test_admin_endpoints_need_hallpass_hmac():
    sc = client()
    r = sc.http.post("/admin/register-key", json={"name": "CARD", "sha256": "x"},
                     headers={"X-Hallpass-Admin": "nope"})
    assert r.status_code == 401


def test_real_mode_store_login_from_env_mock_ignores_it(monkeypatch):
    seed = totp.new_seed()
    monkeypatch.setenv("STORE_PASSWORD", "fake-env-store-pw")
    monkeypatch.setenv("STORE_TOTP_SEED", seed)
    mock = StoreClient(TestClient(create_app(approval_secret=SECRET)))
    assert mock.login(config.FAKE_STORE_PASSWORD, totp.code_for(config.FAKE_TOTP_SEED))[0] == 200
    monkeypatch.setenv("HALLPASS_MODE", "real")
    real = StoreClient(TestClient(create_app(approval_secret=SECRET)))
    assert real.login(config.FAKE_STORE_PASSWORD, totp.code_for(config.FAKE_TOTP_SEED))[0] == 401
    assert real.login("fake-env-store-pw", totp.code_for(seed))[0] == 200
    monkeypatch.delenv("STORE_PASSWORD")
    monkeypatch.delenv("STORE_TOTP_SEED")
    dflt = StoreClient(TestClient(create_app(approval_secret=SECRET)))  # real mode, no env, no item -> fake
    assert dflt.login(config.FAKE_STORE_PASSWORD, totp.code_for(config.FAKE_TOTP_SEED))[0] == 200


def test_order_id_cannot_be_replayed():
    sc = client()
    s = login(sc)
    tok = approvals_token.mint("o7", 12000, secret=SECRET)
    assert sc.purchase(s, config.FAKE_CARD, "o7", "drone", 12000, tok)[0] == 200
    # same approval token, same order id: the store refuses a second purchase
    assert sc.purchase(s, config.FAKE_CARD, "o7", "drone", 12000, tok)[0] == 409


def test_orders_page_lists_orders_without_keys():
    sc = client()
    s = login(sc)
    sc.purchase(s, config.FAKE_CARD, "o8", "Cozy wool socks", 2000)
    page = sc.http.get("/orders").text
    assert "Cozy wool socks" in page and config.FAKE_CARD not in page


class _FakeRun:
    """Stands in for subprocess.run when the store reads its login from 1Password."""

    def __init__(self, password, otp_value, fail=False):
        self.password, self.otp_value, self.fail, self.argv = password, otp_value, fail, []

    def __call__(self, argv, **kw):
        import json
        import types
        self.argv.append(argv)
        if self.fail:
            return types.SimpleNamespace(returncode=1, stdout="", stderr="boom")
        value = self.otp_value if "type=otp" in argv else self.password
        return types.SimpleNamespace(returncode=0, stdout=json.dumps({"value": value}), stderr="")


def test_real_mode_loads_login_from_1password_item(monkeypatch):
    from store import app as store_app
    monkeypatch.setenv("HALLPASS_MODE", "real")
    seed = totp.new_seed()
    run = _FakeRun("item-pw", f"otpauth://totp/Store:santa?secret={seed}&issuer=Store")
    pw, got_seed, source = store_app.load_store_login("item_x", run=run)
    assert (pw, got_seed, source) == ("item-pw", seed, "1Password item")
    # values never travel in argv
    assert all("item-pw" not in a and seed not in a for argv in run.argv for a in argv)
    # a code for that seed (what `op item get --otp` prints) logs in
    sc = StoreClient(TestClient(store_app.create_app(password=pw, totp_seed=got_seed, approval_secret=SECRET)))
    assert sc.login("item-pw", totp.code_for(seed))[0] == 200


def test_real_mode_falls_back_to_demo_login_when_op_fails(monkeypatch, capsys):
    from store import app as store_app
    monkeypatch.setenv("HALLPASS_MODE", "real")
    pw, seed, source = store_app.load_store_login("item_x", run=_FakeRun("", "", fail=True))
    assert (pw, seed) == (config.FAKE_STORE_PASSWORD, config.FAKE_TOTP_SEED)
    assert "fallback" in source and "boom" not in capsys.readouterr().err


def test_mock_mode_uses_demo_login_without_calling_op(monkeypatch):
    from store import app as store_app
    monkeypatch.setenv("HALLPASS_MODE", "mock")
    run = _FakeRun("x", "y")
    assert store_app.load_store_login("item_x", run=run)[2] == "built-in demo login"
    assert run.argv == []


def test_402_does_not_burn_the_order_id_so_the_approved_retry_succeeds():
    sc = client()
    s = login(sc)
    assert sc.purchase(s, config.FAKE_CARD, "o10", "drone", 12000)[0] == 402  # no token: not recorded
    bad = approvals_token.mint("o10", 12000, secret=b"other")
    assert sc.purchase(s, config.FAKE_CARD, "o10", "drone", 12000, bad)[0] == 402  # bad token: not recorded
    good = approvals_token.mint("o10", 12000, secret=SECRET)
    assert sc.purchase(s, config.FAKE_CARD, "o10", "drone", 12000, good)[0] == 200
    assert "o10" in sc.http.get("/orders").text


def test_completed_order_id_reused_gets_409_even_under_the_limit():
    sc = client()
    s = login(sc)
    assert sc.purchase(s, config.FAKE_CARD, "o11", "socks", 2000)[0] == 200
    assert sc.purchase(s, config.FAKE_CARD, "o11", "socks", 2000)[0] == 409


def test_broker_preapprove_then_buy_same_order_id(hp):
    root = hp.issue_root("gift elf", {"CARD", "STORE_LOGIN"}, {"CARD": 20000})
    pre = hp.preapprove(root, "Rare snow drone", 12000)
    assert pre["approved"]
    buzzes = len(hp.approver.sent)
    res = hp.buy(root, "Rare snow drone", 12000, order_id=pre["order_id"])
    assert res["ok"] and res["order_id"] == pre["order_id"]
    assert len(hp.approver.sent) == buzzes  # the phone is not buzzed a second time
    # a consumed preapproval can't be reused: the broker asks again under a fresh order id
    again = hp.buy(root, "Rare snow drone", 12000, order_id=pre["order_id"])
    assert again["order_id"] != pre["order_id"]  # preapproval was consumed; a fresh id is used


def test_create_app_login_precedence(monkeypatch):
    from store import app as store_app
    monkeypatch.setenv("HALLPASS_MODE", "real")
    monkeypatch.setenv("HALLPASS_STORE_ITEM", "North Pole Store")
    item_seed, env_seed, arg_seed = totp.new_seed(), totp.new_seed(), totp.new_seed()
    run = _FakeRun("item-pw", item_seed)
    # 1Password item beats the fake constants
    assert store_app.resolve_login(run=run)[:2] == ("item-pw", item_seed)
    # env beats the item (and with both env vars set, op isn't called at all)
    monkeypatch.setenv("STORE_PASSWORD", "env-pw")
    monkeypatch.setenv("STORE_TOTP_SEED", env_seed)
    run.argv.clear()
    assert store_app.resolve_login(run=run)[:2] == ("env-pw", env_seed) and run.argv == []
    # one env var set: the other field still comes from the item
    monkeypatch.delenv("STORE_TOTP_SEED")
    assert store_app.resolve_login(run=run)[:2] == ("env-pw", item_seed)
    # explicit args beat everything
    assert store_app.resolve_login("arg-pw", arg_seed, run=run)[:2] == ("arg-pw", arg_seed)
    # no item configured: built-in fake login
    monkeypatch.delenv("STORE_PASSWORD")
    monkeypatch.delenv("HALLPASS_STORE_ITEM")
    assert store_app.resolve_login(run=run)[:2] == (config.FAKE_STORE_PASSWORD, config.FAKE_TOTP_SEED)


def test_mock_mode_ignores_env_and_never_calls_op(monkeypatch):
    from store import app as store_app
    monkeypatch.setenv("HALLPASS_STORE_ITEM", "North Pole Store")
    monkeypatch.setenv("STORE_PASSWORD", "env-pw")
    run = _FakeRun("item-pw", totp.new_seed())
    assert store_app.resolve_login(run=run)[:2] == (config.FAKE_STORE_PASSWORD, config.FAKE_TOTP_SEED)
    assert run.argv == []


def test_op_item_get_targets_the_demo_vault(monkeypatch):
    from store import app as store_app
    monkeypatch.setenv("HALLPASS_MODE", "real")
    run = _FakeRun("item-pw", totp.new_seed())
    store_app.load_store_login("North Pole Store", run=run)
    assert len(run.argv) == 2
    for argv in run.argv:
        assert argv[:4] == ["op", "item", "get", "North Pole Store"]
        assert argv[argv.index("--vault") + 1] == "Hall Pass Demo"  # OP_VAULT default (seed_demo_vault.py)
    monkeypatch.setenv("OP_VAULT", "Elsewhere")
    run.argv.clear()
    store_app.load_store_login("North Pole Store", run=run)
    assert all(argv[argv.index("--vault") + 1] == "Elsewhere" for argv in run.argv)
