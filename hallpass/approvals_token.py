"""Signed approval tokens. Owned by feat/store-otp-approval.

token = "<order_id>.<amount_cents>.<expires_at>.<hex hmac-sha256>"
The HMAC covers order id + amount + expiry, so changing any of them breaks it.
Secret: HALLPASS_APPROVAL_SECRET, or a random per-process secret in mock mode.
Only Hall Pass mints, and only after a phone (or dashboard) approval.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time

_PROCESS_SECRET = secrets.token_hex(32)


def get_secret() -> bytes:
    return (os.environ.get("HALLPASS_APPROVAL_SECRET") or _PROCESS_SECRET).encode()


def _sig(secret: bytes, order_id: str, amount_cents: int, expires_at: int) -> str:
    msg = f"{order_id}|{amount_cents}|{expires_at}".encode()
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def mint(order_id: str, amount_cents: int, ttl: int = 120, secret: bytes | None = None,
         now: float | None = None) -> str:
    if "." in order_id:
        raise ValueError("order_id may not contain '.'")
    exp = int((now if now is not None else time.time()) + ttl)
    return f"{order_id}.{int(amount_cents)}.{exp}.{_sig(secret or get_secret(), order_id, int(amount_cents), exp)}"


def verify(token: str | None, order_id: str, amount_cents: int, secret: bytes | None = None,
           now: float | None = None) -> tuple[bool, str]:
    """Return (ok, reason)."""
    if not token:
        return False, "missing"
    try:
        t_order, t_amount, t_exp, t_sig = token.split(".")
        t_amount_i, t_exp_i = int(t_amount), int(t_exp)
    except ValueError:
        return False, "malformed"
    expected = _sig(secret or get_secret(), t_order, t_amount_i, t_exp_i)
    if not hmac.compare_digest(expected, t_sig):
        return False, "bad_signature"
    if t_order != order_id or t_amount_i != int(amount_cents):
        return False, "mismatch"
    if (now if now is not None else time.time()) > t_exp_i:
        return False, "expired"
    return True, "ok"


def admin_header(purpose: str = "admin", secret: bytes | None = None) -> str:
    """Header proving the caller is Hall Pass (used for store admin endpoints)."""
    return hmac.new(secret or get_secret(), purpose.encode(), hashlib.sha256).hexdigest()
