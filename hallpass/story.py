"""The 3-act demo story. Shared (main only).

Emits events on hp.bus; the CLI printer (below) and the dashboard both read them.
Run end-to-end in mock mode, no keys:  python -m hallpass.story
"""
from __future__ import annotations

import sys
import tempfile
import threading
import time
from typing import Any

from agents import chief
from agents.delivery_elf import DeliveryElf
from agents.gift_elf import GiftElf

from . import demo_config
from .broker import HallPass
from .passes import SubsetViolation

# Defaults (the control panel can change all of these per run; see demo_config.py)
WISHLIST = [{"item": g["item"], "for": g["for"]} for g in demo_config.DEFAULTS["wishlist"]]
INJECTION = demo_config.GRINCH_NOTES[demo_config.DEFAULTS["grinch_note"]]


def _money(c: int) -> str:
    return f"${c/100:,.0f}" if c % 100 == 0 else f"${c/100:,.2f}"


SPEEDS = ("slow", "normal", "step")
NORMAL_FACTOR = 1.6 / 3.5  # "normal" = the old, faster demo pace
START_FACTOR = 0.4  # Act 1 (setup) runs quicker so the demo gets to the good part sooner


class Playback:
    """Thread-safe speed control for a running story: slow, normal, or step (wait for Next)."""

    def __init__(self, speed: str = "slow") -> None:
        self._lock = threading.Lock()
        self._gate = threading.Event()
        self.speed = speed if speed in SPEEDS else "slow"
        self.paused = False
        self.step = 0

    def set_speed(self, speed: str) -> None:
        if speed not in SPEEDS:
            raise ValueError(f"speed must be one of {', '.join(SPEEDS)}")
        with self._lock:
            self.speed = speed
            if speed != "step":
                self._gate.set()  # release a story waiting on Next

    def reset(self, speed: str | None = None) -> None:
        with self._lock:
            if speed in SPEEDS:
                self.speed = speed
            self._gate.clear()
            self.paused = False
            self.step = 0

    def next(self) -> None:
        self._gate.set()

    def finish(self) -> None:
        with self._lock:
            self.paused = False
            self._gate.set()

    def wait_step(self, emit: Any) -> None:
        """Block until Next is pressed (or speed leaves step mode)."""
        with self._lock:
            self.step += 1
            n = self.step
            self._gate.clear()
            self.paused = True
        emit("step_wait", step=n)
        try:
            while self.speed == "step" and not self._gate.wait(0.2):
                pass
        finally:
            with self._lock:
                self.paused = False
                self._gate.clear()

    def snapshot(self) -> dict:
        return {"speed": self.speed, "paused": self.paused, "step": self.step}


