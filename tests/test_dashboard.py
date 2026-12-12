from fastapi.testclient import TestClient

from hallpass.broker import build_in_process, create_app
from hallpass.cards import CARDS
from hallpass.ntfy import MockApprover


def test_every_card_the_story_emits_exists():
    import ast
    import inspect

    from hallpass import story

    tree = ast.parse(inspect.getsource(story))
    used = {n.args[0].value for n in ast.walk(tree)
            if isinstance(n, ast.Call) and getattr(n.func, "attr", None) == "card"
            and n.args and isinstance(n.args[0], ast.Constant)}
    assert used, "story emits no cards?"
    assert used <= set(CARDS), f"missing cards: {used - set(CARDS)}"


def test_dashboard_assets_have_tree_and_buzz(tmp_path):
    app = create_app(lambda: build_in_process(db_path=str(tmp_path / "a.db"),
                                              approver=MockApprover(buzz_seconds=0)), pace=0)
    c = TestClient(app)
    js = c.get("/static/app.js").text
    assert "createElementNS" in js and "function buzz" in js
    assert 'id="buzz"' in c.get("/").text


def test_cards_are_short():
    for c in CARDS.values():
        assert c["body"].count(".") + c["body"].count(";") <= 3
        assert len(c["body"]) < 160


def test_dashboard_serves_and_runs_story(tmp_path):
    app = create_app(lambda: build_in_process(db_path=str(tmp_path / "d.db"),
                                              approver=MockApprover(buzz_seconds=0)), pace=0)
    c = TestClient(app)
    assert "Hall Pass" in c.get("/").text
    assert c.post("/api/story/start").status_code == 200
    import time

    for _ in range(100):
        evs = c.get("/api/events?since=0").json()["events"]
        if any(e["type"] == "story_done" for e in evs):
            break
        time.sleep(0.05)
    done = [e for e in evs if e["type"] == "story_done"]
    assert done and done[0]["ok"]
    types = {e["type"] for e in evs}
    assert {"act", "card", "tree", "grinch", "grinch_view", "receipt_replay"} <= types
    assert c.post("/api/replay").json()["lines"]
