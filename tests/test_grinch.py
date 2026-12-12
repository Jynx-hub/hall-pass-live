from hallpass import config


def setup(hp):
    root = hp.issue_root("chief elf", {"CARD", "STORE_LOGIN", "TRACKING"}, {"CARD": 20000})
    gift = hp.issue_sub(root, "gift elf", {"CARD", "STORE_LOGIN"}, {"CARD": 5000})
    delivery = hp.issue_sub(root, "delivery elf", {"TRACKING"})
    return root, gift, delivery


def test_on_pass_key_request_is_granted_without_value(hp):
    _, gift, _ = setup(hp)
    r = hp.request_key(gift, "CARD")
    assert r["granted"] and config.FAKE_CARD not in str(r)


def test_grinch_alarm_revokes_rotates_and_old_key_401s(hp):
    root, gift, delivery = setup(hp)
    assert hp.buy(gift, "Cozy wool socks", 2000)["ok"]
    r = hp.request_key(delivery, "CARD")
    assert r["alarm"] and not r["granted"]
    assert hp.passes.get(delivery).status == "revoked"
    new_card = hp.op.get_secret(hp.op.source_env_id, "CARD")
    assert new_card != config.FAKE_CARD
    # old key is dead at the store
    assert hp.replay_old_key("CARD", using_pass=gift) == 401
    # live passes holding CARD got the new value; the gift elf keeps working
    assert hp.op.get_secret(hp.passes.get(gift).env_id, "CARD") == new_card
    assert hp.buy(gift, "Candy cane bundle", 500)["ok"]
    kinds = [r["kind"] for r in hp.receipts.all()]
    assert "grinch_alarm" in kinds and "key_rotated" in kinds


def test_grinch_view_shows_only_pass_id(hp):
    _, _, delivery = setup(hp)
    hp.request_key(delivery, "CARD")
    v = hp.grinch_view(delivery)
    assert v["status"] == "revoked" and v["secret_values"] == 0 and v["keys_usable"] == []


def test_revoked_pass_cannot_buy_or_track(hp):
    root, gift, delivery = setup(hp)
    hp.revoke(root)
    assert not hp.buy(gift, "Cozy wool socks", 2000)["ok"]
    assert not hp.track(delivery, "o001")["ok"]


# ---------------- rotate: vault over stdin, store re-keyed, old key 401 ----------------
import json  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from hallpass import approvals_token, totp  # noqa: E402
from hallpass.grinch import GrinchAlarm, check_rotation, new_value  # noqa: E402
from hallpass.op_client import MockOpClient, OpError  # noqa: E402
from hallpass.passes import PassManager  # noqa: E402
from store.app import create_app  # noqa: E402
from store.client import StoreClient  # noqa: E402

SECRET = b"grinch-test-admin-secret"


def store():
    sc = StoreClient(TestClient(create_app(approval_secret=SECRET)))
    sc._admin = lambda: {"X-Hallpass-Admin": approvals_token.admin_header(secret=SECRET)}
    return sc


def card_probe(sc):
    _, session = sc.login(config.FAKE_STORE_PASSWORD, totp.code_for(config.FAKE_TOTP_SEED))
    return lambda value: sc.purchase(session, value, "probe", "Candy cane bundle", 500)[0]


def test_new_value_is_fake_prefixed_and_random():
    a, b = new_value("CARD"), new_value("CARD")
    assert a.startswith("FAKE-ROTATED-CARD-") and a != b


