"""Hall Pass broker: the only thing that ever touches secret values. Shared (main only).

Elves get a pass_id and three tools: buy, track, request_key. The broker
resolves keys from the pass's 1Password Environment, logs in to the store
(password + TOTP) on the elf's behalf, asks your phone before big purchases,
fires the Grinch alarm on out-of-pass requests, and writes receipts.

Run the dashboard + API:  python -m hallpass.broker   (port 8000)
"""
from __future__ import annotations

import itertools
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import approvals_token, config
from .cards import card
from .events import EventBus
from .grinch import GrinchAlarm
from .ntfy import ApprovalBook, Approver, get_approver
from .op_client import MockOpClient, OpClient, get_op_client
from .passes import KeyNotOnPass, PassError, PassInactive, PassManager, SubsetViolation
from .receipts import Receipts, format_receipt
from .redact import Redactor


class HallPass:
    def __init__(self, store: Any, op: OpClient | None = None, approver: Approver | None = None,
                 db_path: str | None = None, clock: Callable[[], float] = time.time) -> None:
        self.redactor = Redactor()
        self.bus = EventBus(self.redactor)
        self.receipts = Receipts(db_path, self.redactor)
        self.op = op or get_op_client()
        self.passes = PassManager(self.op, clock, reveal=self._reveal)
        self.store = store
        self.approver = approver or get_approver()
        self.book = ApprovalBook()
        self.grinch = GrinchAlarm(self.passes, self.op, self._on_rotate)
        self._sessions: dict[str, str] = {}
        self._old_values: dict[str, str] = {}
        self._preapproved: dict[tuple[str, str], tuple[str, int, str, str]] = {}  # (pass, order) -> (item, cents, signed, via)
        self._orders = itertools.count(1)
        self._approvals = itertools.count(1)
        self._started = False
        self.limit_cents = 5000
        self._decoys: dict[str, str] = {}      # pass_id -> decoy card value (fake, traceable)
        self._loot: str | None = None          # pass_id whose decoy the Grinch walked off with
        self.decoy_state: dict[str, str] = {}  # pass_id -> planted | stolen | tripped
        self.config: dict = {}
        self.redactor.add(approvals_token.get_secret().decode())
        if isinstance(self.op, MockOpClient):
            self.redactor.add(self.op.items[self.op.store_item]["totp_seed"])
        else:  # real mode: the seed lives in 1Password; scrub the copy the demo store is configured with
            from store.app import login_config

            for v in login_config():
                self.redactor.add(v)

    # ---------- plumbing ----------
    def _reveal(self, env_id: str, name: str) -> str:
        value = self.op.get_secret(env_id, name)
        self.redactor.add(value)
        return value

    def log(self, kind: str, actor: str | None, msg: str, pass_id: str | None = None, **detail: Any) -> None:
        self.receipts.record(kind, actor=actor, pass_id=pass_id, msg=msg, **detail)
        self.bus.emit("log", kind=kind, actor=actor, pass_id=pass_id, msg=msg, **detail)

    def say(self, actor: str, msg: str) -> None:
        self.bus.emit("log", kind="say", actor=actor, msg=msg)

    def card(self, card_id: str) -> None:
        self.bus.emit("card", **card(card_id))

    def emit_tree(self) -> None:
        self.bus.emit("tree", passes=self.passes.tree())

    def start(self) -> None:
        """Tell the store which key hashes are valid (it never stores the keys)."""
        if self._started:
            return
        for key in ("CARD", "TRACKING"):
            self.store.register_key(key, self._reveal(self.op.source_env_id, key))
        self._started = True

    def configure(self, cfg: dict) -> None:
        """Apply the control panel's settings: the store's approval limit and catalog."""
        from . import demo_config

        self.config = cfg
        self.limit_cents = cfg["approval_limit_cents"]
        if hasattr(self.store, "configure"):
            self.store.configure(self.limit_cents, demo_config.catalog_for(cfg))
        self.bus.emit("config", **{k: cfg[k] for k in ("approval_limit_cents", "chief_budget_cents",
                                                        "pass_minutes", "grinch_note", "decoys", "wishlist")})

    # ---------- decoys (honeytokens) ----------
    def plant_decoy(self, pass_id: str) -> None:
        """Hide a unique fake card in this pass. Hall Pass never uses it, so any use = a leak from here."""
        value = f"FAKE-DECOY-{secrets.token_hex(6)}"
        self.redactor.add(value)
        self._decoys[pass_id] = value
        self.store.register_decoy(value, label=pass_id)
        self.decoy_state[pass_id] = "planted"
        holder = self._holder(pass_id)
        self.log("decoy_planted", "hall pass", f"hid a decoy card in {holder}'s stocking (only this pass has it)",
                 pass_id)
        self.bus.emit("decoy", pass_id=pass_id, holder=holder, state="planted")

    def grinch_use_decoy(self) -> dict:
        """Live demo button: the Grinch tries the 'card' he stole. The store recognises the decoy."""
        if not self._loot:
            return {"ok": False, "error": "the Grinch hasn't stolen anything yet"}
        pid, value = self._loot, self._decoys[self._loot]
        status, body = self.store.purchase("grinch-has-no-session", value, f"grinch-{secrets.token_hex(3)}",
                                           "Grinch's sled upgrade", 99999)
        detail = str((body or {}).get("detail", "")) if isinstance(body, dict) else ""
        tripped = status == 403 and detail.startswith("decoy_tripped:")
        leaked_from = detail.split(":", 1)[1] if tripped else None
        holder = self._holder(leaked_from) if leaked_from else None
        if tripped:
            self.decoy_state[pid] = "tripped"
            self.log("decoy_tripped", "store", f"DECOY CARD USED by the Grinch ($999.99 sled upgrade blocked). "
                     f"It existed only in {holder}'s pass, so that's exactly where the leak came from.",
                     leaked_from, http_status=status)
        self.bus.emit("decoy", pass_id=pid, holder=holder or self._holder(pid),
                      state="tripped" if tripped else "failed", http_status=status)
        return {"ok": tripped, "http_status": status, "leaked_from": leaked_from, "holder": holder}

    def _on_rotate(self, key: str, new_value: str) -> None:
        self.redactor.add(new_value)
        self.store.rotate_key(key, new_value)  # store swaps the hash; the old key now gets 401

    # ---------- passes ----------
    def issue_root(self, holder: str, keys: set[str], limits: dict[str, int], ttl: float = 900) -> str:
        p = self.passes.issue_root(holder, keys, limits, ttl)
        self.log("pass_issued", "Steven", f"root pass for {holder}: {sorted(keys)}", p.pass_id,
                 keys=sorted(keys), limits=p.limits, ttl=ttl)
        self.emit_tree()
        return p.pass_id

    def issue_sub(self, parent_id: str, holder: str, keys: set[str], limits: dict[str, int] | None = None,
                  ttl: float = 600) -> str:
        parent = self.passes.get(parent_id)
        try:
            p = self.passes.issue_sub(parent_id, holder, keys, limits, ttl)
        except SubsetViolation as e:
            self.log("pass_denied", parent.holder, f"denied sub-pass for {holder}: {e}", parent_id,
                     keys=sorted(keys), limits=limits or {})
            raise
        self.log("pass_issued", parent.holder, f"sub-pass for {holder}: {sorted(keys)}", p.pass_id,
                 parent=parent_id, keys=sorted(keys), limits=p.limits, ttl=ttl)
        self.emit_tree()
        return p.pass_id

    def revoke(self, pass_id: str, by: str = "Steven") -> list[str]:
        ids = self.passes.revoke(pass_id)
        for pid in ids:
            self.log("pass_revoked", by, f"revoked {pid} (1Password Environment deleted)", pid, root=pass_id)
            self._sessions.pop(pid, None)
        self.emit_tree()
        return ids

    def expire_due(self) -> list[str]:
        ids = self.passes.expire_due()
        for pid in ids:
            self.log("pass_expired", "clock", f"{pid} expired (1Password Environment deleted)", pid)
        if ids:
            self.emit_tree()
        return ids

    def _holder(self, pass_id: str) -> str:
        try:
            return self.passes.get(pass_id).holder
        except PassError:
            return "unknown"

    # ---------- store login (elf never sees the password or 2FA code) ----------
    def _session_for(self, pass_id: str) -> str:
        if pass_id in self._sessions:
            return self._sessions[pass_id]
        pw = self.passes.read_secret(pass_id, "STORE_LOGIN")["STORE_PASSWORD"]
        otp = self.op.get_otp(self.op.store_item)
        self.redactor.add(otp)
        status, session = self.store.login(pw, otp)
        if status != 200 or not session:
            raise PassError(f"store login failed ({status})")
        self.redactor.add(session)
        self._sessions[pass_id] = session
        self.log("store_login", "hall pass", f"logged in to the store for {self._holder(pass_id)} "
                 "with password + 2FA from 1Password", pass_id)
        return session

    # ---------- elf tools ----------
    def buy(self, pass_id: str, item: str, amount_cents: int, order_id: str | None = None) -> dict:
        """order_id: an id returned by preapprove() for this pass, item and amount (skips the 2nd buzz)."""
        actor = self._holder(pass_id)
        try:
            p = self.passes.require_active(pass_id)
        except PassError as e:
            self.log("purchase_denied", actor, f"buy refused: {e}", pass_id, item=item, amount_cents=amount_cents)
            return {"ok": False, "error": str(e)}
        if not {"CARD", "STORE_LOGIN"} <= p.keys:
            self.log("purchase_denied", actor, "buy refused: pass can't shop", pass_id, item=item)
            return {"ok": False, "error": "this pass cannot buy"}
        pre = self._preapproved.pop((pass_id, order_id), None) if order_id else None
        if pre is not None and pre[:2] != (item, amount_cents):
            pre = None  # approval was for something else: ask again under a fresh order id
        if pre is None:
            order_id = f"o{next(self._orders):03d}"
        self.log("purchase_request", actor, f"wants {item} for ${amount_cents/100:.2f}", pass_id,
                 order_id=order_id, item=item, amount_cents=amount_cents)
        session = self._session_for(pass_id)
        card_value = self.passes.read_secret(pass_id, "CARD")["CARD"]
        status, body = self.store.purchase(session, card_value, order_id, item, amount_cents)
        approved_by = None
        if status == 402 and pre is not None:
            signed, approved_by = pre[2], pre[3]
            status, body = self.store.purchase(session, card_value, order_id, item, amount_cents, signed)
        if status == 402:
            self.log("store_refused", "store", f"${amount_cents/100:.2f} is over the ${self.limit_cents/100:.2f} limit: "
                     "signed approval required", pass_id, order_id=order_id, http_status=402)
            approval = self.request_approval(pass_id, order_id, item, amount_cents)
            if approval is None:
                return {"ok": False, "order_id": order_id, "error": "approval denied"}
            signed, approved_by = approval
            status, body = self.store.purchase(session, card_value, order_id, item, amount_cents, signed)
        if status != 200:
            self.log("purchase_failed", "store", f"purchase failed ({status})", pass_id,
                     order_id=order_id, http_status=status)
            return {"ok": False, "order_id": order_id, "status": status, "error": str(body.get("detail"))}
        self.log("purchase", "store", f"bought {item} for ${amount_cents/100:.2f}", pass_id,
                 order_id=order_id, item=item, amount_cents=amount_cents, approved_by=approved_by)
        self.bus.emit("purchase", pass_id=pass_id, order_id=order_id, item=item, amount_cents=amount_cents,
                      approved_by=approved_by)
        return {"ok": True, "order_id": order_id, "item": item, "amount_cents": amount_cents,
                "approved_by": approved_by}

    def request_approval(self, pass_id: str, order_id: str, item: str, amount_cents: int,
                         timeout: float = 120) -> tuple[str, str] | None:
        req_id = f"apr{next(self._approvals):03d}"
        holder = self._holder(pass_id)
        info = {"pass_id": pass_id, "holder": holder, "order_id": order_id, "item": item,
                "amount_cents": amount_cents}
        self.book.open(req_id, info)
        self.log("approval_requested", holder, f"phone buzz: approve {item} ${amount_cents/100:.2f}?",
                 pass_id, req_id=req_id, order_id=order_id, amount_cents=amount_cents)
        self.bus.emit("approval_pending", req_id=req_id, **info)
        self.approver.request(req_id, "Hall Pass: approve a gift?",
                              f"{holder} wants '{item}' for ${amount_cents/100:.2f} (order {order_id}).")
        res = self.approver.wait(req_id, self.book, timeout)
        decision = res["decision"] if res else "timeout"
        via = (res or {}).get("via", "-")
        self.bus.emit("approval_resolved", req_id=req_id, decision=decision, via=via)
        self.log("approval_" + ("granted" if decision == "approve" else "denied"), "Steven",
                 f"{decision} via {via}", pass_id, req_id=req_id, order_id=order_id)
        if decision != "approve":
            return None
        signed = approvals_token.mint(order_id, amount_cents)
        self.redactor.add(signed)
        self.log("approval_signed", "hall pass", f"minted HMAC approval for {order_id} "
                 f"(${amount_cents/100:.2f}, expires in 120s)", pass_id, order_id=order_id)
        return signed, via

    def preapprove(self, pass_id: str, item: str, amount_cents: int) -> dict:
        """Ask Steven before buying. The signed token stays here; the caller gets an order id only."""
        actor = self._holder(pass_id)
        try:
            p = self.passes.require_active(pass_id)
        except PassError as e:
            return {"approved": False, "error": str(e)}
        if not {"CARD", "STORE_LOGIN"} <= p.keys:
            return {"approved": False, "error": "this pass cannot buy"}
        order_id = f"o{next(self._orders):03d}"
        self.log("purchase_request", actor, f"asks first: {item} for ${amount_cents/100:.2f}", pass_id,
                 order_id=order_id, item=item, amount_cents=amount_cents)
        approval = self.request_approval(pass_id, order_id, item, amount_cents)
        if approval is None:
            return {"approved": False, "order_id": order_id}
        self._preapproved[(pass_id, order_id)] = (item, amount_cents, *approval)
        return {"approved": True, "order_id": order_id, "via": approval[1]}

    def track(self, pass_id: str, order_id: str) -> dict:
        actor = self._holder(pass_id)
        try:
            tracking = self.passes.read_secret(pass_id, "TRACKING")["TRACKING"]
        except PassError as e:
            self.log("track_denied", actor, f"track refused: {e}", pass_id, order_id=order_id)
            return {"ok": False, "error": str(e)}
        status, body = self.store.track(tracking, order_id)
        self.log("track", actor, f"tracked {order_id}: {status}", pass_id, order_id=order_id, http_status=status)
        return self.redactor.scrub({"ok": status == 200, **body})

    def request_key(self, pass_id: str, key: str) -> dict:
        actor = self._holder(pass_id)
        self.log("key_request", actor, f"asked for the {key} key", pass_id, key=key)
        try:
            p = self.passes.require_active(pass_id)
        except PassError as e:
            return {"granted": False, "error": str(e)}
        if key in p.keys:
            return {"granted": True, "key": key,
                    "note": "Hall Pass uses this key for you; the value never leaves 1Password."}
        # Grinch alarm: remember the pre-rotation value (internally) to prove it dies.
        if key in config.KEY_SECRETS:
            self._old_values[key] = self._reveal(self.op.source_env_id, config.KEY_SECRETS[key][0])
        result = self.grinch.trigger(pass_id, key)
        self.log("grinch_alarm", "hall pass", f"{actor} asked for {key}, which isn't on its pass",
                 pass_id, key=key, revoked=result["revoked"], rotated=result["rotated"])
        for pid in result["revoked"]:
            self.log("pass_revoked", "grinch alarm", f"revoked {pid} (1Password Environment deleted)", pid)
            self._sessions.pop(pid, None)
        for name in result["rotated"]:
            self.log("key_rotated", "grinch alarm", f"rotated {name} in 1Password; store re-keyed", None,
                     key=name)
        self.bus.emit("grinch", **result, holder=actor)
        self.emit_tree()
        if pass_id in self._decoys:
            # Honeypot: the hijacked elf is handed its decoy, so the Grinch thinks he won.
            self._loot = pass_id
            self.decoy_state[pass_id] = "stolen"
            self.log("decoy_taken", "grinch", f"grabbed what looks like Santa's card from {actor}. "
                     "It's the decoy.", pass_id)
            self.bus.emit("decoy", pass_id=pass_id, holder=actor, state="stolen")
        return {"granted": False, "alarm": True, "error": f"{key} is not on your pass. Pass revoked."}

    def replay_old_key(self, key: str, using_pass: str) -> int:
        """Demo: try the pre-rotation key at the store. Returns the HTTP status (expect 401)."""
        old = self._old_values[key]
        if key == "CARD":
            status, _ = self.store.purchase(self._session_for(using_pass), old, "grinch-replay",
                                            "Grinch's sled upgrade", 4999)
        else:
            status, _ = self.store.track(old, "o001")
        self.log("old_key_replayed", "grinch", f"tried the old {key} key: HTTP {status}", None,
                 key=key, http_status=status)
        return status

    def grinch_view(self, pass_id: str) -> dict:
        p = self.passes.get(pass_id)
        view = {"pass_id": pass_id, "status": p.status, "holder": p.holder,
                "got": [f"a pass id: {pass_id} ({p.status})"]
                + (["a 'card number' (a decoy: worthless and traceable)"] if self._loot == pass_id else []),
                "secret_values": 0,
                "keys_usable": sorted(p.keys) if p.status == "active" else []}
        self.bus.emit("grinch_view", **view)
        return view

    def replay_receipts(self) -> list[str]:
        lines = []
        for r in self.receipts.replay():
            line = format_receipt(r)
            lines.append(line)
            self.bus.emit("receipt_replay", id=r["id"], kind=r["kind"], actor=r["actor"],
                          pass_id=r["pass_id"], line=line)
        return lines

    def state(self) -> dict:
        return {"mode": config.mode(), "passes": self.passes.tree(), "pending": self.book.pending()}

    def summary(self, run: int = 0, done: bool = False) -> dict:
        """One-call, plain-JSON picture of the demo for AI agents (no secret values, ever)."""
        events = self.bus.since(0)
        acts = [e for e in events if e["type"] == "act"]
        logs = [e for e in events if e["type"] == "log"]
        passes = []
        for p in self.passes.tree():
            card_cap = (p.get("limits") or {}).get("CARD")
            other = [k for k in p["keys"] if k != "CARD"]
            worst = "nothing (pass is closed)" if p["status"] != "active" else (
                (f"up to ${card_cap/100:.2f} on the card" if "CARD" in p["keys"] else "no money")
                + (f" + {', '.join(other)}" if other else ""))
            passes.append({"pass_id": p["pass_id"], "holder": p["holder"], "status": p["status"],
                           "parent_id": p.get("parent_id"), "keys": p["keys"], "limits": p.get("limits", {}),
                           "worst_case_if_hijacked": worst, "decoy": self.decoy_state.get(p["pass_id"])})
        pending = self.book.pending()
        next_actions = []
        if not acts or done:
            next_actions.append({"method": "POST", "path": "/api/story/start",
                                 "why": "start a run (optional JSON body: settings from /api/demo/presets)"})
        for a in pending:
            next_actions.append({"method": "POST", "path": f"/api/approvals/{a['req_id']}/approve",
                                 "why": f"approve {a.get('item')} (${a.get('amount_cents', 0)/100:.2f}); or /deny"})
        if self._loot and self.decoy_state.get(self._loot) == "stolen":
            next_actions.append({"method": "POST", "path": "/api/grinch/use-decoy",
                                 "why": "the Grinch tries the card he stole: watch the decoy trip"})
        return self.redactor.scrub({
            "what_this_is": "Hall Pass: AI elves get short-lived, shrinking 1Password passes; "
                            "Santa approves big spends; a Grinch attack fails.",
            "mode": config.mode(), "run": run, "finished": done,
            "act": acts[-1]["title"] if acts else None,
            "settings": self.config or None,
            "passes": passes,
            "pending_approvals": pending,
            "recent_events": [f"[{e.get('actor') or '-'}] {e['msg']}" for e in logs[-12:]],
            "next_actions": next_actions,
        })


