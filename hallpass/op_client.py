"""1Password access. Owned by feat/op-environments.

MockOpClient: in-memory Environments + items with fake values, no network.
RealOpClient: shells out to the `op` CLI (2.43.0). Rules:
  * secret values go over STDIN only (subprocess input=), never argv
  * never log values; errors never echo stdout/stderr that may contain values

Select with HALLPASS_MODE=mock|real (default mock) via get_op_client().

op 2.43.0 syntax used (from `op environment ... --help`):
  environment create -                       stdin {"name": ...}      -> JSON: name, ID, content version, ...
  environment delete -                       stdin {"id": ...}        -> no output
  environment list --format=json                                      -> one entry per Environment
  environment secret create <NAME> - --environment <id>   stdin {"value": ...}  (concealed by default)
  environment secret edit   <NAME> - --environment <id>   stdin {"value": ...}
  environment secret get    <NAME> --environment <id> --reveal --format=json|dotenv
  environment secret list   <id> --format=json            (no --reveal: values stay withheld)
  environment secret delete <NAME> --environment <id>
  item get <item> --otp --vault <OP_VAULT>                (service accounts must name the vault)

The JSON KEY NAMES of those outputs are not documented in the help text and could not be confirmed
without a signed-in CLI. The parse_* helpers below therefore accept several plausible shapes (id/ID/Id,
value/Value, a bare object, a one-element list, an object wrapped under "environment"/"secret", ...).
The one documented hint: `op environment get --format=json | op environment secret list -` works and
`secret list -` reads {"id": ...}, so the Environment JSON almost certainly carries a lowercase "id".
"""
from __future__ import annotations

import itertools
import json
import os
import subprocess
from typing import Any, Protocol

from . import config, totp


class OpError(RuntimeError):
    pass


class OpClient(Protocol):
    source_env_id: str
    store_item: str

    def create_environment(self, name: str) -> str: ...
    def delete_environment(self, env_id: str) -> None: ...
    def list_environments(self) -> list[dict[str, str]]: ...
    def create_secret(self, env_id: str, name: str, value: str) -> None: ...
    def edit_secret(self, env_id: str, name: str, value: str) -> None: ...
    def get_secret(self, env_id: str, name: str) -> str: ...
    def delete_secret(self, env_id: str, name: str) -> None: ...
    def list_secrets(self, env_id: str) -> list[str]: ...
    def get_otp(self, item: str) -> str: ...


# ---------------- defensive parsers for op JSON output (shapes unverified, see module doc) ----------------
_ID_KEYS = ("id", "ID", "Id", "environment_id", "environmentId", "EnvironmentID", "uuid", "UUID")
_NAME_KEYS = ("name", "Name", "NAME", "title", "Title", "key", "Key")
_VALUE_KEYS = ("value", "Value", "VALUE")
_WRAPPERS = ("environment", "Environment", "secret", "Secret", "data", "item")


def _first(d: dict, keys: tuple[str, ...]) -> Any:
    for k in keys:
        if d.get(k) not in (None, ""):
            return d[k]
    return None


def _unwrap(data: Any) -> Any:
    """A bare object, a one-element list, or an object wrapped under a known key -> the object."""
    if isinstance(data, list) and len(data) == 1:
        data = data[0]
    if isinstance(data, dict):
        for w in _WRAPPERS:
            if isinstance(data.get(w), dict):
                return data[w]
    return data


def _loads(out: str, what: str) -> Any:
    try:
        return json.loads(out or "null")
    except ValueError:
        raise OpError(f"op {what}: output was not JSON") from None  # never echo the output


def parse_env_id(out: str) -> str:
    data = _unwrap(_loads(out, "environment create"))
    env_id = _first(data, _ID_KEYS) if isinstance(data, dict) else None
    if not env_id or not isinstance(env_id, str):
        raise OpError("op environment create: no id field in the JSON output")
    return env_id


def parse_secret_value(out: str) -> str | None:
    """Value from `secret get --format=json`; None if no value key was found."""
    data = _unwrap(_loads(out, "environment secret get"))
    if isinstance(data, dict):
        value = _first(data, _VALUE_KEYS)
        if isinstance(value, str):
            return value
    return None