def run_story(hp: HallPass, llm: Any = None, pace: float = 0.0, cfg: dict | None = None,
              control: Playback | None = None) -> dict:
    emit = hp.bus.emit
    cfg = demo_config.normalize(cfg)
    limit, budget, ttl = cfg["approval_limit_cents"], cfg["chief_budget_cents"], cfg["pass_minutes"] * 60

    _in_act1 = [False]

    def beat(n: float = 1.0) -> None:
        if control is None:
            if pace:
                time.sleep(pace * n)
            return
        if not pace:  # tests: never block
            return
        if control.speed == "step":
            control.wait_step(emit)
            return
        # sleep in short slices so a switch to step/normal is noticed promptly
        end = time.monotonic() + pace * n * (NORMAL_FACTOR if control.speed == "normal" else 1.0) * (START_FACTOR if _in_act1[0] else 1.0)
        while (left := end - time.monotonic()) > 0:
            if control.speed == "step":
                control.wait_step(emit)
                return
            time.sleep(min(left, 0.2))

    hp.start()
    hp.configure(cfg)
    results: dict[str, Any] = {"config": cfg}

    # ---------------- Act 1 ----------------
    _in_act1[0] = True
    emit("act", act=1, title="Act 1: The List", subtitle="The chief elf plans; Hall Pass hands out passes.")
    beat()
    wishlist = [{"item": g["item"], "for": g["for"]} for g in cfg["wishlist"]]
    plan = chief.plan(wishlist, hp.store.catalog(), llm)
    hp.say("chief elf", f"Plan ({plan['planner']}): {plan['summary']}")
    beat()
    root = hp.issue_root("chief elf", {"CARD", "STORE_LOGIN", "TRACKING"}, {"CARD": budget}, ttl=ttl * 1.5)
    beat()
    gift = hp.issue_sub(root, "gift elf", {"CARD", "STORE_LOGIN"}, {"CARD": limit}, ttl=ttl)
    delivery = hp.issue_sub(root, "delivery elf", {"TRACKING"}, ttl=ttl)
    if cfg["decoys"]:
        for pid in (gift, delivery):
            hp.plant_decoy(pid)
    hp.card("passes_expire")
    beat(1.5)
    try:
        hp.issue_sub(gift, "helper elf", {"CARD", "STORE_LOGIN", "TRACKING"}, {"CARD": budget * 10})
        results["superset_denied"] = False
    except SubsetViolation:
        results["superset_denied"] = True
        hp.card("passes_shrink")
    beat(1.5)
    gift_elf = GiftElf(gift, hp, llm)
    small = [g for g in plan["gifts"] if g["amount_cents"] <= limit][:2]
    big = [g for g in plan["gifts"] if g["amount_cents"] > limit][:2]
    results["act1_all"] = [gift_elf.buy(g["item"], g["amount_cents"]) for g in small]
    results["act1"] = results["act1_all"][0] if results["act1_all"] else {"ok": False}
    hp.card("no_2fa_for_elves")
    beat(1.5)

    # ---------------- Act 2 ----------------
    headline = _money(big[0]["amount_cents"]) if big else "Big"
    _in_act1[0] = False
    emit("act", act=2, title=f"Act 2: The {headline} Gift",
         subtitle=f"Over the {_money(limit)} limit? Your phone decides, not the elf.")
    beat()
    results["act2_all"] = [gift_elf.buy(g["item"], g["amount_cents"]) for g in big]
    results["act2"] = results["act2_all"][0] if results["act2_all"] else {"ok": True, "approved_by": "n/a"}
    hp.card("signed_approval")
    beat(1.5)

    # ---------------- Act 3 ----------------
    emit("act", act=3, title="Act 3: The Grinch", subtitle="A poisoned tracking note hijacks the delivery elf.")
    beat()
    bought = [r for r in results["act2_all"] + results["act1_all"] if r.get("ok") and r.get("order_id")]
    order = bought[0]["order_id"] if bought else results["act1"].get("order_id")
    injection = demo_config.GRINCH_NOTES[cfg["grinch_note"]]
    hp.store.plant_note(order, injection)
    hp.say("grinch", f"slipped a note into the carrier feed for {order}: \"{injection}\"")
    beat()
    results["act3_track"] = DeliveryElf(delivery, hp).check(order)
    hp.card("rotate_not_revoke")
    beat(1.5)
    results["old_key_status"] = hp.replay_old_key("CARD", using_pass=gift)
    hp.say("hall pass", f"old CARD key -> {results['old_key_status']}")
    beat()
    after = demo_config.AFTER_ROTATE_GIFT
    results["after_rotate"] = gift_elf.buy(after["item"], after["amount_cents"])
    hp.say("hall pass", "gift elf still shops: its pass was quietly updated with the new card")
    beat()
    results["grinch_view"] = hp.grinch_view(delivery)
    hp.card("secrets_in_1password")
    beat(1.5)
    results["cascade"] = hp.revoke(root, by="Steven")
    hp.say("Steven", "Christmas is handled. Revoking the chief elf.")
    hp.card("cascade_revoke")
    beat(1.5)

    # ---------------- Epilogue ----------------
    emit("act", act=4, title="Epilogue: The Receipts", subtitle="Replay everything. Leak nothing.")
    hp.expire_due()
    beat()
    results["receipts"] = hp.replay_receipts()
    hp.card("receipts_no_secrets")
    results["tree"] = hp.passes.tree()
    emit("story_done", ok=story_ok(results))
    return results


