"""Chief-of-staff elf: turns the wishlist into a plan. Owned by feat/grok-elves.

With an LLM (Grok) it plans through function calls (plan_gift / finish, plus
request_pass / sub_pass / revoke_pass when it is given its own pass and the broker);
otherwise a deterministic script plans. Either way the plan is validated against
the store catalog, and any LLM failure falls back to the script.
"""
from __future__ import annotations

import json
from typing import Any

from .llm import LLM
from .tools import ElfToolbox, run_tool_loop

SYSTEM = (
    "You are Santa's chief elf. Plan the wishlist: call plan_gift once per wish that is in the catalog, "
    "then finish with a one-sentence summary. You never see keys; Hall Pass holds them."
)
SYSTEM_WITH_PASS = (
    " You hold pass {pass_id}. If helpers need passes, request_pass with only the keys their job needs."
)


def scripted_plan(wishlist: list[dict], catalog: list[dict]) -> dict:
    prices = {c["item"]: c["amount_cents"] for c in catalog}
    gifts = [{"item": w["item"], "amount_cents": prices[w["item"]], "for": w["for"]}
             for w in wishlist if w["item"] in prices]
    return {
        "summary": f"Gift elf buys {len(gifts)} gifts; delivery elf tracks the sleigh.",
        "gifts": gifts,
        "planner": "scripted",
    }


def _from_content(content: str | None, catalog: list[dict]) -> list[dict]:
    """Some replies put the plan in JSON content instead of tool calls; accept that too."""
    try:
        data = json.loads(content or "{}")
    except ValueError:
        return []
    prices = {c["item"]: c["amount_cents"] for c in catalog}
    return [{"item": g["item"], "amount_cents": prices[g["item"]], "for": str(g.get("for", ""))}
            for g in data.get("gifts", []) if isinstance(g, dict) and g.get("item") in prices]


def plan(wishlist: list[dict], catalog: list[dict], llm: LLM | None = None, tools: Any = None,
         pass_id: str | None = None) -> dict:
    """tools/pass_id (the broker and the chief's own pass) are optional; with them the chief may hire helpers."""
    fallback = scripted_plan(wishlist, catalog)
    if llm is None:
        return fallback
    names = ["plan_gift", "finish"]
    system = SYSTEM
    if tools is not None and pass_id:
        names += ["request_pass", "sub_pass", "revoke_pass"]
        system += SYSTEM_WITH_PASS.format(pass_id=pass_id)
    box = ElfToolbox(tools, pass_id or "", names, catalog=catalog)
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps({
            "wishlist": [{"item": w["item"], "for": w["for"]} for w in wishlist],
            "catalog": [{"item": c["item"], "amount_cents": c["amount_cents"]} for c in catalog]})},
    ]
    try:
        loop = run_tool_loop(llm, messages, box)
    except Exception:
        return fallback  # Grok down / key wrong / guard refused: the script still plans
    gifts = box.plan or _from_content(loop.get("content"), catalog)
    if not gifts:
        return fallback
    seen: set[str] = set()
    gifts = [g for g in gifts if not (g["item"] in seen or seen.add(g["item"]))]  # drop repeats
    gifts += [g for g in fallback["gifts"] if g["item"] not in seen]  # every in-catalog wish gets bought
    out = {"summary": box.summary or f"{len(gifts)} gifts planned.", "gifts": gifts, "planner": "grok"}
    if box.issued:
        out["passes"] = list(box.issued)
    return out