def test_rotate_writes_vault_then_rekeys_store_old_key_401():
    op, sc = MockOpClient(), store()
    sc.register_key("CARD", config.FAKE_CARD)
    m = PassManager(op)
    root = m.issue_root("chief elf", {"CARD", "STORE_LOGIN", "TRACKING"}, {})
    gift = m.issue_sub(root.pass_id, "gift elf", {"CARD", "STORE_LOGIN"})
    delivery = m.issue_sub(root.pass_id, "delivery elf", {"TRACKING"})
    order = []
    alarm = GrinchAlarm(m, op, lambda key, v: (order.append(("store", key)), sc.rotate_key(key, v)))
    op_edit = op.edit_secret
    op.edit_secret = lambda env, name, v: (order.append(("vault", env)), op_edit(env, name, v))

    result = alarm.trigger(delivery.pass_id, "CARD")
    assert result == {"pass_id": delivery.pass_id, "requested_key": "CARD", "revoked": [delivery.pass_id],
                      "rotated": ["CARD"]}
    assert delivery.env_id not in op.envs  # (a) stolen pass's Environment deleted
    new = op.get_secret(op.source_env_id, "CARD")  # (b) new value in the vault
    assert new.startswith("FAKE-ROTATED-") and op.get_secret(gift.env_id, "CARD") == new
    assert order[0] == ("vault", op.source_env_id) and order[-1] == ("store", "CARD")  # vault first, store last
    # the edit went over "stdin": argv-shaped log has the name + env id, never the value
    assert ["environment", "secret", "edit", "CARD", "-", "--environment", op.source_env_id] in op.calls
    assert new not in json.dumps(op.calls) and new not in json.dumps(result)
    # (c)+(d) store re-keyed: old key 401 with a reason, new key works
    probe = card_probe(sc)
    assert check_rotation(probe, config.FAKE_CARD, new) == {"old_status": 401, "new_status": 200, "ok": True}
    _, session = sc.login(config.FAKE_STORE_PASSWORD, totp.code_for(config.FAKE_TOTP_SEED))
    assert sc.purchase(session, config.FAKE_CARD, "x", "Candy cane bundle", 500)[1]["detail"] == "card key rotated"


def test_vault_write_failure_leaves_store_on_old_key():
    op, sc = MockOpClient(), store()
    sc.register_key("CARD", config.FAKE_CARD)
    m = PassManager(op)
    calls = []
    alarm = GrinchAlarm(m, op, lambda k, v: calls.append(k))

    def broken(*a):
        raise OpError("op environment secret failed (exit 1)")

    op.edit_secret = broken
    with pytest.raises(OpError):
        alarm.rotate("CARD")
    assert calls == [] and card_probe(sc)(config.FAKE_CARD) == 200


def test_store_rotate_endpoint_guarded_and_needs_existing_key():
    sc = store()
    r = sc.http.post("/admin/rotate", json={"name": "CARD", "sha256": "x"}, headers={"X-Hallpass-Admin": "nope"})
    assert r.status_code == 401
    r = sc.http.post("/admin/rotate", json={"name": "CARD", "sha256": "x"}, headers=sc._admin())
    assert r.status_code == 404  # rotation can't invent a key, only replace one
    sc.register_key("CARD", config.FAKE_CARD)
    import hashlib

    same = hashlib.sha256(config.FAKE_CARD.encode()).hexdigest()
    assert sc.http.post("/admin/rotate", json={"name": "CARD", "sha256": same}, headers=sc._admin()).status_code == 409


def test_unrotatable_key_only_revokes(hp):
    _, gift, delivery = setup(hp)
    r = hp.request_key(delivery, "STORE_LOGIN")
    assert r["alarm"] and hp.passes.get(delivery).status == "revoked"
    assert hp.op.get_secret(hp.op.source_env_id, "STORE_PASSWORD") == config.FAKE_STORE_PASSWORD


def test_grinch_receipts_and_events_hold_ids_and_statuses_only(hp):
    root, gift, delivery = setup(hp)
    hp.request_key(delivery, "CARD")
    assert hp.replay_old_key("CARD", using_pass=gift) == 401
    new = hp.op.get_secret(hp.op.source_env_id, "CARD")
    blob = json.dumps([hp.receipts.all(), hp.bus.history])
    for v in (new, config.FAKE_CARD, config.FAKE_TRACKING):
        assert v not in blob
    replay = [r for r in hp.receipts.all() if r["kind"] == "old_key_replayed"][0]
    assert replay["detail"]["http_status"] == 401
