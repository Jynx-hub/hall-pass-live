"""LLM access on Grok (xAI) via the OpenAI SDK. Owned by feat/grok-elves.

The model only ever sees pass ids, task text and redacted tool results.
GuardedLLM checks every outgoing message against the Redactor and refuses to
send if a secret value would leave the broker.

Interface: complete(messages, tools=None, json_mode=False) ->
    {"content": str | None, "tool_calls": [{"id": str, "name": str, "arguments": dict}]}
Tool-call arguments that aren't a JSON object come back as {"__malformed__": True}
(never the raw text); agents/tools.py turns that into a "bad arguments" tool result.
"""
from __future__ import annotations

import json
import os
from typing import Any, Protocol

from hallpass import config
from hallpass.redact import Redactor


class LLM(Protocol):
    def complete(self, messages: list[dict], tools: list[dict] | None = None,
                 json_mode: bool = False) -> dict[str, Any]: ...


class GrokLLM:
    def __init__(self, api_key: str, model: str | None = None, timeout: float = 30) -> None:
        from openai import OpenAI

        self.client = OpenAI(api_key=api_key, base_url=config.GROK_BASE_URL, timeout=timeout, max_retries=1)
        self.model = model or config.grok_model()

    def complete(self, messages, tools=None, json_mode=False):
        kwargs: dict[str, Any] = {"model": self.model, "messages": messages}
        if tools:
            kwargs["tools"] = tools
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        msg = self.client.chat.completions.create(**kwargs).choices[0].message
        calls = []
        for tc in msg.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except ValueError:
                args = None
            if not isinstance(args, dict):
                args = {"__malformed__": True}
            calls.append({"id": tc.id, "name": tc.function.name, "arguments": args})
        return {"content": msg.content, "tool_calls": calls}


class GuardedLLM:
    """Wraps any LLM; refuses to send messages or tool schemas containing a known secret."""

    def __init__(self, inner: LLM, redactor: Redactor) -> None:
        self.inner = inner
        self.redactor = redactor
        self.sent: list[list[dict]] = []
        self.sent_tools: list[list[dict]] = []

    @property
    def model(self) -> str:
        return getattr(self.inner, "model", "unknown")

    def complete(self, messages, tools=None, json_mode=False):
        self.redactor.assert_clean(messages, "model messages")
        self.redactor.assert_clean(tools or [], "model tool schemas")
        self.sent.append(json.loads(json.dumps(messages)))
        self.sent_tools.append(json.loads(json.dumps(tools or [])))
        return self.inner.complete(messages, tools=tools, json_mode=json_mode)


def get_llm(redactor: Redactor) -> GuardedLLM | None:
    """Grok in real mode with XAI_API_KEY set; otherwise None (scripted planner)."""
    key = os.environ.get("XAI_API_KEY")
    if config.is_real() and key:
        return GuardedLLM(GrokLLM(key), redactor)
    return None


def tool_message(call_id: str, result: dict) -> dict:
    return {"role": "tool", "tool_call_id": call_id, "content": json.dumps(result)}


def assistant_tool_calls(calls: list[dict]) -> dict:
    return {"role": "assistant", "content": None, "tool_calls": [
        {"id": c["id"], "type": "function",
         "function": {"name": c["name"], "arguments": json.dumps(c["arguments"])}} for c in calls]}
