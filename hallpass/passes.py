"""Passes: temporary 1Password Environments that only shrink. Owned by feat/op-environments.

A pass holds only the keys a job needs. Each pass is backed by its own
Environment that holds copies of just those secrets, and the Environment is
deleted when the pass is revoked or expires.

Rules:
  * a sub-pass's keys must be a subset of its parent's keys
  * a sub-pass's limits must be <= its parent's limits (it inherits any it omits)
  * a sub-pass cannot outlive its parent
  * revoking a pass revokes every descendant (cascade); children's Environments are deleted
    before their parent's, so a parent never disappears while a child still holds its copies
"""
from __future__ import annotations

import itertools
import time
from dataclasses import dataclass, field
from typing import Callable

from . import config
from .op_client import OpClient, OpError


class PassError(Exception):
    pass


class SubsetViolation(PassError):
    """Tried to issue a sub-pass with more power than its parent."""


class PassInactive(PassError):
    pass


class KeyNotOnPass(PassError):
    pass


@dataclass
class Pass:
    pass_id: str
    holder: str
    keys: frozenset[str]
    limits: dict[str, int]  # key -> cents
    parent_id: str | None
    env_id: str
    expires_at: float
    status: str = "active"  # active | revoked | expired
    children: list[str] = field(default_factory=list)

    def public(self) -> dict:
        return {
            "pass_id": self.pass_id,
            "holder": self.holder,
            "keys": sorted(self.keys),
            "limits": dict(self.limits),
            "parent_id": self.parent_id,
            "expires_at": self.expires_at,
            "status": self.status,
            "children": list(self.children),
        }


class PassManager:
    def __init__(self, op: OpClient, clock: Callable[[], float] = time.time,
                 reveal: Callable[[str, str], str] | None = None, source_env_id: str | None = None) -> None:
        self.op = op
        # Environment the master secrets are copied from (live_check points this at a throwaway one)
        self.source_env_id = source_env_id or op.source_env_id
        self.clock = clock
        self.passes: dict[str, Pass] = {}
        self.delete_failures: list[str] = []  # pass ids whose Environment delete failed (retry/cleanup later)
        self._ids = itertools.count(1)
        # reveal(env_id, name) -> value; the broker passes one that registers values with the Redactor
        self._reveal = reveal or op.get_secret

    # ---------- issuing ----------
    def _new_pass(self, holder: str, keys: set[str], limits: dict[str, int], parent: Pass | None,
                  ttl: float) -> Pass:
        unknown = set(keys) - set(config.KEY_SECRETS)
        if unknown:
            raise PassError(f"unknown keys: {sorted(unknown)}")
        pass_id = f"pass_{next(self._ids):03d}_{holder.split()[0].lower()}"
        env_id = self.op.create_environment(f"hallpass-{pass_id}")
        try:
            for key in sorted(keys):
                for secret_name in config.KEY_SECRETS[key]:
                    value = self._reveal(self.source_env_id, secret_name)
                    self.op.create_secret(env_id, secret_name, value)
        except Exception:
            self.op.delete_environment(env_id)  # don't strand a half-filled Environment in 1Password
            raise
        expires = self.clock() + ttl
        if parent is not None:
            expires = min(expires, parent.expires_at)
        p = Pass(pass_id, holder, frozenset(keys), dict(limits), parent.pass_id if parent else None, env_id, expires)
        self.passes[pass_id] = p
        if parent is not None:
            parent.children.append(pass_id)
        return p

    def issue_root(self, holder: str, keys: set[str], limits: dict[str, int], ttl: float = 900) -> Pass:
        return self._new_pass(holder, keys, limits, None, ttl)

    def check_subset(self, parent: Pass, keys: set[str], limits: dict[str, int]) -> dict[str, int]:
        """Return the effective child limits, or raise SubsetViolation."""
        extra = set(keys) - parent.keys
        if extra:
            raise SubsetViolation(f"{sorted(extra)} not on parent pass {parent.pass_id}")
        effective = {}
        for key in keys:
            if key in parent.limits:
                want = limits.get(key, parent.limits[key])
                if want > parent.limits[key]:
                    raise SubsetViolation(
                        f"{key} limit {want} exceeds parent limit {parent.limits[key]}")
                effective[key] = want
            elif key in limits:
                effective[key] = limits[key]
        return effective

    def issue_sub(self, parent_id: str, holder: str, keys: set[str], limits: dict[str, int] | None = None,
                  ttl: float = 600) -> Pass:
        parent = self.require_active(parent_id)
        effective = self.check_subset(parent, set(keys), limits or {})
        return self._new_pass(holder, set(keys), effective, parent, ttl)

    # ---------- lifecycle ----------
    def get(self, pass_id: str) -> Pass:
        if pass_id not in self.passes:
            raise PassError(f"no such pass {pass_id}")
        return self.passes[pass_id]

    def require_active(self, pass_id: str) -> Pass:
        self.expire_due()
        p = self.get(pass_id)
        if p.status != "active":
            raise PassInactive(f"{pass_id} is {p.status}")
        return p

    def _close(self, p: Pass, status: str) -> None:
        p.status = status  # dead to Hall Pass first, so nothing reads it while the delete runs
        try:
            self.op.delete_environment(p.env_id)
        except OpError:
            # keep cascading: one failed delete must not leave the rest of the tree alive
            self.delete_failures.append(p.pass_id)

    def revoke(self, pass_id: str) -> list[str]:
        """Revoke a pass and every descendant. Returns ids that changed state."""
        out: list[str] = []
        p = self.get(pass_id)
        for child in p.children:
            out += self.revoke(child)
        if p.status == "active":
            self._close(p, "revoked")
            out.append(pass_id)
        return out

    def expire_due(self) -> list[str]:
        now = self.clock()
        out = []
        for p in list(self.passes.values()):
            if p.status == "active" and now >= p.expires_at:
                self._close(p, "expired")
                out.append(p.pass_id)
        return out

    # ---------- secret access (broker-internal only, never exposed to elves) ----------
    def read_secret(self, pass_id: str, key: str) -> dict[str, str]:
        p = self.require_active(pass_id)
        if key not in p.keys:
            raise KeyNotOnPass(f"{key} is not on {pass_id}")
        return {name: self._reveal(p.env_id, name) for name in config.KEY_SECRETS[key]}

    def active_holding(self, key: str) -> list[Pass]:
        return [p for p in self.passes.values() if p.status == "active" and key in p.keys]

    def tree(self) -> list[dict]:
        self.expire_due()
        return [p.public() for p in self.passes.values()]