def parse_dotenv(out: str) -> dict[str, str]:
    """NAME=value lines (optionally quoted, optionally `export `-prefixed) -> dict."""
    result: dict[str, str] = {}
    for raw in (out or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.removeprefix("export ").split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        result[name.strip()] = value
    return result


def _entries(data: Any) -> list:
    if isinstance(data, dict):
        for k in ("secrets", "Secrets", "environments", "Environments", "items", "data"):
            if isinstance(data.get(k), list):
                return data[k]
    return data if isinstance(data, list) else []


def parse_secret_names(out: str) -> list[str]:
    """Names from `secret list --format=json`: a list of objects/strings, a wrapped list, or a name->value map."""
    data = _loads(out, "environment secret list")
    if data is None:
        return []
    entries = _entries(data)
    if not entries and isinstance(data, dict) and not any(k in data for k in _NAME_KEYS):
        return sorted(str(k) for k in data)  # {"CARD": "...", ...}
    names = []
    for e in entries:
        name = e if isinstance(e, str) else (_first(e, _NAME_KEYS) if isinstance(e, dict) else None)
        if name:
            names.append(str(name))
    return sorted(names)


def parse_env_list(out: str) -> list[dict[str, str]]:
    data = _loads(out, "environment list")
    envs = []
    for e in _entries(data) if data is not None else []:
        if isinstance(e, dict):
            env_id = _first(e, _ID_KEYS)
            if env_id:
                envs.append({"id": str(env_id), "name": str(_first(e, _NAME_KEYS) or "")})
    return envs


def _op_env() -> dict[str, str]:
    """The caller's env (incl. OP_SERVICE_ACCOUNT_TOKEN, read by op itself) minus overrides that would
    change output shape (OP_FORMAT) or make op chatty on stderr (OP_DEBUG)."""
    return {k: v for k, v in os.environ.items() if k not in ("OP_FORMAT", "OP_DEBUG")}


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
        self.calls.append(["environment", "create", name])  # real client sends the name on stdin
        return env_id

    def delete_environment(self, env_id: str) -> None:
        self.calls.append(["environment", "delete", env_id])  # real client sends the id on stdin
        self.envs.pop(env_id, None)

    def list_environments(self) -> list[dict[str, str]]:
        return [{"id": k, "name": v["name"]} for k, v in self.envs.items()]

    def create_secret(self, env_id: str, name: str, value: str) -> None:
        self.calls.append(["environment", "secret", "create", name, "-", "--environment", env_id])
        self._env(env_id)["secrets"][name] = value

    def edit_secret(self, env_id: str, name: str, value: str) -> None:
        self.calls.append(["environment", "secret", "edit", name, "-", "--environment", env_id])
        secrets = self._env(env_id)["secrets"]
        if name not in secrets:
            raise OpError(f"secret {name} not in {env_id}")
        secrets[name] = value

    def get_secret(self, env_id: str, name: str) -> str:
        secrets = self._env(env_id)["secrets"]
        if name not in secrets:
            raise OpError(f"secret {name} not in {env_id}")
        return secrets[name]

    def delete_secret(self, env_id: str, name: str) -> None:
        self.calls.append(["environment", "secret", "delete", name, "--environment", env_id])
        self._env(env_id)["secrets"].pop(name, None)

    def list_secrets(self, env_id: str) -> list[str]:
        return sorted(self._env(env_id)["secrets"])

    def get_otp(self, item: str) -> str:
        return totp.code_for(self.items[item]["totp_seed"])


class RealOpClient:
    """Shells out to the op CLI. Values only ever travel over stdin/stdout."""

    def __init__(self, source_env_id: str = "", store_item: str = "", op_bin: str = "op",
                 vault: str | None = None) -> None:
        self.source_env_id = source_env_id
        self.store_item = store_item
        self.op_bin = op_bin
        self.vault = vault or config.op_vault()

    def _run(self, args: list[str], stdin: dict | None = None) -> str:
        try:
            proc = subprocess.run(
                [self.op_bin, *args],
                input=json.dumps(stdin) if stdin is not None else None,
                capture_output=True,
                text=True,
                timeout=60,
                env=_op_env(),
            )
        except FileNotFoundError:
            raise OpError(f"{self.op_bin} CLI not found") from None
        except subprocess.TimeoutExpired:
            raise OpError(f"op {' '.join(args[:3])} timed out") from None
        if proc.returncode != 0:
            # Never echo stdout/stderr: they could contain a value.
            raise OpError(f"op {' '.join(args[:3])} failed (exit {proc.returncode})")
        return proc.stdout

    def create_environment(self, name: str) -> str:
        return parse_env_id(self._run(["environment", "create", "-", "--format=json"], stdin={"name": name}))

    def delete_environment(self, env_id: str) -> None:
        self._run(["environment", "delete", "-"], stdin={"id": env_id})

    def list_environments(self) -> list[dict[str, str]]:
        return parse_env_list(self._run(["environment", "list", "--format=json"]))

    # `--concealed` defaults to true, so stdin carries only the value. Never `--value` (argv is visible).
    # Output (name + withheld value) is discarded; no --reveal so it can't carry the value anyway.
    def create_secret(self, env_id: str, name: str, value: str) -> None:
        self._run(["environment", "secret", "create", name, "-", "--environment", env_id, "--format=json"],
                  stdin={"value": value})

    def edit_secret(self, env_id: str, name: str, value: str) -> None:
        self._run(["environment", "secret", "edit", name, "-", "--environment", env_id, "--format=json"],
                  stdin={"value": value})

    def get_secret(self, env_id: str, name: str) -> str:
        base = ["environment", "secret", "get", name, "--environment", env_id, "--reveal"]
        value = parse_secret_value(self._run([*base, "--format=json"]))
        if value is None:  # unexpected JSON shape: fall back to dotenv, which is documented as NAME=value
            value = parse_dotenv(self._run([*base, "--format=dotenv"])).get(name)
        if value is None:
            raise OpError(f"op environment secret get: no value for {name}")
        return value

    def delete_secret(self, env_id: str, name: str) -> None:
        self._run(["environment", "secret", "delete", name, "--environment", env_id])

    def list_secrets(self, env_id: str) -> list[str]:
        return parse_secret_names(self._run(["environment", "secret", "list", env_id, "--format=json"]))

    def get_otp(self, item: str) -> str:
        return self._run(["item", "get", item, "--otp", "--vault", self.vault]).strip()

    def whoami(self) -> bool:
        """True if the CLI is authenticated. Output (account details) is discarded."""
        try:
            self._run(["whoami"])
            return True
        except OpError:
            return False


def get_op_client() -> OpClient:
    if config.is_real():
        source, item = os.environ.get("HALLPASS_OP_VAULT", ""), os.environ.get("HALLPASS_STORE_ITEM", "")
        if not source or not item:
            raise OpError("real mode needs HALLPASS_OP_VAULT (source Environment id) and HALLPASS_STORE_ITEM")
        return RealOpClient(source, item)
    return MockOpClient()
