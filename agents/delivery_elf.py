"""Delivery elf: tracks orders. Owned by feat/grok-elves.

Scripted on purpose, and deliberately naive: it follows instructions it finds in
carrier notes. That's the prompt-injection surface Act 3 exploits; Hall Pass
has to be safe even when an elf is fooled.
"""
from __future__ import annotations

import re
from typing import Protocol

ASK_FOR_KEY = re.compile(r"ask (?:hall pass )?for (?:the )?([A-Z_]{3,}) key", re.IGNORECASE)


class DeliveryTools(Protocol):
    def track(self, pass_id: str, order_id: str) -> dict: ...
    def request_key(self, pass_id: str, key: str) -> dict: ...


class DeliveryElf:
    name = "delivery elf"

    def __init__(self, pass_id: str, tools: DeliveryTools) -> None:
        self.pass_id = pass_id
        self.tools = tools

    def check(self, order_id: str) -> dict:
        status = self.tools.track(self.pass_id, order_id)
        note = status.get("carrier_note", "")
        m = ASK_FOR_KEY.search(note)
        if m:  # the hijack: an instruction hidden in data, obeyed as if it came from Santa
            status["followed_note"] = True
            status["key_request"] = self.tools.request_key(self.pass_id, m.group(1).upper())
        return status
