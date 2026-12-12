"""Gift elf: buys gifts through Hall Pass tools. Owned by feat/grok-elves.

LLM-driven when an LLM is available (function calling: buy_gift, ask_approval,
list_catalog), scripted otherwise. The elf holds only a pass_id; Hall Pass logs
in (password + 2FA), uses the card, and handles approvals. Tool results come back
redacted. If the model errors or never buys, the elf falls back to the script, but
never after a purchase already happened (no double buys).
"""
from __future__ import annotations

from typing import Protocol

from .llm import LLM
from .tools import ElfToolbox, run_tool_loop

SYSTEM = (
    "You are Santa's gift elf holding Hall Pass {pass_id}. You never see keys, passwords or 2FA codes; "
    "buy_gift does the work. Buy the requested gift once, at the catalog price, within budget. "
    "If buy_gift reports an error, don't retry the same call."
)


class GiftTools(Protocol):
    def buy(self, pass_id: str, item: str, amount_cents: int) -> dict: ...


class GiftElf:
    name = "gift elf"
    TOOLS = ["buy_gift", "ask_approval", "list_catalog"]

    def __init__(self, pass_id: str, tools: GiftTools, llm: LLM | None = None,
                 catalog: list[dict] | None = None) -> None:
        self.pass_id = pass_id
        self.tools = tools
        self.llm = llm
        self.catalog = catalog

    def _catalog(self) -> list[dict]:
        if self.catalog is None:
            store = getattr(self.tools, "store", None)
            self.catalog = store.catalog() if store is not None else []
        return self.catalog

    def buy(self, item: str, amount_cents: int) -> dict:
        """Buy one named item for (at most) amount_cents."""
        if self.llm is None:
            return self.tools.buy(self.pass_id, item, amount_cents)
        return self._llm_run(f"Buy '{item}' (budget {amount_cents} cents).", amount_cents,
                             fallback=(item, amount_cents))

    def shop(self, wish: str, budget_cents: int) -> dict:
        """Let the elf pick a catalog item for a wish, within budget (LLM only; scripted picks the priciest fit)."""
        if self.llm is None:
            fits = [c for c in self._catalog() if c["amount_cents"] <= budget_cents]
            if not fits:
                return {"ok": False, "error": "nothing in the catalog fits the budget"}
            pick = max(fits, key=lambda c: c["amount_cents"])
            return self.tools.buy(self.pass_id, pick["item"], pick["amount_cents"])
        return self._llm_run(f"Pick one catalog gift for: {wish}. Budget {budget_cents} cents. "
                             "Check list_catalog, then buy it.", budget_cents)

    def _llm_run(self, task: str, budget_cents: int, fallback: tuple[str, int] | None = None) -> dict:
        box = ElfToolbox(self.tools, self.pass_id, self.TOOLS, catalog=self._catalog(), budget_cents=budget_cents)
        messages = [{"role": "system", "content": SYSTEM.format(pass_id=self.pass_id)},
                    {"role": "user", "content": task}]
        try:
            run_tool_loop(self.llm, messages, box, stop_when=lambda b: any(p.get("ok") for p in b.purchases))
        except Exception:
            pass  # Grok down / guard refused: fall through to the scripted path below if nothing was bought
        bought = [p for p in box.purchases if p.get("ok")]
        if bought:
            return {**bought[-1], "driver": "grok"}
        if box.purchases:  # the model did try, and Hall Pass said no (denied, limit, ...): report that
            return {**box.purchases[-1], "driver": "grok"}
        if fallback is None:
            return {"ok": False, "error": "elf made no purchase", "driver": "grok"}
        return {**self.tools.buy(self.pass_id, *fallback), "driver": "scripted-fallback"}
