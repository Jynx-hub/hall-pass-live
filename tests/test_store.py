import time

from fastapi.testclient import TestClient

from hallpass import approvals_token, config, totp
from store.app import create_app
from store.client import StoreClient

SECRET = b"test-approval-secret"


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
