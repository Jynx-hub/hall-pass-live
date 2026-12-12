"""Seed 1Password for real mode. Run by Steven, by hand, with `op` already signed in
(or OP_SERVICE_ACCOUNT_TOKEN exported). Tests never run this.

    .venv/bin/python scripts/seed_demo_vault.py

Idempotent. Creates (or reuses) with FAKE demo values only:
  * vault  OP_VAULT (default "Hall Pass Demo")
  * item   "North Pole Store"  (Login: santa@northpole.example / FAKE_STORE_PASSWORD + TOTP seeded with
           FAKE_TOTP_SEED, so `op item get --otp` yields codes the local demo store accepts)
  * item   "North Pole Card"   (Credit Card, number FAKE_CARD)
  * Environment "Santa's Vault" holding CARD / TRACKING / STORE_PASSWORD. Re-running resets them to the
    fake values (undoing any Grinch rotation from an earlier demo run).

Item JSON comes from `op item template get <category>`, is edited here in Python and piped to
`op item create --vault <vault> -` on stdin, so no value is ever on argv. Prints ids and names only.
"""
from __future__ import annotations

import json
import sys
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hallpass import config  # noqa: E402
from hallpass.op_client import OpError, RealOpClient, parse_env_id  # noqa: E402

STORE_ITEM = "North Pole Store"
CARD_ITEM = "North Pole Card"
SOURCE_ENV = "Santa's Vault"
MASTER = {"CARD": config.FAKE_CARD, "TRACKING": config.FAKE_TRACKING, "STORE_PASSWORD": config.FAKE_STORE_PASSWORD}


def otp_uri(seed: str = config.FAKE_TOTP_SEED) -> str:
    label = urllib.parse.quote(f"{STORE_ITEM}:{config.STORE_USERNAME}")
    return f"otpauth://totp/{label}?secret={seed}&issuer={urllib.parse.quote(STORE_ITEM)}"


def _set_field(item: dict, value: str, ids: tuple[str, ...] = (), purposes: tuple[str, ...] = (),
               types: tuple[str, ...] = (), new: dict | None = None) -> None:
    """Set the first template field matching id/purpose/type; append `new` if none matches."""
    fields = item.setdefault("fields", [])
    for f in fields:
        if f.get("id") in ids or f.get("purpose") in purposes or f.get("type") in types:
            f["value"] = value
            return
    if new is not None:
        fields.append({**new, "value": value})


def build_login_item(template: dict) -> dict:
    item = json.loads(json.dumps(template))
    item["title"] = STORE_ITEM
    _set_field(item, config.STORE_USERNAME, ids=("username",), purposes=("USERNAME",),
               new={"id": "username", "type": "STRING", "purpose": "USERNAME", "label": "username"})
    _set_field(item, config.FAKE_STORE_PASSWORD, ids=("password",), purposes=("PASSWORD",),
               new={"id": "password", "type": "CONCEALED", "purpose": "PASSWORD", "label": "password"})
    _set_field(item, otp_uri(), types=("OTP",),
               new={"id": "one-time password", "type": "OTP", "label": "one-time password"})
    return item


def build_card_item(template: dict) -> dict:
    item = json.loads(json.dumps(template))
    item["title"] = CARD_ITEM
    _set_field(item, config.FAKE_CARD, ids=("ccnum",), types=("CREDIT_CARD_NUMBER",),
               new={"id": "ccnum", "type": "CREDIT_CARD_NUMBER", "label": "number"})
    _set_field(item, "Santa Claus (demo)", ids=("cardholder",))
    return item


def build_password_item(template: dict) -> dict:
    """Fallback if the Credit Card category rejects the obviously-fake number."""
    item = json.loads(json.dumps(template))
    item["title"] = CARD_ITEM
    _set_field(item, config.FAKE_CARD, ids=("password",), purposes=("PASSWORD",),
               new={"id": "password", "type": "CONCEALED", "purpose": "PASSWORD", "label": "password"})
    return item


def ensure_vault(op: RealOpClient) -> str:
    try:
        op._run(["vault", "get", op.vault, "--format=json"])
        return "exists"
    except OpError:
        op._run(["vault", "create", op.vault, "--description", "Hall Pass demo items (fake values only)"])
        return "created"


def item_id(op: RealOpClient, title: str) -> str | None:
    try:
        out = op._run(["item", "get", title, "--vault", op.vault, "--format=json"])
    except OpError:
        return None
    try:
        return parse_env_id(out)  # same defensive id lookup works for items
    except OpError:
        return "(exists)"


def create_item(op: RealOpClient, category: str, build) -> str:
    template = json.loads(op._run(["item", "template", "get", category]))
    out = op._run(["item", "create", "--vault", op.vault, "-", "--format=json"], stdin=build(template))
    try:
        return parse_env_id(out)
    except OpError:
        return "(created)"


def ensure_item(op: RealOpClient, title: str, attempts: list[tuple[str, object]]) -> tuple[str, str]:
    existing = item_id(op, title)
    if existing:
        return existing, "exists"
    for i, (category, build) in enumerate(attempts):
        try:
            return create_item(op, category, build), "created"
        except OpError:
            if i == len(attempts) - 1:
                raise
    raise OpError("unreachable")


def ensure_environment(op: RealOpClient) -> tuple[str, str]:
    matches = [e for e in op.list_environments() if e["name"] == SOURCE_ENV]
    if len(matches) > 1:
        print(f"  note: {len(matches)} Environments are named {SOURCE_ENV!r}; using the first")
    if matches:
        env_id, state = matches[0]["id"], "exists (secrets reset to fake values)"
    else:
        env_id, state = op.create_environment(SOURCE_ENV), "created"
    have = set(op.list_secrets(env_id))
    for name, value in MASTER.items():
        (op.edit_secret if name in have else op.create_secret)(env_id, name, value)
    return env_id, state


def main() -> int:
    op = RealOpClient(vault=config.op_vault())
    if not op.whoami():
        print("op is not signed in (or OP_SERVICE_ACCOUNT_TOKEN is unset/invalid). Sign in yourself, then re-run.")
        return 1
    try:
        print(f"vault {op.vault!r}: {ensure_vault(op)}")
        sid, state = ensure_item(op, STORE_ITEM, [("Login", build_login_item)])
        print(f"item {STORE_ITEM!r}: {state} (id {sid})")
        cid, state = ensure_item(op, CARD_ITEM, [("Credit Card", build_card_item), ("Password", build_password_item)])
        print(f"item {CARD_ITEM!r}: {state} (id {cid})")
        env_id, state = ensure_environment(op)
        print(f"Environment {SOURCE_ENV!r}: {state} (id {env_id}); secrets: {', '.join(MASTER)}")
    except OpError as e:
        print(f"seed failed: {e}")  # OpError never carries op output
        return 1
    print("\nExport these for real mode (ids and names only):")
    print(f"  export HALLPASS_OP_VAULT={env_id}      # the source Environment id (historical var name)")
    print(f'  export HALLPASS_STORE_ITEM="{STORE_ITEM}"')
    print(f'  export OP_VAULT="{op.vault}"')
    return 0


if __name__ == "__main__":
    sys.exit(main())
