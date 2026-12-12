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