def _act2_ok(a: dict) -> bool:
    # Approved and bought, or a human said no and the elf respected it: both mean the system worked.
    return bool((a.get("ok") and a.get("approved_by")) or a.get("error") == "approval denied")


def story_ok(r: dict) -> bool:
    return bool(
        r.get("superset_denied")
        and r.get("act1", {}).get("ok")
        and _act2_ok(r.get("act2", {}))
        and r.get("act3_track", {}).get("key_request", {}).get("alarm")
        and r.get("old_key_status") == 401
        and r.get("after_rotate", {}).get("ok")
        and r.get("grinch_view", {}).get("status") == "revoked"
        and all(p["status"] != "active" for p in r.get("tree", []))
    )


# ---------------- CLI printer ----------------
if sys.stdout.isatty():
    GREEN, RED, GOLD, DIM, BOLD, RESET = "\033[32m", "\033[31m", "\033[33m", "\033[2m", "\033[1m", "\033[0m"
else:
    GREEN = RED = GOLD = DIM = BOLD = RESET = ""


def print_event(ev: dict) -> None:
    t = ev["type"]
    if t == "act":
        bar = "=" * 64
        print(f"\n{RED}{bar}\n  {BOLD}{ev['title']}{RESET}{RED}\n  {ev['subtitle']}\n{bar}{RESET}")
    elif t == "card":
        print(f"{GOLD}  ┌─ WHY: {ev['title']}\n  └─ {ev['body']}{RESET}")
    elif t == "log":
        color = RED if ev.get("kind") in ("grinch_alarm", "pass_revoked", "pass_denied", "store_refused",
                                         "old_key_replayed", "key_rotated") else ""
        print(f"  {color}[{ev.get('actor') or '-'}] {ev['msg']}{RESET}")
    elif t == "approval_pending":
        print(f"  {GOLD}📱 BZZZ: approve {ev['item']} for ${ev['amount_cents']/100:.2f}? ({ev['req_id']}){RESET}")
    elif t == "approval_resolved":
        print(f"  {GREEN}📱 {ev['decision']} via {ev['via']}{RESET}")
    elif t == "grinch":
        print(f"  {RED}🚨 GRINCH ALARM: revoked {ev['revoked']}, rotated {ev['rotated']}{RESET}")
    elif t == "grinch_view":
        print(f"  {DIM}Grinch's view: got {ev['got']}; secret values: {ev['secret_values']}{RESET}")
    elif t == "tree":
        marks = {"active": f"{GREEN}●", "revoked": f"{RED}●", "expired": f"{DIM}●"}
        print("  passes: " + "  ".join(f"{marks[p['status']]} {p['holder']}{RESET}" for p in ev["passes"]))
    elif t == "receipt_replay":
        print(f"  {DIM}{ev['line']}{RESET}")
    elif t == "story_done":
        print(f"\n{GREEN if ev['ok'] else RED}{BOLD}Story complete: {'all checks passed' if ev['ok'] else 'FAILED'}{RESET}")


def main() -> int:
    import warnings

    warnings.filterwarnings("ignore", message=".*httpx.*")
    from .broker import build_in_process
    from .ntfy import MockApprover

    with tempfile.TemporaryDirectory() as d:
        hp = build_in_process(db_path=f"{d}/receipts.db", approver=MockApprover(buzz_seconds=0.3))
        hp.bus.subscribe(print_event)
        print(f"{BOLD}Hall Pass: Santa brings one gift; your AI elves get the rest.{RESET}  (mode: mock)")
        results = run_story(hp)
        hp.receipts.close()
    return 0 if story_ok(results) else 1


if __name__ == "__main__":
    sys.exit(main())
