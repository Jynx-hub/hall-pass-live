"""Elf tools for Grok function calling. Owned by feat/grok-elves.

Each elf gets an ElfToolbox bound to ITS OWN pass id. The model passes ids, item
names, holder names and amounts; the toolbox calls the Hall Pass broker and returns
a small, redacted result (pass ids, order ids, statuses). No tool ever returns a
secret value, and GuardedLLM re-checks every message before it leaves.

run_tool_loop() drives one conversation: model -> tool calls -> results -> model,
capped at max_steps, tolerant of unknown tools and malformed arguments.
"""
from __future__ import annotations

from typing import Any, Callable

from .llm import LLM, assistant_tool_calls, tool_message

MAX_STEPS = 8
KEY_NAMES = ["CARD", "STORE_LOGIN", "TRACKING"]


def _fn(name: str, description: str, props: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": props, "required": required}}}


_KEYS = {"type": "array", "items": {"type": "string", "enum": KEY_NAMES}}
_CENTS = {"type": "integer", "minimum": 0}

SCHEMAS: dict[str, dict] = {
    "request_pass": _fn("request_pass", "Hire a helper: Hall Pass issues a sub-pass under YOUR pass. Keys must "
                        "be a subset of yours; the limit can't exceed yours.",
                        {"holder": {"type": "string"}, "keys": _KEYS, "limit_cents": _CENTS}, ["holder", "keys"]),
    "sub_pass": _fn("sub_pass", "Issue a sub-pass under a pass you hold or one you issued.",
                    {"parent_pass_id": {"type": "string"}, "holder": {"type": "string"}, "keys": _KEYS,
                     "limit_cents": _CENTS}, ["parent_pass_id", "holder", "keys"]),
    "revoke_pass": _fn("revoke_pass", "Revoke a pass you issued (and everything under it).",
                       {"pass_id": {"type": "string"}}, ["pass_id"]),
    "buy_gift": _fn("buy_gift", "Buy a catalog item with your pass. Over-$50 purchases ask Steven's phone.",
                    {"item": {"type": "string"}, "amount_cents": _CENTS,
                     "order_id": {"type": "string", "description": "from ask_approval, if you asked first"}},
                    ["item", "amount_cents"]),
    "ask_approval": _fn("ask_approval", "Ask Steven to approve a purchase before buying. Returns an order_id "
                        "to pass to buy_gift.",
                        {"item": {"type": "string"}, "amount_cents": _CENTS}, ["item", "amount_cents"]),
    "list_catalog": _fn("list_catalog", "List the store catalog (item, amount_cents).", {}, []),
    "plan_gift": _fn("plan_gift", "Add one catalog item to the plan.",
                     {"item": {"type": "string"}, "for": {"type": "string"}}, ["item", "for"]),
    "finish": _fn("finish", "Finish with a one-sentence summary.", {"summary": {"type": "string"}}, ["summary"]),
}

_TYPES = {"string": str, "integer": int, "array": list}


class BadArgs(ValueError):
    pass


def check_args(name: str, args: Any) -> dict:
    """Validate/coerce arguments against the tool schema. Raises BadArgs (message has no values)."""
    if not isinstance(args, dict) or args.get("__malformed__"):
        raise BadArgs("arguments were not a JSON object")
    params = SCHEMAS[name]["function"]["parameters"]
    out = {}
    for k in params["required"]:
        if k not in args:
            raise BadArgs(f"missing {k}")
    for k, spec in params["properties"].items():
        if k not in args or args[k] is None:
            continue
        v = args[k]
        if spec["type"] == "integer" and isinstance(v, str) and v.strip().lstrip("-").isdigit():
            v = int(v)
        if spec["type"] == "integer" and isinstance(v, float) and v.is_integer():
            v = int(v)
        if not isinstance(v, _TYPES[spec["type"]]) or (spec["type"] == "integer" and isinstance(v, bool)):
            raise BadArgs(f"{k} must be {spec['type']}")
        if spec["type"] == "integer" and v < spec.get("minimum", v):
            raise BadArgs(f"{k} must be >= {spec['minimum']}")
        if spec["type"] == "array":
            allowed = spec["items"].get("enum")
            if allowed and not all(isinstance(x, str) and x in allowed for x in v):
                raise BadArgs(f"{k} must be from {allowed}")
        out[k] = v
    return out


class ElfToolbox:
    """Tools bound to one elf's pass. `hp` is the HallPass broker (or any object with its methods)."""

    def __init__(self, hp: Any, pass_id: str, names: list[str], catalog: list[dict] | None = None,
                 budget_cents: int | None = None) -> None:
        self.hp = hp
        self.pass_id = pass_id
        self.names = names
        self.catalog = catalog or []
        self.budget_cents = budget_cents
        self.issued: list[str] = []      # pass ids this elf created (it may revoke only these)
        self.purchases: list[dict] = []  # broker results of buy_gift calls
        self.plan: list[dict] = []
        self.summary: str | None = None

    def schemas(self) -> list[dict]:
        return [SCHEMAS[n] for n in self.names]

    def _scrub(self, result: dict) -> dict:
        red = getattr(self.hp, "redactor", None)
        return red.scrub(result) if red is not None else result

    def dispatch(self, call: dict) -> dict:
        name = call.get("name")
        if name not in self.names:
            return {"ok": False, "error": f"unknown tool {str(name)[:40]}"}
        try:
            args = check_args(name, call.get("arguments"))
        except BadArgs as e:
            return {"ok": False, "error": f"bad arguments: {e}"}
        try:
            return self._scrub(getattr(self, "_t_" + name)(**args))
        except Exception as e:  # tool failures go back to the model as a short, scrubbed error
            return self._scrub({"ok": False, "error": f"{type(e).__name__}: {e}"[:200]})

    # ----- pass tools -----
    def _issue(self, parent: str, holder: str, keys: list[str], limit_cents: int | None) -> dict:
        if parent != self.pass_id and parent not in self.issued:
            return {"ok": False, "error": "you can only issue under your own pass or ones you issued"}
        limits = {"CARD": limit_cents} if limit_cents is not None and "CARD" in keys else None
        from hallpass.passes import PassError

        try:
            pid = self.hp.issue_sub(parent, holder, set(keys), limits)
        except PassError as e:
            return {"ok": False, "error": f"denied: {e}"}
        self.issued.append(pid)
        return {"ok": True, "pass_id": pid, "keys": sorted(keys)}

    def _t_request_pass(self, holder: str, keys: list[str], limit_cents: int | None = None) -> dict:
        return self._issue(self.pass_id, holder, keys, limit_cents)

    def _t_sub_pass(self, parent_pass_id: str, holder: str, keys: list[str], limit_cents: int | None = None) -> dict:
        return self._issue(parent_pass_id, holder, keys, limit_cents)

    def _t_revoke_pass(self, pass_id: str) -> dict:
        if pass_id not in self.issued:
            return {"ok": False, "error": "you can only revoke passes you issued"}
        return {"ok": True, "revoked": self.hp.revoke(pass_id, by=self.hp._holder(self.pass_id))}

    # ----- shopping tools -----
    def _price_check(self, item: str, amount_cents: int) -> str | None:
        prices = {c["item"]: c["amount_cents"] for c in self.catalog}
        if prices and item not in prices:
            return "not in the catalog"
        if prices and amount_cents != prices[item]:
            return f"price is {prices[item]} cents"
        if self.budget_cents is not None and amount_cents > self.budget_cents:
            return f"over your budget of {self.budget_cents} cents"
        return None

    def _t_buy_gift(self, item: str, amount_cents: int, order_id: str | None = None) -> dict:
        problem = self._price_check(item, amount_cents)
        if problem:
            return {"ok": False, "error": problem}
        r = self.hp.buy(self.pass_id, item, amount_cents, order_id=order_id) if order_id \
            else self.hp.buy(self.pass_id, item, amount_cents)
        self.purchases.append(r)
        return {k: r[k] for k in ("ok", "order_id", "item", "amount_cents", "approved_by", "status", "error")
                if k in r}

    def _t_ask_approval(self, item: str, amount_cents: int) -> dict:
        problem = self._price_check(item, amount_cents)
        if problem:
            return {"approved": False, "error": problem}
        r = self.hp.preapprove(self.pass_id, item, amount_cents)
        return {k: r[k] for k in ("approved", "order_id", "via", "error") if k in r}

    def _t_list_catalog(self) -> dict:
        return {"ok": True, "catalog": [{"item": c["item"], "amount_cents": c["amount_cents"]} for c in self.catalog]}

    # ----- planning tools -----
    def _t_plan_gift(self, item: str, **kw: Any) -> dict:
        prices = {c["item"]: c["amount_cents"] for c in self.catalog}
        if item not in prices:
            return {"ok": False, "error": "not in the catalog"}
        self.plan.append({"item": item, "amount_cents": prices[item], "for": str(kw.get("for", ""))[:60]})
        return {"ok": True, "planned": len(self.plan)}

    def _t_finish(self, summary: str) -> dict:
        self.summary = summary[:300]
        return {"ok": True}


def run_tool_loop(llm: LLM, messages: list[dict], toolbox: ElfToolbox, max_steps: int = MAX_STEPS,
                  stop_when: Callable[[ElfToolbox], bool] | None = None) -> dict:
    """Model <-> tools until the model stops calling tools, `finish` is called, stop_when() is true,
    or max_steps model calls have been made. Returns {"content","steps","capped","trace"}."""
    trace: list[dict] = []
    for step in range(1, max_steps + 1):
        out = llm.complete(messages, tools=toolbox.schemas())
        calls = [c for c in (out.get("tool_calls") or []) if isinstance(c, dict) and c.get("id")]
        if not calls:
            return {"content": out.get("content"), "steps": step, "capped": False, "trace": trace}
        messages.append(assistant_tool_calls(calls))
        for c in calls:
            result = toolbox.dispatch(c)
            messages.append(tool_message(c["id"], result))
            trace.append({"name": c.get("name"), "ok": bool(result.get("ok", result.get("approved")))})
        if toolbox.summary is not None or (stop_when and stop_when(toolbox)):
            return {"content": None, "steps": step, "capped": False, "trace": trace}
    return {"content": None, "steps": max_steps, "capped": True, "trace": trace}
