"""Grinch alarm. Owned by feat/grinch-rotate.

When an elf asks for a key that isn't on its pass, Hall Pass assumes the elf
was hijacked:
  1. revoke that pass (and everything under it)
  2. rotate the requested key: new random value written to 1Password over stdin
     (into the source Environment and every live pass that still holds it)
  3. tell the store the new key hash, so the old key now gets 401
"""
from __future__ import annotations

import secrets
from typing import Callable

from . import config
from .op_client import OpClient
from .passes import PassManager

# Keys we know how to rotate. STORE_LOGIN would need a store password reset.
ROTATABLE = {"CARD", "TRACKING"}


def new_value(key: str) -> str:
    # TODO(feat/grinch-rotate): in real mode, rotate at the issuer (virtual card API) first.
    return f"{key}-ROTATED-{secrets.token_hex(12)}"


class GrinchAlarm:
    def __init__(self, passes: PassManager, op: OpClient,
                 on_rotate: Callable[[str, str], None]) -> None:
        """on_rotate(key, new_value) re-registers the key with the store (and the Redactor)."""
        self.passes = passes
        self.op = op
        self.on_rotate = on_rotate

    def rotate(self, key: str) -> list[str]:
        """Rotate every secret behind `key`. Returns the secret names rotated."""
        if key not in ROTATABLE:
            return []
        rotated = []
        for secret_name in config.KEY_SECRETS[key]:
            value = new_value(secret_name)
            self.on_rotate(key, value)  # register with redactor first, then store
            self.op.edit_secret(self.op.source_env_id, secret_name, value)
            for p in self.passes.active_holding(key):
                self.op.edit_secret(p.env_id, secret_name, value)
            rotated.append(secret_name)
        return rotated

    def trigger(self, pass_id: str, requested_key: str) -> dict:
        revoked = self.passes.revoke(pass_id)
        rotated = self.rotate(requested_key)
        return {"pass_id": pass_id, "requested_key": requested_key, "revoked": revoked, "rotated": rotated}
