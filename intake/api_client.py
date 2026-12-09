"""Minimal client for the accounting API (standard library only)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request


class AccountingAPI:
    def __init__(self, base_url: str, api_key: str, timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def _request(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={"X-API-Key": self.api_key, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, self._json(resp.read())
        except urllib.error.HTTPError as err:
            return err.code, self._json(err.read())

    @staticmethod
    def _json(raw: bytes) -> dict:
        try:
            return json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return {"success": False, "error": {"code": "NOT_JSON", "message": raw[:200].decode("utf-8", "replace")}}

    def health(self) -> str:
        """'ok' = the accounting API, 'down' = nothing listening, 'other' = some other program on the port."""
        try:
            status, body = self._request("GET", "/health")
        except OSError:
            return "down"
        return "ok" if status == 200 and (body.get("data") or {}).get("status") == "ok" else "other"

    def partners(self) -> list[dict]:
        return self._ok(self._request("GET", "/partners"))["partners"]

    def invoices(self) -> list[dict]:
        return self._ok(self._request("GET", "/invoices"))["invoices"]

    def register(self, payload: dict) -> tuple[int, dict]:
        return self._request("POST", "/invoices", payload)

    def reset(self) -> int:
        return self._ok(self._request("DELETE", "/invoices"))["removed"]

    @staticmethod
    def _ok(response: tuple[int, dict]) -> dict:
        status, body = response
        if status != 200 or not body.get("success"):
            raise RuntimeError(f"accounting API error {status}: {body.get('error')}")
        return body["data"]
