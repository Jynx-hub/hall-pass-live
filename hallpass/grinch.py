"""Grinch alarm. Owned by feat/grinch-rotate.

When an elf asks for a key that isn't on its pass, Hall Pass assumes the elf
was hijacked:
  1. revoke that pass and everything under it: each pass's 1Password Environment is
     deleted, children first (PassManager.revoke)
  2. rotate the requested key: a new random value is written to 1Password over stdin
     (`op environment secret edit <NAME> - --environment <id>`) into the source Environment
     and every live pass that still holds it
  3. re-key the store (on_rotate -> POST /admin/rotate), so the old key now gets 401

Rotate at the issuer: for a real virtual card you'd rotate at the card issuer first and write
the issuer's new number to 1Password. In this demo the issuer IS the local North Pole store,
so step 3 is that rotation and there is nothing else to call.

Nothing here prints, logs or returns a value: results carry pass ids, secret names and
HTTP status codes only.
"""
from __future__ import annotations

import secrets
from typing import Callable

from . import config
from .op_client import OpClient
from .passes import PassManager

# Keys we know how to rotate. STORE_LOGIN would need a store password reset.
ROTATABLE = {"CARD", "TRACKING"}


def new_value(secret_name: str) -> str:
    """Fresh demo value, generated at runtime and never printed. FAKE- prefix: it's a demo key."""
    return f"FAKE-ROTATED-{secret_name}-{secrets.token_hex(12)}"


def check_rotation(probe: Callable[[str], int], old_value: str, new_value_: str) -> dict:
    """probe(value) -> HTTP status from the store. Proves the old key is dead and the new one works."""
    old_status, new_status = probe(old_value), probe(new_value_)
    return {"old_status": old_status, "new_status": new_status,
            "ok": old_status == 401 and new_status == 200}


class GrinchAlarm:
    def __init__(self, passes: PassManager, op: OpClient,
                 on_rotate: Callable[[str, str], None]) -> None:
        """on_rotate(key, new_value) re-registers the key with the store (and the Redactor)."""
        self.passes = passes
        self.op = op
        self.on_rotate = on_rotate

    def rotate(self, key: str) -> list[str]:
        """Rotate every secret behind `key`. Returns the secret names rotated.

        Order: 1Password first (the source of truth), then live passes, then the store. If the
        vault write fails nothing else changes, so the store never accepts a key 1Password lacks.
        """
        if key not in ROTATABLE:
            return []
        rotated = []
        for secret_name in config.KEY_SECRETS[key]:
            value = new_value(secret_name)
            self.op.edit_secret(self.passes.source_env_id, secret_name, value)
            for p in self.passes.active_holding(key):
                self.op.edit_secret(p.env_id, secret_name, value)
            self.on_rotate(key, value)
            rotated.append(secret_name)
        return rotated

    def trigger(self, pass_id: str, requested_key: str) -> dict:
        revoked = self.passes.revoke(pass_id)
        rotated = self.rotate(requested_key)
        return {"pass_id": pass_id, "requested_key": requested_key, "revoked": revoked, "rotated": rotated}
