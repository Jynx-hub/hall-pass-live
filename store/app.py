"""North Pole Gift Shop: local demo store (port 8001). Owned by feat/store-otp-approval.

  POST /login               {username, password, otp} -> {session}      (password + TOTP)
  GET  /catalog
  POST /purchase            Authorization: Bearer <session>, X-Card-Key: <card>
                            {order_id, item, amount_cents, approval_token?}
                            401 bad session/card · 402 over $50 without valid approval
                            409 order id already used (an approval token can't be replayed)
  GET  /orders              tiny HTML page of orders (no keys shown)
  GET  /track/{order_id}    X-Tracking-Key: <tracking>
  POST /admin/register-key  X-Hallpass-Admin: hmac  {name, sha256}   (Hall Pass registers key hashes;
                                                                     rotation re-registers -> old key 401s)
  POST /admin/carrier-note  X-Hallpass-Admin: hmac  {order_id, note} (demo: the Grinch plants a note)

The store only keeps SHA-256 hashes of card/tracking keys, never the keys.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import os
import secrets
import subprocess
import sys
from typing import Callable

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

import pyotp

from hallpass import approvals_token, config, totp

APPROVAL_LIMIT_CENTS = 5000


def _op_field(item: str, field_args: list[str], run: Callable | None = None) -> str:
    """Read one field of a 1Password item via the op CLI. Values come back on stdout only."""
    run = run or subprocess.run
    proc = run(["op", "item", "get", item, *field_args, "--format", "json"], capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"op item get failed (exit {proc.returncode})")  # never echo output
    data = json.loads(proc.stdout)
    if isinstance(data, list):
        data = data[0]
    return str(data.get("value") or "")


def load_store_login(item: str | None = None, run: Callable | None = None) -> tuple[str, str, str]:
    """Return (password, totp_seed, source) for the store's own login.

    Real mode reads the same 1Password item Hall Pass uses (HALLPASS_STORE_ITEM), so the
    code from `op item get <item> --otp` is what the store accepts. If that fails we fall back
    to the built-in fake demo login (the item is meant to hold those same fake values).
    """
    item = item if item is not None else os.environ.get("HALLPASS_STORE_ITEM", "")
    if not config.is_real() or not item:
        return config.FAKE_STORE_PASSWORD, config.FAKE_TOTP_SEED, "built-in demo login"
    try:
        password = _op_field(item, ["--fields", "label=password", "--reveal"], run)
        otp_value = _op_field(item, ["--fields", "type=otp", "--reveal"], run)
        seed = pyotp.parse_uri(otp_value).secret if otp_value.startswith("otpauth://") else otp_value
        seed = seed.replace(" ", "").upper()
        if not password or not seed:
            raise RuntimeError("store item is missing a password or one-time password field")
        return password, seed, "1Password item"
    except Exception as e:  # noqa: BLE001  (message never contains values)
        print(f"[store] could not load login from 1Password ({e}); using built-in demo login",
              file=sys.stderr)
        return config.FAKE_STORE_PASSWORD, config.FAKE_TOTP_SEED, "built-in demo login (fallback)"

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


def create_app(password: str | None = None, totp_seed: str | None = None,
               approval_secret: bytes | None = None) -> FastAPI:
    """approval_secret=None means read HALLPASS_APPROVAL_SECRET / process secret at request time.
    password/totp_seed=None means load_store_login() (1Password item in real mode, fake login in mock)."""
    if password is None or totp_seed is None:
        loaded_pw, loaded_seed, source = load_store_login()
        password = loaded_pw if password is None else password
        totp_seed = loaded_seed if totp_seed is None else totp_seed
        print(f"[store] login source: {source}", file=sys.stderr)
    app = FastAPI(title="North Pole Gift Shop")
    pw_hash = _sha(password)
    sessions: set[str] = set()
    key_hashes: dict[str, str] = {}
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
            raise HTTPException(401, f"{name.lower()} key rejected")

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
        if body.order_id in orders:
            raise HTTPException(409, "order id already used")
        if body.amount_cents > APPROVAL_LIMIT_CENTS:
            ok, reason = approvals_token.verify(body.approval_token, body.order_id, body.amount_cents,
                                                secret=secret())
            if not ok:
                raise HTTPException(402, f"approval_required:{reason}")
        orders[body.order_id] = {"order_id": body.order_id, "item": body.item,
                                 "amount_cents": body.amount_cents, "status": "packed"}
        return {"ok": True, **orders[body.order_id]}

    @app.get("/orders", response_class=HTMLResponse)
    def orders_page():
        rows = "".join(
            f"<tr><td>{html.escape(o['order_id'])}</td><td>{html.escape(o['item'])}</td>"
            f"<td>${o['amount_cents']/100:.2f}</td><td>{html.escape(o['status'])}</td></tr>"
            for o in orders.values()) or '<tr><td colspan="4">No orders yet. The elves are shopping…</td></tr>'
        return ("<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=2>"
                "<title>North Pole Gift Shop</title><style>body{font:18px system-ui;background:#0b3d2e;color:#fff;"
                "padding:2rem}table{border-collapse:collapse;width:100%}td,th{padding:.6rem;border-bottom:1px solid "
                "#ffffff33;text-align:left}h1{color:#ffd166}</style><h1>🎁 North Pole Gift Shop: orders</h1>"
                f"<table><tr><th>Order</th><th>Gift</th><th>Price</th><th>Status</th></tr>{rows}</table>")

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

    @app.post("/admin/carrier-note")
    def carrier_note(body: NoteBody, x_hallpass_admin: str | None = Header(None)):
        check_admin(x_hallpass_admin)
        notes[body.order_id] = body.note
        return {"ok": True}

    return app


app = create_app()
