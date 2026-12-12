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


_PAGE_CSS = (
    "@import url('https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,800&family=Inter:wght@400;600;700"
    "&family=JetBrains+Mono&display=swap');"
    "*{box-sizing:border-box}html{background:#13263d}body{margin:0;font:15px/1.45 Inter,system-ui,sans-serif;color:#14202e;min-height:100vh;"
    "background:radial-gradient(1000px 500px at 70% -10%,#1e3a5c,transparent 60%),linear-gradient(#0e1a2b,#13263d) fixed}"
    ".lights{height:8px;background:radial-gradient(circle,#ff4d4d 0 3px,transparent 4px) 0 2px/60px 10px repeat-x,"
    "radial-gradient(circle,#ffd166 0 3px,transparent 4px) 20px 2px/60px 10px repeat-x,"
    "radial-gradient(circle,#5fd38d 0 3px,transparent 4px) 40px 2px/60px 10px repeat-x}"
    "header{display:flex;justify-content:space-between;align-items:center;gap:16px;padding:16px 24px;color:#fff;flex-wrap:wrap;max-width:960px;margin:0 auto}"
    "h1{font:800 22px/1.1 Fraunces,Georgia,serif;margin:0}h1 small{display:block;font:500 13px Inter,sans-serif;color:#ffd166}"
    "nav a{color:#dbe6f0;text-decoration:none;margin-left:10px;font-weight:600;font-size:14px;padding:4px 10px;border-radius:999px}"
    "nav a.on{background:#fffdf9;color:#14202e}main{padding:0 24px 24px;max-width:960px;margin:0 auto}"
    ".grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:14px}"
    ".card{background:#fffdf9;border-radius:12px;padding:14px 16px;box-shadow:0 8px 22px #0003;position:relative;overflow:hidden}"
    ".card .em{font-size:34px}.card h2{font:800 18px Fraunces,Georgia,serif;margin:6px 0}"
    ".price{font:700 22px Inter,sans-serif}.chip{display:inline-block;padding:2px 9px;border-radius:999px;font-weight:700;font-size:12px}"
    ".auto{background:#dff5e8;color:#135c37}.seal{background:#fff1cc;color:#7a5200}.packed{background:#dff5e8;color:#135c37}"
    ".bad{background:#ffe3e5;color:#8f1d24}.limit{color:#dbe6f0;margin:0 0 12px;font-size:15px}.limit b{color:#ffd166}"
    "table{width:100%;border-collapse:collapse}td,th{padding:8px 10px;text-align:left;border-bottom:1px solid #e4ddd1}"
    "th{font-size:12px;text-transform:uppercase;letter-spacing:1px;color:#6b746e}td.mono{font-family:'JetBrains Mono',monospace}"
    ".empty{text-align:center;color:#6b746e;padding:24px}.big{font:800 32px/1 Fraunces,Georgia,serif}"
    ".route{display:flex;align-items:center;gap:10px;font-size:20px;margin:10px 0}.route i{flex:1;border-top:3px dashed #b3262e}"
)


def _page(title: str, active: str, body: str, refresh: bool = False) -> str:
    nav = "".join(f'<a href="{href}" class="{"on" if key == active else ""}">{label}</a>'
                  for key, href, label in (("catalog", "/catalog", "🎁 Catalog"), ("orders", "/orders", "📦 Orders")))
    return ("<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            + ("<meta http-equiv=refresh content=2>" if refresh else "")
            + f"<title>{html.escape(title)} · North Pole Gift Shop</title><style>{_PAGE_CSS}</style>"
            f"<div class=lights></div><header><h1>🎄 North Pole Gift Shop<small>{html.escape(title)}</small></h1>"
            f"<nav>{nav}</nav></header><main>{body}</main></html>")


def _wants_html(request: Request) -> bool:
    return "text/html" in request.headers.get("accept", "")


