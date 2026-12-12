"""Shared configuration. Env var NAMES only; values come from the environment.

Mock mode (the default) needs no keys and no network. The FAKE_* constants
below are obviously fake demo values; they are the only secrets in the repo.
"""
from __future__ import annotations

import os

# --- env var names (documented in README) ---
ENV_VARS = [
    "HALLPASS_MODE",            # mock | real (default mock)
    "XAI_API_KEY",              # Grok key; absent -> scripted planner
    "GROK_MODEL",               # default grok-4.7
    "OP_SERVICE_ACCOUNT_TOKEN", # optional, read by the op CLI itself
    "HALLPASS_OP_VAULT",        # real mode: id of the source 1Password ENVIRONMENT ("Santa's Vault") holding
                                #   the master CARD / TRACKING / STORE_PASSWORD (historical name: not a vault)
    "HALLPASS_STORE_ITEM",      # real mode: 1Password item (in OP_VAULT) with the store login TOTP
    "OP_VAULT",                 # real mode: 1Password vault holding the demo items (default "Hall Pass Demo")
    "STORE_PASSWORD",           # real mode, demo store only: accepted login password (default: fake constant)
    "STORE_TOTP_SEED",          # real mode, demo store only: accepted TOTP seed (default: fake constant)
    "HALLPASS_APPROVAL_SECRET", # HMAC secret for approval tokens (random per process if unset)
    "NTFY_SERVER",              # default https://ntfy.sh
    "NTFY_TOPIC",               # alerts topic (phone subscribes)
    "NTFY_REPLY_TOPIC",         # replies topic (Hall Pass listens)
    "STORE_URL",                # default http://localhost:8001
]

GROK_BASE_URL = "https://api.x.ai/v1"

# Key names a pass can hold, and which 1Password secrets each key maps to.
KEY_SECRETS: dict[str, list[str]] = {
    "CARD": ["CARD"],
    "STORE_LOGIN": ["STORE_PASSWORD"],
    "TRACKING": ["TRACKING"],
}

STORE_USERNAME = "santa@northpole.example"

# --- obviously-fake demo secrets (mock mode + demo store) ---
FAKE_CARD = "FAKE-CARD-4242-NORTHPOLE-7d1e"
FAKE_TRACKING = "FAKE-TRACKING-SLEIGH-93ab"
FAKE_STORE_PASSWORD = "fake-store-pw-ho-ho-ho"
FAKE_TOTP_SEED = "NORTHPOLEFAKESEEDHOHOHOXMASSANTA"


def mode() -> str:
    return os.environ.get("HALLPASS_MODE", "mock").strip().lower() or "mock"


def is_real() -> bool:
    return mode() == "real"


def grok_model() -> str:
    return os.environ.get("GROK_MODEL", "grok-4.7")


def op_vault() -> str:
    return os.environ.get("OP_VAULT", "").strip() or "Hall Pass Demo"


def store_url() -> str:
    return os.environ.get("STORE_URL", "http://localhost:8001")


def ntfy_server() -> str:
    return os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")


def db_path() -> str:
    return os.environ.get("HALLPASS_DB", "hallpass.db")
