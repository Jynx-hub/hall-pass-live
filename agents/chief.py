"""Chief-of-staff elf: turns the wishlist into a plan. Owned by feat/grok-elves.

With an LLM (Grok) it writes the plan; otherwise a deterministic script does.
Either way the plan is validated against the store catalog, and the chief
asks only for the passes the plan needs.
"""
from __future__ import annotations

import json

from .llm import LLM

SYSTEM = (
    "You are Santa's chief-of-staff elf. Plan how helper elves fulfil a wishlist. "
    "You never see keys or passwords; Hall Pass holds them. Reply as JSON: "
    '{"summary": str, "gifts": [{"item": str, "amount_cents": int, "for": str}]} '
    "using only items from the catalog."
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


def plan(wishlist: list[dict], catalog: list[dict], llm: LLM | None = None) -> dict:
    fallback = scripted_plan(wishlist, catalog)
    if llm is None:
        return fallback
    # TODO(feat/grok-elves): tune prompt; consider structured outputs once grok-4.7 schema support is confirmed.
    try:
        out = llm.complete([
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": json.dumps({"wishlist": wishlist, "catalog": catalog})},
        ], json_mode=True)
        data = json.loads(out["content"] or "{}")
        prices = {c["item"]: c["amount_cents"] for c in catalog}
        gifts = [{"item": g["item"], "amount_cents": prices[g["item"]], "for": g.get("for", "")}
                 for g in data.get("gifts", []) if g.get("item") in prices]
        if not gifts:
            return fallback
        return {"summary": str(data.get("summary", ""))[:300], "gifts": gifts, "planner": "grok"}
    except Exception:
        return fallback