def build_in_process(db_path: str | None = None, approver: Approver | None = None,
                     op: OpClient | None = None, clock: Callable[[], float] = time.time) -> HallPass:
    """Hall Pass + the demo store in one process (tests, `make demo`)."""
    from store.client import StoreClient, in_process_client

    return HallPass(StoreClient(in_process_client()), op=op, approver=approver, db_path=db_path, clock=clock)


def build_from_env(db_path: str | None = None, approver: Approver | None = None) -> HallPass:
    from store.client import StoreClient, http_client

    return HallPass(StoreClient(http_client()), approver=approver, db_path=db_path)


# ---------------- FastAPI app (dashboard + API) ----------------
LLMS_TXT = """# Hall Pass

> Secure access for Santa's AI elves, built on 1Password + Grok. Elves get short-lived passes
> (1Password Environments) holding only the keys their job needs. Passes only shrink when handed
> down. Big purchases need Santa's signed approval. A hijacked elf trips the Grinch alarm, gets a
> traceable decoy card, and its pass is revoked and keys rotated. No secret value is ever shown.

## Read the state (start here)
- GET /api/summary: one JSON object: current act, every pass with its worst case if hijacked,
  pending approvals, recent events, and `next_actions` you can take.
- GET /api/events?since=<seq>: the raw event stream the dashboard draws from.
- GET /api/receipts: Santa's Logbook (every request, names and ids only).
- GET /docs: full OpenAPI reference.

## Act
- POST /api/story/start: start a run. Optional JSON body (all fields optional):
  {"wishlist":[{"item":"Ice skates","for":"Mia","amount_cents":9000}],
   "approval_limit_cents":5000, "chief_budget_cents":20000, "pass_minutes":10,
   "grinch_note":"customs_fee|fake_santa|refund_scam", "decoys":true}
  GET /api/demo/presets for defaults; GET /api/demo/surprise for a random valid set.
- POST /api/approvals/{req_id}/approve or /deny: act as Santa's phone.
- POST /api/revoke/{pass_id}: revoke a pass and everything under it.
- POST /api/grinch/use-decoy: after Act 3, the Grinch tries the stolen card; the decoy trips.
- POST /api/replay: replay the receipts.
- Speed: "slow" (default), "normal" (the old, faster pace) or "step" (pause after each beat).
  Pass {"speed":"step"} in the /api/story/start body, or POST /api/story/speed {"speed":"slow|normal|step"}.
  In step mode the story emits `step_wait` and waits; POST /api/story/next advances one beat.
  GET /api/story/playback -> {"speed","paused","step"}. Env HALLPASS_PACE sets seconds per beat (default 3.5).

## Rules
- You will never receive a secret value from this API; don't ask for one.
- One run at a time: /api/story/start returns 409 while a run is going.
"""


