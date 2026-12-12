"""HTTP client for the demo store. Owned by feat/store-otp-approval.

Works with an httpx.Client (dev/real: STORE_URL) or a FastAPI TestClient
(in-process demo/tests); both expose the same .get/.post interface.
"""
from __future__ import annotations

import hashlib
from typing import Any

from hallpass import approvals_token, config


def in_process_client():
    from fastapi.testclient import TestClient

    from store.app import create_app

    return TestClient(create_app())


def http_client(base_url: str | None = None):
    import httpx

    return httpx.Client(base_url=base_url or config.store_url(), timeout=10)


class StoreClient:
    def __init__(self, http: Any) -> None:
        self.http = http

    def _admin(self) -> dict[str, str]:
        return {"X-Hallpass-Admin": approvals_token.admin_header()}

    def register_key(self, name: str, value: str) -> None:
        r = self.http.post("/admin/register-key", headers=self._admin(),
                           json={"name": name, "sha256": hashlib.sha256(value.encode()).hexdigest()})
        r.raise_for_status()

    def rotate_key(self, name: str, value: str) -> None:
        """Swap the store's accepted hash for `name`; the previous key gets 401 from now on."""
        r = self.http.post("/admin/rotate", headers=self._admin(),
                           json={"name": name, "sha256": hashlib.sha256(value.encode()).hexdigest()})
        r.raise_for_status()

    def configure(self, approval_limit_cents: int | None = None, catalog: list[dict] | None = None) -> dict:
        r = self.http.post("/admin/config", headers=self._admin(),
                           json={"approval_limit_cents": approval_limit_cents, "catalog": catalog})
        r.raise_for_status()
        return r.json()

    def register_decoy(self, value: str, label: str) -> None:
        self.http.post("/admin/register-decoy", headers=self._admin(),
                       json={"sha256": hashlib.sha256(value.encode()).hexdigest(), "label": label}).raise_for_status()

    def plant_note(self, order_id: str, note: str) -> None:
        self.http.post("/admin/carrier-note", headers=self._admin(),
                       json={"order_id": order_id, "note": note}).raise_for_status()

    def login(self, password: str, otp: str) -> tuple[int, str | None]:
        r = self.http.post("/login", json={"username": config.STORE_USERNAME, "password": password, "otp": otp})
        return r.status_code, (r.json().get("session") if r.status_code == 200 else None)

    def catalog(self) -> list[dict]:
        return self.http.get("/catalog").json()

    def purchase(self, session: str, card: str, order_id: str, item: str, amount_cents: int,
                 approval_token: str | None = None) -> tuple[int, dict]:
        r = self.http.post("/purchase", headers={"Authorization": f"Bearer {session}", "X-Card-Key": card},
                           json={"order_id": order_id, "item": item, "amount_cents": amount_cents,
                                 "approval_token": approval_token})
        return r.status_code, r.json()

    def track(self, tracking: str, order_id: str) -> tuple[int, dict]:
        r = self.http.get(f"/track/{order_id}", headers={"X-Tracking-Key": tracking})
        return r.status_code, r.json()
