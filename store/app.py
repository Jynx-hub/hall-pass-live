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
  POST /admin/rotate        X-Hallpass-Admin: hmac  {name, sha256}   (Grinch alarm: swap an EXISTING key's hash;
                                                                     the old key then gets 401 "key rotated")
  POST /admin/carrier-note  X-Hallpass-Admin: hmac  {order_id, note} (demo: the Grinch plants a note)
  POST /admin/config        X-Hallpass-Admin: hmac  {approval_limit_cents?, catalog?}  (demo control panel)
  POST /admin/register-decoy X-Hallpass-Admin: hmac {sha256, label}  (bait card; any use = 403 decoy_tripped)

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

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

import pyotp

from hallpass import approvals_token, config, totp

APPROVAL_LIMIT_CENTS = 5000


def _op_field(item: str, field_args: list[str], run: Callable | None = None,
              vault: str | None = None) -> str:
    """Read one field of a 1Password item via the op CLI. Values come back on stdout only."""
    run = run or subprocess.run
    argv = ["op", "item", "get", item, "--vault", vault or config.op_vault(), *field_args, "--format", "json"]
    proc = run(argv, capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(f"op item get failed (exit {proc.returncode})")  # never echo output
    data = json.loads(proc.stdout)
    if isinstance(data, list):
        data = data[0]
    return str(data.get("value") or "")


def load_store_login(item: str | None = None, run: Callable | None = None,
                     vault: str | None = None) -> tuple[str, str, str]:
    """Return (password, totp_seed, source) for the store's own login.

    Real mode reads the same 1Password item Hall Pass uses (HALLPASS_STORE_ITEM, "North Pole Store" in
    vault OP_VAULT, as written by scripts/seed_demo_vault.py), so the code from `op item get <item> --otp`
    is what the store accepts. If that fails we fall back to the built-in fake demo login (the item is
    meant to hold those same fake values). Mock mode never calls op.
    """
    item = item if item is not None else os.environ.get("HALLPASS_STORE_ITEM", "")
    if not config.is_real() or not item:
        return config.FAKE_STORE_PASSWORD, config.FAKE_TOTP_SEED, "built-in demo login"
    try:
        password = _op_field(item, ["--fields", "label=password", "--reveal"], run, vault)
        otp_value = _op_field(item, ["--fields", "type=otp", "--reveal"], run, vault)
        seed = pyotp.parse_uri(otp_value).secret if otp_value.startswith("otpauth://") else otp_value
        seed = seed.replace(" ", "").upper()
        if not password or not seed:
            raise RuntimeError("store item is missing a password or one-time password field")
        return password, seed, "1Password item"
    except Exception as e:  # noqa: BLE001  (message never contains values)
        print(f"[store] could not load login from 1Password ({type(e).__name__}: {e}); "
              "using built-in demo login", file=sys.stderr)
        return config.FAKE_STORE_PASSWORD, config.FAKE_TOTP_SEED, "built-in demo login (fallback)"


_item_logins: dict[tuple[str, str], tuple[str, str, str]] = {}  # (item, vault) -> loaded login, per process


def resolve_login(password: str | None = None, totp_seed: str | None = None,
                  run: Callable | None = None) -> tuple[str, str, str]:
    """(password, totp_seed, source) the store accepts. Per field, first set wins:
    explicit arg > (real mode) STORE_PASSWORD / STORE_TOTP_SEED env > (real mode) the 1Password item
    via load_store_login() > built-in fake constants. Mock mode never reads env overrides or calls op."""
    sources = []
    if password:
        sources.append("explicit")
    if config.is_real():
        if not password and os.environ.get("STORE_PASSWORD"):
            password = os.environ["STORE_PASSWORD"]
            sources.append("STORE_PASSWORD env")
        if not totp_seed and os.environ.get("STORE_TOTP_SEED"):
            totp_seed = os.environ["STORE_TOTP_SEED"]
            sources.append("STORE_TOTP_SEED env")
    if not password or not totp_seed:
        key = (os.environ.get("HALLPASS_STORE_ITEM", ""), config.op_vault())
        if run is None and config.is_real() and key in _item_logins:
            loaded = _item_logins[key]
        else:
            loaded = load_store_login(run=run)
            if run is None and loaded[2] == "1Password item":
                _item_logins[key] = loaded  # don't re-run op for every app/broker in this process
        password, totp_seed = password or loaded[0], totp_seed or loaded[1]
        sources.append(loaded[2])
    return password, totp_seed, " + ".join(dict.fromkeys(sources))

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


class ConfigBody(BaseModel):
    approval_limit_cents: int | None = None
    catalog: list[dict] | None = None


class DecoyBody(BaseModel):
    sha256: str
    label: str


class NoteBody(BaseModel):
    order_id: str
    note: str


_PAGE_CSS = """
:root{--night:#0f2a1f;--snow:#f4efe6;--paper:#fffdf9;--ink:#1f2a24;--muted:#6b746e;--line:#e4ddd1;
--red:#b3262e;--green:#1f7a4d;--gold:#ffd166;--amber:#e0a31c}
*{box-sizing:border-box}body{margin:0;background:var(--snow);color:var(--ink);font:15px/1.45 Inter,system-ui,sans-serif}
.lights{height:8px;background:radial-gradient(circle,#ff4d4d 0 2px,transparent 3px) 0 2px/48px 8px repeat-x,
radial-gradient(circle,#ffd166 0 2px,transparent 3px) 16px 2px/48px 8px repeat-x,
radial-gradient(circle,#5fd38d 0 2px,transparent 3px) 32px 2px/48px 8px repeat-x;background-color:var(--night)}
header{background:var(--night);color:#fff;padding:12px max(24px,calc((100% - 1040px)/2 + 24px)) 14px;display:flex;
justify-content:space-between;align-items:flex-end;gap:16px;flex-wrap:wrap}
h1{font:800 24px/1.1 Fraunces,Georgia,serif;margin:0;letter-spacing:-.5px}
h1 small{display:block;font:600 12px Inter,sans-serif;color:var(--gold);letter-spacing:1.5px;text-transform:uppercase;margin-bottom:4px}
nav a{color:#fff;text-decoration:none;font-weight:600;font-size:14px;padding:5px 12px;border-radius:999px;border:1px solid #ffffff33;margin-left:6px}
nav a.on{background:var(--gold);color:var(--night);border-color:var(--gold)}
main{padding:24px;max-width:1040px;margin:0 auto}
.caption{font-size:15px;font-weight:600;border-left:4px solid var(--amber);background:var(--paper);padding:8px 14px;
border-radius:8px;margin:0 0 16px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:16px}
.gift{background:var(--paper);border:1px solid var(--line);border-radius:10px;padding:16px}
.gift .em{font-size:28px}.gift h2{font:700 17px Fraunces,Georgia,serif;margin:4px 0}
.gift .price{font:800 22px Inter,sans-serif}
.tag{display:inline-block;font:800 11px Inter,sans-serif;letter-spacing:.8px;text-transform:uppercase;padding:3px 8px;border-radius:999px}
.tag.ok{background:#e3f3e9;color:var(--green)}.tag.seal{background:#fff1d0;color:#8a5d00}
.gift.over{border-color:var(--amber)}
table{border-collapse:separate;border-spacing:0;width:100%;background:var(--paper);border-radius:10px;overflow:hidden;border:1px solid var(--line)}
th,td{padding:8px 14px;text-align:left;border-bottom:1px solid var(--line);font-size:14px}
th{font:800 12px Inter,sans-serif;letter-spacing:1px;text-transform:uppercase;color:var(--muted);background:#faf6ee}
td.mono{font-family:"JetBrains Mono",ui-monospace,Menlo,monospace;font-size:13px}td.amt{font-weight:800}
tr:last-child td{border-bottom:0}.empty td{color:var(--muted);text-align:center;padding:20px}
.lockbox{background:var(--paper);border:2px solid var(--red);border-radius:10px;padding:16px;max-width:620px;margin:0 auto}
.lockbox .big{font:800 28px Fraunces,Georgia,serif;color:var(--red)}
.foot{color:var(--muted);font-size:12px;margin-top:14px}
"""
_FONTS = ('<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,700;'
          '9..144,800&family=Inter:wght@400;600;800&family=JetBrains+Mono:wght@500&display=swap">')


def _page(title: str, active: str, body: str, refresh: bool = False) -> str:
    """Festive store page shell (same look as the Hall Pass dashboard). Callers escape their own data."""
    nav = "".join(f'<a href="{href}" class="{"on" if key == active else ""}">{label}</a>'
                  for key, href, label in (("catalog", "/catalog", "🎁 Catalog"), ("orders", "/orders", "📦 Orders")))
    return ("<!doctype html><html lang=en><head><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1'>"
            + ("<meta http-equiv=refresh content=2>" if refresh else "")
            + f"<title>North Pole Gift Shop · {html.escape(title)}</title>{_FONTS}<style>{_PAGE_CSS}</style></head>"
            f"<body><div class=lights></div><header><h1><small>North Pole Gift Shop</small>{html.escape(title)}</h1>"
            f"<nav>{nav}</nav></header><main>{body}"
            "<p class=foot>The store keeps only SHA-256 hashes of keys. No key or secret value is ever shown here.</p>"
            "</main></body></html>")


def _wants_html(request: Request) -> bool:
    return "text/html" in request.headers.get("accept", "")


_GIFT_EMOJI = {"socks": "🧦", "candy": "🍬", "drone": "🛸", "gingerbread": "🍪", "skates": "⛸️", "cocoa": "☕",
               "mitten": "🧤", "sled": "🛷", "train": "🚂", "book": "📚", "bear": "🧸", "lego": "🧱"}


def _gift_emoji(item: str) -> str:
    low = item.lower()
    return next((e for k, e in _GIFT_EMOJI.items() if k in low), "🎁")


def _sha(v: str) -> str:
    return hashlib.sha256(v.encode()).hexdigest()


def login_config() -> tuple[str, str]:
    """(password, totp_seed) the store accepts by default; see resolve_login(). The broker imports this
    to scrub the store login from every outbound channel."""
    password, totp_seed, _ = resolve_login()
    return password, totp_seed


def create_app(password: str | None = None, totp_seed: str | None = None,
               approval_secret: bytes | None = None) -> FastAPI:
    """password/totp_seed None -> resolve_login() (env / 1Password item in real mode, fake login in mock).
    approval_secret=None means read HALLPASS_APPROVAL_SECRET / process secret at request time."""
    password, totp_seed, source = resolve_login(password, totp_seed)
    if config.is_real():
        print(f"[store] login source: {source}", file=sys.stderr)  # names only, never values
    app = FastAPI(title="North Pole Gift Shop")
    pw_hash = _sha(password)
    sessions: set[str] = set()
    key_hashes: dict[str, str] = {}
    retired: dict[str, set[str]] = {}  # name -> hashes rotated out (so the 401 can say why)
    orders: dict[str, dict] = {}
    notes: dict[str, str] = {}
    settings = {"limit": APPROVAL_LIMIT_CENTS, "catalog": [dict(c) for c in CATALOG]}
    decoys: dict[str, str] = {}  # sha256 -> label (which pass it was planted in)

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
    def catalog(request: Request):
        # Agents and StoreClient get JSON; a browser (Accept: text/html) gets the festive shop window.
        if not _wants_html(request):
            return settings["catalog"]
        limit = settings["limit"]
        cards = "".join(
            f'<div class="gift {"over" if c["amount_cents"] > limit else ""}"><div class=em>{_gift_emoji(c["item"])}</div>'
            f'<h2>{html.escape(c["item"])}</h2><div class=price>${c["amount_cents"]/100:.2f}</div>'
            + (f'<span class="tag seal">📳 needs Santa\'s seal</span>' if c["amount_cents"] > limit
               else '<span class="tag ok">✓ elf can buy</span>') + "</div>"
            for c in settings["catalog"])
        cap = (f'<p class=caption>🎙️ Elves can buy anything up to <b>${limit/100:.2f}</b> on their own. '
               "Anything pricier buzzes Santa's phone, and the store checks his signed approval.</p>")
        return HTMLResponse(_page("The shop window", "catalog", cap + f"<div class=grid>{cards}</div>"))

    @app.post("/purchase")
    def purchase(body: PurchaseBody, authorization: str | None = Header(None),
                 x_card_key: str | None = Header(None)):
        # Decoys are checked first: a stolen bait card trips the alarm even without a login.
        if x_card_key and _sha(x_card_key) in decoys:
            raise HTTPException(403, f"decoy_tripped:{decoys[_sha(x_card_key)]}")
        if not authorization or authorization.removeprefix("Bearer ") not in sessions:
            raise HTTPException(401, "not logged in")
        check_key("CARD", x_card_key)
        if body.order_id in orders:
            raise HTTPException(409, "order id already used")
        if body.amount_cents > settings["limit"]:
            ok, reason = approvals_token.verify(body.approval_token, body.order_id, body.amount_cents,
                                                secret=secret())
            if not ok:
                raise HTTPException(402, f"approval_required:{reason}")
        orders[body.order_id] = {"order_id": body.order_id, "item": body.item,
                                 "amount_cents": body.amount_cents, "status": "packed"}
        return {"ok": True, **orders[body.order_id]}

    @app.get("/orders", response_class=HTMLResponse)
    def orders_page():
        limit = settings["limit"]
        rows = "".join(
            f"<tr><td class=mono>{html.escape(o['order_id'])}</td>"
            f"<td>{_gift_emoji(o['item'])} {html.escape(o['item'])}</td>"
            f"<td class=amt>${o['amount_cents']/100:.2f}</td>"
            + ('<td><span class="tag seal">🔏 sealed by Santa</span></td>' if o["amount_cents"] > limit
               else '<td><span class="tag ok">✓ under the cap</span></td>')
            + f"<td>📦 {html.escape(o['status'])}</td></tr>"
            for o in orders.values()) or '<tr class=empty><td colspan="5">No orders yet. The elves are shopping…</td></tr>'
        cap = (f"<p class=caption>🎙️ {len(orders)} gift(s) packed. Every order id is single-use, so a reused order "
               "(or a replayed approval) is refused with HTTP 409.</p>")
        return _page("Orders", "orders", cap + "<table><tr><th>Order</th><th>Gift</th><th>Price</th><th>Approval</th>"
                     f"<th>Status</th></tr>{rows}</table>", refresh=True)

    @app.get("/track/{order_id}")
    def track(order_id: str, request: Request, x_tracking_key: str | None = Header(None)):
        if not x_tracking_key and _wants_html(request):
            # A browser has no tracking key: show why, instead of a bare 401 JSON blob.
            body = (f"<div class=lockbox><div class=big>🔒 Locked</div><p>Tracking for order "
                    f"<b>{html.escape(order_id)}</b> needs the TRACKING key, and only an elf holding a live hall pass "
                    "gets Hall Pass to use it. A stolen or rotated key gets <b>HTTP 401</b>.</p></div>")
            return HTMLResponse(_page("Sleigh tracking", "", body), status_code=401)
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

    @app.post("/admin/config")
    def set_config(body: ConfigBody, x_hallpass_admin: str | None = Header(None)):
        check_admin(x_hallpass_admin)
        if body.approval_limit_cents is not None:
            settings["limit"] = max(0, int(body.approval_limit_cents))
        if body.catalog is not None:
            settings["catalog"] = [{"item": str(c["item"])[:60], "amount_cents": int(c["amount_cents"])}
                                   for c in body.catalog]
        return {"ok": True, "approval_limit_cents": settings["limit"], "catalog": settings["catalog"]}

    @app.post("/admin/register-decoy")
    def register_decoy(body: DecoyBody, x_hallpass_admin: str | None = Header(None)):
        check_admin(x_hallpass_admin)
        decoys[body.sha256] = body.label
        return {"ok": True}

    @app.post("/admin/carrier-note")
    def carrier_note(body: NoteBody, x_hallpass_admin: str | None = Header(None)):
        check_admin(x_hallpass_admin)
        notes[body.order_id] = body.note
        return {"ok": True}

    return app


app = create_app()