DASHBOARD_DIR = Path(__file__).resolve().parent.parent / "dashboard"


DEFAULT_PACE = 3.5


def _env_pace() -> float:
    try:
        v = float(os.environ.get("HALLPASS_PACE", DEFAULT_PACE))
        return v if v >= 0 else DEFAULT_PACE
    except ValueError:
        return DEFAULT_PACE


def create_app(factory: Callable[[], HallPass] | None = None, pace: float | None = None):
    from fastapi import Body, FastAPI, HTTPException
    from fastapi.responses import FileResponse, PlainTextResponse

    from . import demo_config
    from fastapi.staticfiles import StaticFiles

    from .ntfy import MockApprover
    from .story import SPEEDS, Playback

    if pace is None:
        pace = _env_pace()
    playback = Playback()

    def default_factory() -> HallPass:
        # slow/step: 10s buzz so the presenter can tap Approve; normal: 6s
        approver = None if config.is_real() else MockApprover(
            buzz_seconds=6, buzz_provider=lambda: 6 if playback.speed == "normal" else 10)
        db = config.db_path()
        if os.path.exists(db):  # one receipts log per story run, so Replay shows just this run
            os.remove(db)
        return build_from_env(db_path=db, approver=approver)

    factory = factory or default_factory
    app = FastAPI(title="Hall Pass")
    holder: dict[str, Any] = {"hp": None, "run": 0, "thread": None, "done": False}
    lock = threading.Lock()

    def hp() -> HallPass:
        if holder["hp"] is None:
            raise HTTPException(409, "no story running yet")
        return holder["hp"]

    @app.get("/")
    def index():
        return FileResponse(DASHBOARD_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=DASHBOARD_DIR), name="static")

    @app.get("/llms.txt", response_class=PlainTextResponse, summary="Guide for AI agents")
    def llms_txt():
        return LLMS_TXT

    @app.get("/api/summary", summary="Everything happening right now, in one JSON call (for AI agents)")
    def summary():
        if holder["hp"] is None:
            return {"what_this_is": "Hall Pass demo. Nothing has run yet.", "run": 0, "finished": False,
                    "next_actions": [{"method": "POST", "path": "/api/story/start", "why": "start a run"}]}
        return hp().summary(run=holder["run"], done=holder["done"])

    @app.get("/api/demo/presets", summary="Default settings, Grinch notes and gift ideas for the control panel")
    def demo_presets():
        return demo_config.presets()

    @app.get("/api/demo/surprise", summary="A random but valid set of settings, so every run looks different")
    def demo_surprise(seed: int | None = None):
        return demo_config.surprise(seed)

    @app.post("/api/grinch/use-decoy", summary="Live demo: the Grinch tries the card he stole (it's a decoy)")
    def use_decoy():
        res = hp().grinch_use_decoy()
        if not res.get("ok") and res.get("error"):
            raise HTTPException(409, res["error"])
        return res

    @app.post("/api/story/start", summary="Start a run; optional JSON body = settings (see /api/demo/presets)")
    def start_story(settings: dict | None = Body(None)):
        from agents.llm import get_llm

        from .story import run_story

        speed = (settings or {}).get("speed")
        if speed is not None and speed not in SPEEDS:
            raise HTTPException(400, f"speed must be one of {', '.join(SPEEDS)}")
        with lock:
            t = holder["thread"]
            if t is not None and t.is_alive():
                raise HTTPException(409, "story already running")
            holder["hp"] = factory()
            holder["run"] += 1
            holder["done"] = False
            h = holder["hp"]
            cfg = demo_config.normalize({k: v for k, v in (settings or {}).items() if k != "speed"})
            playback.reset(speed)

            def runner():
                try:
                    run_story(h, llm=get_llm(h.redactor), pace=pace, cfg=cfg, control=playback)
                except Exception as e:  # surface on the dashboard, never with values
                    h.bus.emit("log", kind="error", actor="story", msg=h.redactor.scrub(f"story failed: {e}"))
                finally:
                    playback.finish()
                    holder["done"] = True

            holder["thread"] = threading.Thread(target=runner, daemon=True)
            holder["thread"].start()
        return {"run": holder["run"], "settings": cfg, "playback": playback.snapshot()}

    @app.post("/api/story/speed", summary="Set playback speed: slow, normal or step")
    def story_speed(body: dict | None = Body(None)):
        try:
            playback.set_speed((body or {}).get("speed"))
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"speed": playback.speed, "paused": playback.paused}

    @app.post("/api/story/next", summary="Step mode: advance the story one beat")
    def story_next():
        playback.next()
        return {"ok": True, "paused": playback.paused}

    @app.get("/api/story/playback", summary="Current playback speed and pause state")
    def story_playback():
        return playback.snapshot()

    @app.get("/api/events")
    def events(since: int = 0):
        if holder["hp"] is None:
            return {"run": 0, "events": [], "playback": playback.snapshot()}
        return {"run": holder["run"], "events": holder["hp"].bus.since(since), "playback": playback.snapshot()}

    @app.get("/api/state")
    def state():
        if holder["hp"] is None:
            return {"mode": config.mode(), "passes": [], "pending": [], "run": 0, "playback": playback.snapshot()}
        return {**hp().state(), "run": holder["run"], "playback": playback.snapshot()}

    @app.post("/api/approvals/{req_id}/{decision}")
    def approve(req_id: str, decision: str):
        if not hp().book.resolve(req_id, decision, via="dashboard"):
            raise HTTPException(404, "no such pending approval")
        return {"ok": True}

    @app.post("/api/revoke/{pass_id}")
    def revoke(pass_id: str):
        try:
            return {"revoked": hp().revoke(pass_id, by="Steven (dashboard)")}
        except PassError as e:
            raise HTTPException(404, str(e))

    @app.get("/api/receipts")
    def receipts():
        return hp().receipts.all()

    @app.post("/api/replay")
    def replay():
        return {"lines": hp().replay_receipts()}

    return app


def main() -> None:
    import uvicorn

    uvicorn.run(create_app(), host="127.0.0.1", port=int(os.environ.get("HALLPASS_PORT", "8000")),
                log_level="warning")


if __name__ == "__main__":
    main()

__all__ = ["HallPass", "build_in_process", "build_from_env", "create_app", "KeyNotOnPass", "PassInactive"]
