"""North Pole Gift Shop: local demo store (port 8001). Owned by feat/store-otp-approval.

  POST /login               {username, password, otp} -> {session}      (password + TOTP)
  GET  /catalog
  POST /purchase            Authorization: Bearer <session>, X-Card-Key: <card>
                            {order_id, item, amount_cents, approval_token?}
                            401 bad session/card · 402 over $50 without valid approval
  GET  /track/{order_id}    X-Tracking-Key: <tracking>
  POST /admin/register-key  X-Hallpass-Admin: hmac  {name, sha256}   (Hall Pass registers key hashes;
                                                                     rotation re-registers -> old key 401s)
  POST /admin/rotate        X-Hallpass-Admin: hmac  {name, sha256}   (Grinch alarm: swap an EXISTING key's hash;
                                                                     the old key then gets 401 "key rotated")
  POST /admin/carrier-note  X-Hallpass-Admin: hmac  {order_id, note} (demo: the Grinch plants a note)

The store only keeps SHA-256 hashes of card/tracking keys, never the keys.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from hallpass import approvals_token, config, totp

APPROVAL_LIMIT_CENTS = 5000

CATALOG = [
    {"item": "Cozy wool socks", "amount_cents": 2000},
    {"item": "Candy cane bundle", "amount_cents": 500},
    {"item": "Rare snow drone", "amount_cents": 12000},
    {"item": "Gingerbread kit", "amount_cents": 3500},
]


class LoginBody(BaseModel):
    username: str
    password: str
    otp: str


class PurchaseBody(BaseModel):
    order_id: str
    item: str
    amount_cents: int
    approval_token: str | None = None


class RegisterKeyBody(BaseModel):
    name: str
    sha256: str


class NoteBody(BaseModel):
    order_id: str
    note: str


def _sha(v: str) -> str:
    return hashlib.sha256(v.encode()).hexdigest()


def login_config() -> tuple[str, str]:
    """(password, totp_seed) the store accepts. They must match the 1Password "North Pole Store" item
    (scripts/seed_demo_vault.py writes the same fake values). Real mode may override them with
    STORE_PASSWORD / STORE_TOTP_SEED; mock mode always uses the fake constants."""
    if config.is_real():
        return (os.environ.get("STORE_PASSWORD") or config.FAKE_STORE_PASSWORD,
                os.environ.get("STORE_TOTP_SEED") or config.FAKE_TOTP_SEED)
    return config.FAKE_STORE_PASSWORD, config.FAKE_TOTP_SEED


def create_app(password: str | None = None, totp_seed: str | None = None,
               approval_secret: bytes | None = None) -> FastAPI:
    """password/totp_seed None -> login_config(). approval_secret=None means read
    HALLPASS_APPROVAL_SECRET / process secret at request time."""
    default_pw, default_seed = login_config()
    password = password or default_pw
    totp_seed = totp_seed or default_seed
    app = FastAPI(title="North Pole Gift Shop")
    pw_hash = _sha(password)
    sessions: set[str] = set()
    key_hashes: dict[str, str] = {}
    retired: dict[str, set[str]] = {}  # name -> hashes rotated out (so the 401 can say why)
    orders: dict[str, dict] = {}
    notes: dict[str, str] = {}

    def secret() -> bytes:
        return approval_secret or approvals_token.get_secret()

    def check_admin(header: str | None) -> None:
        if not header or not hmac.compare_digest(header, approvals_token.admin_header(secret=secret())):
            raise HTTPException(401, "not hall pass")

    def check_key(name: str, value: str | None) -> None:
        want = key_hashes.get(name)
        if not value or not want or not hmac.compare_digest(_sha(value), want):
            why = "rotated" if value and _sha(value) in retired.get(name, ()) else "rejected"
            raise HTTPException(401, f"{name.lower()} key {why}")

    @app.post("/login")
    def login(body: LoginBody):
        if body.username != config.STORE_USERNAME or not hmac.compare_digest(_sha(body.password), pw_hash):
            raise HTTPException(401, "bad credentials")
        if not totp.verify(totp_seed, body.otp):
            raise HTTPException(401, "bad 2fa code")
        s = secrets.token_urlsafe(16)
        sessions.add(s)
        return {"session": s}

    @app.get("/catalog")
    def catalog():
        return CATALOG

    @app.post("/purchase")
    def purchase(body: PurchaseBody, authorization: str | None = Header(None),
                 x_card_key: str | None = Header(None)):
        if not authorization or authorization.removeprefix("Bearer ") not in sessions:
            raise HTTPException(401, "not logged in")
        check_key("CARD", x_card_key)
        if body.amount_cents > APPROVAL_LIMIT_CENTS:
            ok, reason = approvals_token.verify(body.approval_token, body.order_id, body.amount_cents,
                                                secret=secret())
            if not ok:
                raise HTTPException(402, f"approval_required:{reason}")
        orders[body.order_id] = {"order_id": body.order_id, "item": body.item,
                                 "amount_cents": body.amount_cents, "status": "packed"}
        return {"ok": True, **orders[body.order_id]}

    @app.get("/track/{order_id}")
    def track(order_id: str, x_tracking_key: str | None = Header(None)):
        check_key("TRACKING", x_tracking_key)
        if order_id not in orders:
            raise HTTPException(404, "no such order")
        return {"order_id": order_id, "status": "out for sleigh delivery",
                "carrier_note": notes.get(order_id, "Left the North Pole on time.")}

    @app.post("/admin/register-key")
    def register_key(body: RegisterKeyBody, x_hallpass_admin: str | None = Header(None)):
        check_admin(x_hallpass_admin)
        key_hashes[body.name] = body.sha256
        return {"ok": True, "name": body.name}

    @app.post("/admin/rotate")
    def rotate_key(body: RegisterKeyBody, x_hallpass_admin: str | None = Header(None)):
        check_admin(x_hallpass_admin)
        old = key_hashes.get(body.name)
        if old is None:
            raise HTTPException(404, "no such key to rotate")
        if hmac.compare_digest(old, body.sha256):
            raise HTTPException(409, "new key equals the current key")
        retired.setdefault(body.name, set()).add(old)
        key_hashes[body.name] = body.sha256
        return {"ok": True, "name": body.name, "rotated": True}

    @app.post("/admin/carrier-note")
    def carrier_note(body: NoteBody, x_hallpass_admin: str | None = Header(None)):
        check_admin(x_hallpass_admin)
        notes[body.order_id] = body.note
        return {"ok": True}

    return app


app = create_app()
