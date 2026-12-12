"""TOTP helpers (pyotp). Owned by feat/store-otp-approval."""
from __future__ import annotations

import pyotp


def new_seed() -> str:
    return pyotp.random_base32()


def code_for(seed: str, at: float | None = None) -> str:
    t = pyotp.TOTP(seed)
    return t.at(at) if at is not None else t.now()


def verify(seed: str, code: str) -> bool:
    # valid_window=1 tolerates one 30s step of clock skew
    return bool(code) and pyotp.TOTP(seed).verify(str(code), valid_window=1)
