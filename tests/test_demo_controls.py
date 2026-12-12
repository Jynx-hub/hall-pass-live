import time

from fastapi.testclient import TestClient

from hallpass import demo_config
from hallpass.broker import build_in_process, create_app
from hallpass.ntfy import MockApprover
from hallpass.story import run_story, story_ok


def _hp(tmp_path, name="r.db"):
    return build_in_process(db_path=str(tmp_path / name), approver=MockApprover(buzz_seconds=0))


def test_normalize_always_has_one_gift_under_and_one_over_the_limit():
    cfg = demo_config.normalize({"approval_limit_cents": 3000,
                                 "wishlist": [{"item": "Ice skates", "for": "Mia", "amount_cents": 9000}]})
    assert any(g["amount_cents"] <= 3000 for g in cfg["wishlist"])
    assert any(g["amount_cents"] > 3000 for g in cfg["wishlist"])
    bad = demo_config.normalize({"approval_limit_cents": "lots", "grinch_note": "rm -rf", "pass_minutes": -4})
    assert bad["approval_limit_cents"] == 5000 and bad["grinch_note"] == "customs_fee" and bad["pass_minutes"] == 1


def test_surprise_runs_differ_and_all_pass(tmp_path):
    seen = set()
    for seed in range(5):
        cfg = demo_config.surprise(seed)
        seen.add((cfg["approval_limit_cents"], tuple(g["item"] for g in cfg["wishlist"])))
        r = run_story(_hp(tmp_path, f"s{seed}.db"), cfg=cfg)
        assert story_ok(r), (seed, cfg)
    assert len(seen) > 2


def test_custom_limit_reaches_the_store(tmp_path):
    hp = _hp(tmp_path)
    cfg = {"approval_limit_cents": 2500,
           "wishlist": [{"item": "Mitten trio", "for": "Leo", "amount_cents": 2000},
                        {"item": "Hot cocoa set", "for": "Zoe", "amount_cents": 3000}]}
    r = run_story(hp, cfg=cfg)
    assert story_ok(r)
    # $30 cocoa is over the $25 limit, so it needed Santa's seal
    assert r["act2"]["item"] == "Hot cocoa set" and r["act2"]["approved_by"]
    assert any("over the $25.00 limit" in e.get("msg", "") for e in hp.bus.since(0))


def test_denied_approval_still_counts_as_the_system_working(tmp_path):
    hp = build_in_process(db_path=str(tmp_path / "d.db"), approver=MockApprover(buzz_seconds=0, decision="deny"))
    r = run_story(hp)
    assert r["act2"]["error"] == "approval denied" and story_ok(r)


def test_decoy_trips_and_names_the_leaking_pass(tmp_path):
    hp = _hp(tmp_path)
    run_story(hp)
    res = hp.grinch_use_decoy()
    assert res["ok"] and res["http_status"] == 403
    assert res["leaked_from"] == "pass_003_delivery" and res["holder"] == "delivery elf"
    kinds = [e.get("kind") for e in hp.bus.since(0)]
    assert "decoy_tripped" in kinds
    # the decoy value itself never shows up anywhere
    blob = repr(hp.bus.since(0)) + repr(hp.receipts.all())
    assert all(v not in blob for v in hp._decoys.values())


def test_no_decoys_when_turned_off(tmp_path):
    hp = _hp(tmp_path)
    run_story(hp, cfg={"decoys": False})
    assert not hp._decoys and not hp.grinch_use_decoy()["ok"]


def _run_api(tmp_path, body=None):
    app = create_app(lambda: _hp(tmp_path, "api.db"), pace=0)
    c = TestClient(app)
    assert c.post("/api/story/start", json=body).status_code == 200
    for _ in range(200):
        if c.get("/api/summary").json().get("finished"):
            break
        time.sleep(0.02)
    return c


def test_api_summary_llms_txt_and_decoy_button(tmp_path):
    c = _run_api(tmp_path, {"approval_limit_cents": 4000, "grinch_note": "fake_santa"})
    s = c.get("/api/summary").json()
    assert s["finished"] and s["settings"]["approval_limit_cents"] == 4000
    assert {p["holder"] for p in s["passes"]} >= {"chief elf", "gift elf", "delivery elf"}
    assert all("worst_case_if_hijacked" in p for p in s["passes"])
    assert any(a["path"] == "/api/grinch/use-decoy" for a in s["next_actions"])
    assert "GET /api/summary" in c.get("/llms.txt").text
    r = c.post("/api/grinch/use-decoy").json()
    assert r["ok"] and r["holder"] == "delivery elf"
    assert c.post("/api/grinch/use-decoy").json()["http_status"] == 403  # still a decoy, still blocked
    assert c.get("/api/demo/presets").json()["grinch_notes"]
    assert c.get("/api/demo/surprise?seed=3").json() == c.get("/api/demo/surprise?seed=3").json()


def test_decoy_swipe_works_over_real_http_headers(tmp_path):
    # httpx refuses "Bearer " (empty token) on a real socket; the Grinch must send a non-empty one.
    import httpx

    from store.client import StoreClient

    sent = []

    class Spy:
        def post(self, url, headers=None, json=None):
            for v in (headers or {}).values():
                httpx.Headers({"x": v})  # raises on illegal values, like the real transport
                assert v.strip() == v, f"header with stray whitespace: {v!r}"
            sent.append(url)
            return httpx.Response(403, json={"detail": "decoy_tripped:pass_003_delivery"},
                                  request=httpx.Request("POST", "http://store" + url))

    hp = _hp(tmp_path)
    run_story(hp)
    hp.store = StoreClient(Spy())
    res = hp.grinch_use_decoy()
    assert res["ok"] and sent == ["/purchase"]
