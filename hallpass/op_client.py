"""1Password access. Owned by feat/op-environments.

MockOpClient: in-memory Environments + items with fake values, no network.
RealOpClient: shells out to the `op` CLI (2.43.0). Rules:
  * secret values go over STDIN only (subprocess input=), never argv
  * never log values; errors never echo stdout/stderr that may contain values

Select with HALLPASS_MODE=mock|real (default mock) via get_op_client().
"""
from __future__ import annotations

import itertools
import json
import subprocess
from typing import Protocol

from . import config, totp


class OpError(RuntimeError):
    pass


class OpClient(Protocol):
    source_env_id: str

    def create_environment(self, name: str) -> str: ...
    def delete_environment(self, env_id: str) -> None: ...
    def create_secret(self, env_id: str, name: str, value: str) -> None: ...
    def edit_secret(self, env_id: str, name: str, value: str) -> None: ...
    def get_secret(self, env_id: str, name: str) -> str: ...
    def list_secrets(self, env_id: str) -> list[str]: ...
    def get_otp(self, item: str) -> str: ...


class MockOpClient:
    """In-memory stand-in for 1Password Environments."""

    SOURCE_ENV = "env_santas_vault"
    STORE_ITEM = "item_north_pole_store"

    def __init__(self, seed: dict[str, str] | None = None, totp_seed: str = config.FAKE_TOTP_SEED) -> None:
        seed = seed or {
            "CARD": config.FAKE_CARD,
            "TRACKING": config.FAKE_TRACKING,
            "STORE_PASSWORD": config.FAKE_STORE_PASSWORD,
        }
        self.source_env_id = self.SOURCE_ENV
        self.store_item = self.STORE_ITEM
        self.envs: dict[str, dict] = {self.SOURCE_ENV: {"name": "Santa's Vault", "secrets": dict(seed)}}
        self.items: dict[str, dict] = {self.STORE_ITEM: {"totp_seed": totp_seed}}
        self._ids = itertools.count(1)
        self.calls: list[list[str]] = []  # argv-shaped log, never contains values

    def _env(self, env_id: str) -> dict:
        if env_id not in self.envs:
            raise OpError(f"environment {env_id} not found")
        return self.envs[env_id]

    def create_environment(self, name: str) -> str:
        env_id = f"env_{next(self._ids):04d}"
        self.envs[env_id] = {"name": name, "secrets": {}}
        self.calls.append(["environment", "create", name])
        return env_id

    def delete_environment(self, env_id: str) -> None:
        self.calls.append(["environment", "delete", env_id])
        self.envs.pop(env_id, None)

    def create_secret(self, env_id: str, name: str, value: str) -> None:
        self.calls.append(["environment", "secret", "create", name, "-", "--environment", env_id])
        self._env(env_id)["secrets"][name] = value

    def edit_secret(self, env_id: str, name: str, value: str) -> None:
        self.calls.append(["environment", "secret", "edit", name, "-", "--environment", env_id])
        self._env(env_id)["secrets"][name] = value

    def get_secret(self, env_id: str, name: str) -> str:
        secrets = self._env(env_id)["secrets"]
        if name not in secrets:
            raise OpError(f"secret {name} not in {env_id}")
        return secrets[name]

    def list_secrets(self, env_id: str) -> list[str]:
        return sorted(self._env(env_id)["secrets"])

    def get_otp(self, item: str) -> str:
        return totp.code_for(self.items[item]["totp_seed"])


class RealOpClient:
    """Shells out to the op CLI. Values only ever travel over stdin/stdout."""

    def __init__(self, source_env_id: str, store_item: str, op_bin: str = "op") -> None:
        if not source_env_id or not store_item:
            raise OpError("real mode needs HALLPASS_OP_VAULT and HALLPASS_STORE_ITEM")
        self.source_env_id = source_env_id
        self.store_item = store_item
        self.op_bin = op_bin

    def _run(self, args: list[str], stdin: dict | None = None) -> str:
        proc = subprocess.run(
            [self.op_bin, *args],
            input=json.dumps(stdin) if stdin is not None else None,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            # Never echo stdout/stderr: they could contain a value.
            raise OpError(f"op {' '.join(args[:3])} failed (exit {proc.returncode})")
        return proc.stdout

    def create_environment(self, name: str) -> str:
        out = self._run(["environment", "create", name, "--format=json"])
        data = json.loads(out)
        # TODO(feat/op-environments): confirm the id field name in op 2.43.0 output.
        return data.get("id") or data.get("ID")

    def delete_environment(self, env_id: str) -> None:
        self._run(["environment", "delete", env_id])

    def create_secret(self, env_id: str, name: str, value: str) -> None:
        self._run(["environment", "secret", "create", name, "-", "--environment", env_id],
                  stdin={"value": value, "concealed": True})

    def edit_secret(self, env_id: str, name: str, value: str) -> None:
        self._run(["environment", "secret", "edit", name, "-", "--environment", env_id],
                  stdin={"value": value})

    def get_secret(self, env_id: str, name: str) -> str:
        out = self._run(["environment", "secret", "get", name, "--environment", env_id,
                         "--reveal", "--format=json"])
        data = json.loads(out)
        # TODO(feat/op-environments): confirm the value field name in op 2.43.0 output.
        return data.get("value") or data.get("Value")

    def list_secrets(self, env_id: str) -> list[str]:
        out = self._run(["environment", "secret", "list", env_id, "--format=json"])
        data = json.loads(out or "[]")
        # TODO(feat/op-environments): confirm list output shape.
        return sorted((d.get("name") or d.get("Name")) for d in data)

    def get_otp(self, item: str) -> str:
        return self._run(["item", "get", item, "--otp"]).strip()


def get_op_client() -> OpClient:
    import os

    if config.is_real():
        return RealOpClient(os.environ.get("HALLPASS_OP_VAULT", ""), os.environ.get("HALLPASS_STORE_ITEM", ""))
    return MockOpClient()
