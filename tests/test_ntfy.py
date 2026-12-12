import threading
import time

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


def _stream_of(*lines, delay=0.0):
    def stream(url, params, stop):
        for line in lines:
            if delay:
                time.sleep(delay)
            yield line
        stop.wait(5)  # server keeps the stream open
    return stream


def test_ntfy_stream_reply_resolves_book_fast():
    lines = ['{"event":"open"}', '{"event":"keepalive"}', '{"event":"message","message":"approve:apr007"}']
    a = NtfyApprover(server="https://ntfy.example", topic="t", reply_topic="r",
                     http_post=lambda *a, **k: None, http_get=lambda *a, **k: Resp(),
                     http_stream=_stream_of(*lines))
    book = ApprovalBook()
    book.open("apr007", {})
    t0 = time.time()
    res = a.wait("apr007", book, timeout=5)
    assert res["decision"] == "approve" and res["via"] == "phone"
    assert time.time() - t0 < 1.0


def test_ntfy_ignores_replies_for_other_requests_and_garbage():
    lines = ["not json", '{"event":"message","message":"approve:apr999"}',
             '{"event":"message","message":"approve: apr1"}', '{"event":"message","message":"deny:apr1"}']
    a = NtfyApprover(server="s", topic="t", reply_topic="r", http_post=lambda *a, **k: None,
                     http_get=lambda *a, **k: Resp(), http_stream=_stream_of(*lines))
    book = ApprovalBook()
    book.open("apr1", {})
    res = a.wait("apr1", book, timeout=5)
    assert res["decision"] == "deny"


def test_ntfy_falls_back_to_poll_when_stream_fails():
    def broken(url, params, stop):
        raise ConnectionError("stream down")
        yield  # pragma: no cover
    reply = '{"event":"open"}\n{"event":"message","message":"approve:apr3"}\n'
    a = NtfyApprover(server="s", topic="t", reply_topic="r", http_post=lambda *a, **k: None,
                     http_get=lambda *a, **k: Resp(reply), http_stream=broken)
    book = ApprovalBook()
    book.open("apr3", {})
    res = a.wait("apr3", book, timeout=5)
    assert res["decision"] == "approve" and res["via"] == "phone"


def test_ntfy_dashboard_beats_phone_and_times_out_cleanly():
    a = NtfyApprover(server="s", topic="t", reply_topic="r", http_post=lambda *a, **k: None,
                     http_get=lambda *a, **k: Resp(), http_stream=_stream_of())
    book = ApprovalBook()
    book.open("apr4", {})
    threading.Timer(0.05, lambda: book.resolve("apr4", "approve", via="dashboard")).start()
    assert a.wait("apr4", book, timeout=5)["via"] == "dashboard"
    book.open("apr5", {})
    assert a.wait("apr5", book, timeout=0.3) is None


def test_ntfy_notification_is_themed_and_urgent():
    posts = []
    a = NtfyApprover(server="s", topic="t", reply_topic="r",
                     http_post=lambda url, **kw: posts.append(kw), http_get=lambda *a, **k: Resp())
    a.request("apr6", "Santa's seal needed", "gift elf wants a drone for $120.00")
    h = posts[0]["headers"]
    assert h["Priority"] == "urgent" and "santa" in h["Tags"] and "gift" in h["Tags"]


def test_parse_reply_matches_exact_request():
    assert NtfyApprover.parse_reply("deny:apr1", "apr1") == "deny"
    assert NtfyApprover.parse_reply("approve:apr2", "apr1") is None


def test_dashboard_beats_mock_phone():
    book = ApprovalBook()
    book.open("apr1", {})
    threading.Timer(0.05, lambda: book.resolve("apr1", "deny", via="dashboard")).start()
    res = MockApprover(buzz_seconds=2).wait("apr1", book, 5)
    assert res["decision"] == "deny" and res["via"] == "dashboard"
