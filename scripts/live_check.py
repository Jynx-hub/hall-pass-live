"""Live check for real mode:  make live-check   (HALLPASS_MODE=real)

Prints PASS / FAIL / SKIP per step and never a secret value (names, ids, booleans and
HTTP status codes only). Exits 1 if any step FAILs.

  1  env: op authenticated (OP_SERVICE_ACCOUNT_TOKEN set or `op whoami` ok), XAI_API_KEY, HALLPASS_OP_VAULT, OP_VAULT
  2  create a pass (its own 1Password Environment) and write demo secrets into it
  3  read a secret back and compare (prints match yes/no)
  4  create a sub-pass that is a subset of the parent; a superset is denied
  5  rotate the demo CARD in 1Password; the local demo store (in-process, no network) rejects the
     old key with 401 and accepts the new one
  6  delete everything (parent cascades to the sub-pass) and confirm it's gone from `op environment list`
  7  one live Grok function call via GuardedLLM (prompt holds only a pass id). BILLS a tiny amount;
     set LIVE_CHECK_SKIP_GROK=1 to skip it.
  8  seeded vault (only if HALLPASS_OP_VAULT + HALLPASS_STORE_ITEM are set): log in to the local store
     with STORE_PASSWORD from the source Environment + a TOTP from `op item get --otp`

Steps 2-6 work on a throwaway source Environment, so Santa's Vault is never modified. Anything this
script creates is deleted again in a finally block, even if a step fails.
"""
from __future__ import annotations

import os
import secrets
import sys
import warnings
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
warnings.filterwarnings("ignore", message=".*httpx.*")

from hallpass import config, totp  # noqa: E402
from hallpass.grinch import GrinchAlarm, check_rotation  # noqa: E402
from hallpass.passes import PassManager, SubsetViolation  # noqa: E402
from hallpass.redact import Redactor  # noqa: E402

STEPS = {
    1: "env vars / op auth",
    2: "create pass + write secret",
    3: "read back + compare",
    4: "sub-pass is a subset",
    5: "rotate: old 401, new 200",
    6: "delete all + confirm gone",
    7: "live Grok tool call",
    8: "seeded vault store login",
}


class Recorder:
    """Delegates to an OpClient and remembers every Environment it creates (for cleanup)."""

    def __init__(self, op: Any) -> None:
        self._op = op
        self.created: list[str] = []

    def create_environment(self, name: str) -> str:
        env_id = self._op.create_environment(name)
        self.created.append(env_id)
        return env_id

    def __getattr__(self, name: str) -> Any:
        return getattr(self._op, name)


def local_store():
    """The demo store, in-process (FastAPI TestClient): no port, no network."""
    from fastapi.testclient import TestClient

    from store.app import create_app
    from store.client import StoreClient

    return StoreClient(TestClient(create_app(password=config.FAKE_STORE_PASSWORD, totp_seed=config.FAKE_TOTP_SEED)))


def env_status(op: Any) -> dict[str, bool]:
    whoami = getattr(op, "whoami", None)
    return {
        "OP_SERVICE_ACCOUNT_TOKEN": bool(os.environ.get("OP_SERVICE_ACCOUNT_TOKEN")),
        "op whoami": bool(whoami and whoami()),
        "XAI_API_KEY": bool(os.environ.get("XAI_API_KEY")),
        "HALLPASS_OP_VAULT": bool(os.environ.get("HALLPASS_OP_VAULT")),
        "HALLPASS_STORE_ITEM": bool(os.environ.get("HALLPASS_STORE_ITEM")),
        "OP_VAULT": bool(os.environ.get("OP_VAULT")),
    }


