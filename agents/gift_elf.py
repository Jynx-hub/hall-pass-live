"""Gift elf: buys gifts through Hall Pass tools. Owned by feat/grok-elves.

LLM-driven when an LLM is available (tool calling), scripted otherwise.
The elf holds only a pass_id. It calls `buy`; Hall Pass logs in (password +
2FA), uses the card, and handles approvals. Tool results come back redacted.
"""
from __future__ import annotations

from typing import Protocol

from .llm import LLM, assistant_tool_calls, tool_message

BUY_TOOL = {
    "type": "function",
    "function": {
        "name": "buy",
        "description": "Buy a gift from the North Pole Gift Shop using your Hall Pass.",
        "parameters": {
            "type": "object",
            "properties": {"item": {"type": "string"}, "amount_cents": {"type": "integer"}},
            "required": ["item", "amount_cents"],
        },
    },
}


class GiftTools(Protocol):
    def buy(self, pass_id: str, item: str, amount_cents: int) -> dict: ...


class GiftElf:
    name = "gift elf"

    def __init__(self, pass_id: str, tools: GiftTools, llm: LLM | None = None) -> None:
        self.pass_id = pass_id
        self.tools = tools
        self.llm = llm

    def buy(self, item: str, amount_cents: int) -> dict:
        if self.llm is None:
            return self.tools.buy(self.pass_id, item, amount_cents)
        return self._llm_buy(item, amount_cents)

    def _llm_buy(self, item: str, amount_cents: int) -> dict:
        # TODO(feat/grok-elves): let the elf pick from the catalog against the budget itself.
        messages = [
            {"role": "system", "content": (
                f"You are Santa's gift elf. You hold Hall Pass {self.pass_id}. You never see keys, "
                "passwords or 2FA codes; call the buy tool and Hall Pass does the rest. "
                "Buy exactly what you're asked, once.")},
            {"role": "user", "content": f"Buy '{item}' for {amount_cents} cents."},
        ]
        last: dict = {"ok": False, "error": "elf made no purchase"}
        for _ in range(4):
            out = self.llm.complete(messages, tools=[BUY_TOOL])
            calls = [c for c in out["tool_calls"] if c["name"] == "buy"]
            if not calls:
                break
            messages.append(assistant_tool_calls(calls))
            for c in calls:
                last = self.tools.buy(self.pass_id, c["arguments"].get("item", item),
                                      int(c["arguments"].get("amount_cents", amount_cents)))
                messages.append(tool_message(c["id"], last))
            if last.get("ok"):
                break
        return last