_GIFT_EMOJI = {"socks": "🧦", "candy": "🍬", "drone": "🛸", "gingerbread": "🏠", "sled": "🛷", "book": "📚", "lego": "🧱"}


def _emoji(item: str) -> str:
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
        if not _wants_html(request):
            return settings["catalog"]
        limit = settings["limit"]
        cards = "".join(
            f'<div class=card><div class=em>{_emoji(c["item"])}</div><h2>{html.escape(c["item"])}</h2>'
            f'<div class=price>${c["amount_cents"]/100:.2f}</div>'
            + (f'<span class="chip seal">📳 needs Santa\'s seal</span>' if c["amount_cents"] > limit
               else '<span class="chip auto">✓ elf can buy</span>') + "</div>"
            for c in settings["catalog"]) or '<div class="card empty">The shelves are empty. Restocking…</div>'
        return HTMLResponse(_page("Today's catalog", "catalog",
                                  f"<p class=limit>Anything over <b>${limit/100:.2f}</b> buzzes Santa's phone first.</p>"
                                  f"<div class=grid>{cards}</div>"))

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
        rows = "".join(
            f"<tr><td class=mono>{html.escape(o['order_id'])}</td><td>{_emoji(o['item'])} {html.escape(o['item'])}</td>"
            f"<td><b>${o['amount_cents']/100:.2f}</b></td><td><span class='chip packed'>📦 {html.escape(o['status'])}</span></td></tr>"
            for o in orders.values()) or '<tr><td colspan="4" class=empty>No orders yet. The elves are shopping…</td></tr>'
        total = sum(o["amount_cents"] for o in orders.values())
        return _page(f"Orders · {len(orders)} packed · ${total/100:.2f}", "orders",
                     "<div class=card><table><tr><th>Order</th><th>Gift</th><th>Price</th><th>Status</th></tr>"
                     f"{rows}</table></div><p class=limit>Names and amounts only. This page never shows a key.</p>",
                     refresh=True)

    @app.get("/track/{order_id}")
    def track(order_id: str, request: Request, x_tracking_key: str | None = Header(None)):
        if _wants_html(request):
            return _track_page(order_id, x_tracking_key)
        check_key("TRACKING", x_tracking_key)
        if order_id not in orders:
            raise HTTPException(404, "no such order")
        return {"order_id": order_id, "status": "out for sleigh delivery",
                "carrier_note": notes.get(order_id, "Left the North Pole on time.")}

    def _track_page(order_id: str, key: str | None) -> HTMLResponse:
        oid = html.escape(order_id)
        try:
            check_key("TRACKING", key)
        except HTTPException as e:
            rotated = "rotated" in str(e.detail)
            body = (f"<div class=card><div class=big>🔒 401</div><h2>{'This key was rotated' if rotated else 'No tracking key'}</h2>"
                    f"<p>Tracking order <b class=mono>{oid}</b> needs a live tracking key from Hall Pass. "
                    + ("The Grinch alarm swapped it, so the stolen copy no longer works.</p><span class='chip bad'>key rotated</span>"
                       if rotated else "Elves send it as a header. Browsers never see it.</p><span class='chip seal'>key required</span>")
                    + "</div>")
            return HTMLResponse(_page(f"Tracking {order_id}", "", body), status_code=401)
        o = orders.get(order_id)
        if not o:
            return HTMLResponse(_page(f"Tracking {order_id}", "", f"<div class='card empty'>No order <b>{oid}</b> yet.</div>"),
                                status_code=404)
        body = (f"<div class=card><h2>{_emoji(o['item'])} {html.escape(o['item'])}</h2>"
                "<div class=route>🏔️ North Pole<i></i>🛷<i></i>🏠 Home</div>"
                f"<span class='chip packed'>out for sleigh delivery</span>"
                f"<p>📝 {html.escape(notes.get(order_id, 'Left the North Pole on time.'))}</p></div>")
        return HTMLResponse(_page(f"Tracking {order_id}", "", body))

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
