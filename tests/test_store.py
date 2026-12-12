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
    dflt = StoreClient(TestClient(create_app(approval_secret=SECRET)))  # real mode, unset -> fake defaults
    assert dflt.login(config.FAKE_STORE_PASSWORD, totp.code_for(config.FAKE_TOTP_SEED))[0] == 200
