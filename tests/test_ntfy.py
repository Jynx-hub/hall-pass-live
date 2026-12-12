import threading

from hallpass.ntfy import ApprovalBook, MockApprover, NtfyApprover


class Resp:
    def __init__(self, text=""):
        self.text = text


def test_ntfy_posts_action_buttons_without_secrets():
    posts = []
    a = NtfyApprover(server="https://ntfy.example", topic="alerts", reply_topic="replies",
                     http_post=lambda url, **kw: posts.append((url, kw)), http_get=lambda *a, **k: Resp())
    a.request("apr001", "Hall Pass: approve a gift?", "gift elf wants a drone for $120.00")
    url, kw = posts[0]
    assert url == "https://ntfy.example/alerts"
    actions = kw["headers"]["Actions"]
    assert "body=approve:apr001" in actions and "body=deny:apr001" in actions
    assert "https://ntfy.example/replies" in actions


def test_ntfy_reply_resolves_book():
    reply = '{"event":"open"}\n{"event":"message","message":"approve:apr007"}\n'
    a = NtfyApprover(server="https://ntfy.example", topic="t", reply_topic="r",
                     http_post=lambda *a, **k: None, http_get=lambda *a, **k: Resp(reply))
    book = ApprovalBook()
    book.open("apr007", {})
    a._since["apr007"] = 0
    book.wait = lambda req_id, t: None  # force the phone path
    res = a.wait("apr007", book, timeout=5)
    assert res["decision"] == "approve" and res["via"] == "phone"


def test_parse_reply_matches_exact_request():
    assert NtfyApprover.parse_reply("deny:apr1", "apr1") == "deny"
    assert NtfyApprover.parse_reply("approve:apr2", "apr1") is None


def test_dashboard_beats_mock_phone():
    book = ApprovalBook()
    book.open("apr1", {})
    threading.Timer(0.05, lambda: book.resolve("apr1", "deny", via="dashboard")).start()
    res = MockApprover(buzz_seconds=2).wait("apr1", book, 5)
    assert res["decision"] == "deny" and res["via"] == "dashboard"