def run_checks(op: Any, env: dict[str, bool], llm: Any = None, store_factory: Callable[[], Any] = local_store,
               out: Callable[[str], None] = print, redactor: Redactor | None = None) -> dict[int, str]:
    """Run every step; returns {step: PASS|FAIL|SKIP}. `op`, `llm` and the store are injectable for tests."""
    red = redactor or Redactor()
    status: dict[int, str] = {}
    rec = Recorder(op)
    ctx: dict[str, Any] = {}

    def report(n: int, result: str, note: str = "") -> None:
        status[n] = result
        out(f"[{result:<4}] {n} {STEPS[n]:<28} {red.scrub(note)}")

    def step(n: int, fn: Callable[[], str], needs: tuple[int, ...] = ()) -> None:
        missing = [m for m in needs if status.get(m) != "PASS"]
        if missing:
            return report(n, "SKIP", f"needs step {', '.join(map(str, missing))}")
        try:
            note = fn()
        except Skip as e:
            return report(n, "SKIP", str(e))
        except Exception as e:  # one failure must not hide the next steps
            return report(n, "FAIL", f"{type(e).__name__}: {e}"[:200])
        report(n, "PASS", note)

    def reveal(env_id: str, name: str) -> str:
        value = op.get_secret(env_id, name)
        red.add(value)
        return value

    # 1 ---------------------------------------------------------------------------------
    def s1() -> str:
        flags = ", ".join(f"{k}={'set' if v else 'unset'}" if k != "op whoami" else f"op whoami={'ok' if v else 'no'}"
                          for k, v in env.items())
        problems = []
        if not (env.get("OP_SERVICE_ACCOUNT_TOKEN") or env.get("op whoami")):
            problems.append("op not authenticated")
        if not env.get("XAI_API_KEY"):
            problems.append("XAI_API_KEY unset")
        if problems:
            raise RuntimeError(f"{'; '.join(problems)} ({flags})")
        return flags

    step(1, s1)
    op_ok = bool(env.get("OP_SERVICE_ACCOUNT_TOKEN") or env.get("op whoami"))

    try:
        # 2 -----------------------------------------------------------------------------
        def s2() -> str:
            if not op_ok:
                raise RuntimeError("op not authenticated")
            tag = secrets.token_hex(4)
            src = rec.create_environment(f"hallpass-livecheck-src-{tag}")
            values = {}
            for name in ("CARD", "TRACKING", "STORE_PASSWORD"):
                values[name] = f"FAKE-LIVECHECK-{name}-{secrets.token_hex(8)}"
                red.add(values[name])
                rec.create_secret(src, name, values[name])
            pm = PassManager(rec, reveal=reveal, source_env_id=src)
            root = pm.issue_root("livecheck elf", {"CARD", "TRACKING"}, {"CARD": 5000}, ttl=600)
            names = rec.list_secrets(root.env_id)
            if names != ["CARD", "TRACKING"]:
                raise RuntimeError(f"pass Environment holds {names}")
            ctx.update(src=src, values=values, pm=pm, root=root)
            return f"pass {root.pass_id} -> Environment {root.env_id}; secrets {names}"

        step(2, s2)

        # 3 -----------------------------------------------------------------------------
        def s3() -> str:
            match = rec.get_secret(ctx["root"].env_id, "CARD") == ctx["values"]["CARD"]
            if not match:
                raise RuntimeError("match: no")
            return "match: yes"

        step(3, s3, needs=(2,))

        # 4 -----------------------------------------------------------------------------
        def s4() -> str:
            pm, root = ctx["pm"], ctx["root"]
            sub = pm.issue_sub(root.pass_id, "livecheck helper", {"TRACKING"}, ttl=300)
            ctx["sub"] = sub
            names = rec.list_secrets(sub.env_id)
            try:
                pm.issue_sub(root.pass_id, "greedy helper", {"CARD", "STORE_LOGIN"})
                denied = False
            except SubsetViolation:
                denied = True
            if names != ["TRACKING"] or not denied:
                raise RuntimeError(f"sub-pass holds {names}; superset denied: {'yes' if denied else 'no'}")
            return f"sub-pass {sub.pass_id} -> Environment {sub.env_id}; holds {names}; superset denied: yes"

        step(4, s4, needs=(2,))

        # 5 -----------------------------------------------------------------------------
        def s5() -> str:
            pm, root, src = ctx["pm"], ctx["root"], ctx["src"]
            store = store_factory()
            old = ctx["values"]["CARD"]
            store.register_key("CARD", old)

            def on_rotate(key: str, value: str) -> None:
                red.add(value)
                store.rotate_key(key, value)

            rotated = GrinchAlarm(pm, rec, on_rotate).rotate("CARD")
            new = reveal(src, "CARD")  # read the new value back FROM 1Password, not from memory
            pass_updated = reveal(root.env_id, "CARD") == new
            status_code, session = store.login(config.FAKE_STORE_PASSWORD, totp.code_for(config.FAKE_TOTP_SEED))
            red.add(session)
            if status_code != 200:
                raise RuntimeError(f"local store login HTTP {status_code}")
            check = check_rotation(lambda v: store.purchase(session, v, f"lc-{secrets.token_hex(3)}",
                                                            "Candy cane bundle", 500)[0], old, new)
            note = (f"rotated {rotated}; old key HTTP {check['old_status']}, new key HTTP {check['new_status']}; "
                    f"live pass updated: {'yes' if pass_updated else 'no'}")
            if not (check["ok"] and new != old and pass_updated):
                raise RuntimeError(note)
            return note

        step(5, s5, needs=(2,))

        # 6 -----------------------------------------------------------------------------
        def s6() -> str:
            revoked = ctx["pm"].revoke(ctx["root"].pass_id)
            rec.delete_environment(ctx["src"])
            remaining = {e["id"] for e in rec.list_environments()} & set(rec.created)
            if ctx["pm"].delete_failures or remaining:
                raise RuntimeError(f"still present: {sorted(remaining)}")
            rec.created.clear()
            return f"revoked {revoked} (cascade); {len(revoked) + 1} Environments gone from op environment list"

        step(6, s6, needs=(2,))
    finally:
        leftovers = list(rec.created)
        for env_id in leftovers:  # best effort; never raise out of cleanup
            try:
                op.delete_environment(env_id)
            except Exception:
                pass
        if leftovers:
            out(f"[INFO] cleanup deleted {len(leftovers)} leftover Environment(s): {leftovers}")

    # 7 -----------------------------------------------------------------------------------
    def s7() -> str:
        if llm is None:
            raise Skip("XAI_API_KEY unset" if not env.get("XAI_API_KEY") else "LIVE_CHECK_SKIP_GROK=1")
        from agents.tools import SCHEMAS

        pass_id = "pass_livecheck_001"
        res = llm.complete([
            {"role": "system", "content": "You are a Hall Pass elf. Act only through the tools."},
            {"role": "user", "content": f"Your job is done. Revoke pass {pass_id}."},
        ], tools=[SCHEMAS["revoke_pass"], SCHEMAS["buy_gift"]])
        names = [c["name"] for c in res.get("tool_calls") or []]
        if not names:
            raise RuntimeError(f"model {getattr(llm, 'model', '?')} made no tool call")
        return f"model {getattr(llm, 'model', '?')}; tool chosen: {names[0]}"

    step(7, s7)

    # 8 -----------------------------------------------------------------------------------
    def s8() -> str:
        if not (env.get("HALLPASS_OP_VAULT") and env.get("HALLPASS_STORE_ITEM")):
            raise Skip("HALLPASS_OP_VAULT / HALLPASS_STORE_ITEM unset (run scripts/seed_demo_vault.py)")
        if not op_ok:
            raise RuntimeError("op not authenticated")
        pw = reveal(op.source_env_id, "STORE_PASSWORD")
        code = op.get_otp(op.store_item)
        red.add(code)
        status_code, session = store_factory().login(pw, code)
        red.add(session)
        if status_code != 200:
            raise RuntimeError(f"store login HTTP {status_code} (do the item's password/TOTP match the store?)")
        return "STORE_PASSWORD from the source Environment + TOTP from op item get --otp: HTTP 200"

    step(8, s8)
    return status


class Skip(Exception):
    pass


def main() -> int:
    from agents.llm import GrokLLM, GuardedLLM
    from hallpass.op_client import RealOpClient

    print(f"Hall Pass live check (mode {config.mode()}; no secret values are printed)")
    if not config.is_real():
        print("note: HALLPASS_MODE is not 'real'; `make live-check` sets it for you")
    op = RealOpClient(os.environ.get("HALLPASS_OP_VAULT", ""), os.environ.get("HALLPASS_STORE_ITEM", ""))
    red = Redactor()
    env = env_status(op)
    key = os.environ.get("XAI_API_KEY")
    llm = GuardedLLM(GrokLLM(key), red) if key and not os.environ.get("LIVE_CHECK_SKIP_GROK") else None
    status = run_checks(op, env, llm=llm, redactor=red)
    counts = {s: list(status.values()).count(s) for s in ("PASS", "FAIL", "SKIP")}
    print(f"\n{counts['PASS']} passed, {counts['FAIL']} failed, {counts['SKIP']} skipped")
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
