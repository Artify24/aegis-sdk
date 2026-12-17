"""Pooled async HTTP client for out-of-band dashboard HITL approvals."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import time
from typing import Any, Optional

import httpx

from ..policy.base import (
    ApprovalDeniedError,
    ApprovalIntegrityError,
    ApprovalTimeoutError,
    ApprovalUnavailableError,
)
from .binding import (
    ApprovalGrant,
    ApprovalTicketRequest,
    load_approval_public_keys,
)

logger = logging.getLogger(__name__)


def _parse_iso_utc(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    norm = str(raw).strip()
    if norm.endswith("Z"):
        norm = norm[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(norm)
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except Exception:
        return None


class ApprovalClient:
    """
    Async client communicating with `/api/sdk/auth` and `/api/sdk/approvals/*`.

    Pools connections over a single `httpx.AsyncClient`, caches/refreshes `sdk_token`,
    polls tickets up to deadline/expiry, cancels peers on failure/denial, and verifies
    action-bound receipts fail-closed.
    """

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        timeout_seconds: float = 15.0,
        http_client: Optional[httpx.AsyncClient] = None,
        approval_public_keys: Optional[dict[str, str]] = None,
    ):
        if not api_key or not str(api_key).strip():
            raise ValueError("ApprovalClient requires a non-empty Aegis API key")
        if not base_url or not str(base_url).strip():
            raise ValueError("ApprovalClient requires a non-empty backend base_url")

        self.api_key = str(api_key).strip()
        self.base_url = str(base_url).rstrip("/")
        self.approval_public_keys: Optional[dict[str, str]] = (
            load_approval_public_keys(approval_public_keys)
            if approval_public_keys is not None
            else None
        )
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=self.base_url,
            timeout=timeout_seconds,
        )
        self._sdk_token: Optional[str] = None
        self._token_expires_at: Optional[datetime] = None
        self._bootstrap_config: Optional[dict[str, Any]] = None
        self._auth_lock = asyncio.Lock()

    def set_approval_public_keys(self, public_keys: Optional[dict[str, str]]) -> None:
        self.approval_public_keys = (
            load_approval_public_keys(public_keys)
            if public_keys is not None
            else None
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _ensure_sdk_token(self, *, force_refresh: bool = False) -> str:
        async with self._auth_lock:
            now = datetime.now(timezone.utc)
            if (
                not force_refresh
                and self._sdk_token
                and (self._token_expires_at is None or self._token_expires_at > now + timedelta(seconds=30))
            ):
                return self._sdk_token

            try:
                resp = await self._client.post(
                    f"{self.base_url}/api/sdk/auth",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                )
            except Exception as exc:
                raise ApprovalUnavailableError(f"Failed to contact Aegis approval auth endpoint: {exc}") from exc

            if resp.status_code != 200:
                raise ApprovalUnavailableError(
                    f"SDK authentication failed against approval service (HTTP {resp.status_code})"
                )

            data = resp.json()
            token = data.get("sdk_token")
            if not token:
                raise ApprovalUnavailableError("Approval service returned empty sdk_token")
            self._sdk_token = str(token)
            self._token_expires_at = _parse_iso_utc(data.get("expires_at")) or (now + timedelta(minutes=14))
            if any(k in data for k in ("approval_public_keys", "park_ledger_key", "policies", "security_override_enabled")):
                self._bootstrap_config = {
                    "project_id": data.get("project_id"),
                    "workspace_id": data.get("workspace_id"),
                    "environment": data.get("environment"),
                    "approval_public_keys": data.get("approval_public_keys") or {},
                    "security_override_enabled": data.get("security_override_enabled"),
                    "park_ledger_key": data.get("park_ledger_key"),
                    "policies": list(data.get("policies") or []),
                }
            return self._sdk_token

    async def _authed_request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        token = await self._ensure_sdk_token()
        url = f"{self.base_url}{path}"
        import uuid as _uuid

        headers = {**(kwargs.pop("headers", None) or {}), "Authorization": f"Bearer {token}"}
        headers.setdefault("X-Request-ID", str(_uuid.uuid4()))
        if method.upper() in ("POST", "PUT", "PATCH") and "Idempotency-Key" not in headers:
            json_body = kwargs.get("json")
            if isinstance(json_body, dict) and json_body.get("idempotency_key"):
                headers["Idempotency-Key"] = str(json_body["idempotency_key"])
            else:
                headers["Idempotency-Key"] = headers["X-Request-ID"]
        try:
            resp = await self._client.request(method, url, headers=headers, **kwargs)
        except Exception as exc:
            raise ApprovalUnavailableError(f"Approval backend request failed: {exc}") from exc

        if resp.status_code == 401:
            token = await self._ensure_sdk_token(force_refresh=True)
            headers["Authorization"] = f"Bearer {token}"
            try:
                resp = await self._client.request(method, url, headers=headers, **kwargs)
            except Exception as exc:
                raise ApprovalUnavailableError(f"Approval backend retry failed: {exc}") from exc
        return resp

    async def fetch_bootstrap(self, *, if_none_match: Optional[str] = None) -> Optional[dict[str, Any]]:
        """Fetch zero-config SDK bootstrap settings (keys, policies, ledger key, override flag).

        When ``if_none_match`` is provided, bypasses the local ``_bootstrap_config`` cache,
        sends ``If-None-Match`` to ``/api/sdk/bootstrap``, and returns ``None`` on HTTP 304.
        """
        await self._ensure_sdk_token()
        if if_none_match is None and isinstance(self._bootstrap_config, dict) and self._bootstrap_config.get("approval_public_keys"):
            return dict(self._bootstrap_config)

        headers: dict[str, str] = {}
        if if_none_match:
            etag = if_none_match if if_none_match.startswith('"') else f'"{if_none_match}"'
            headers["If-None-Match"] = etag

        resp = await self._authed_request("GET", "/api/sdk/bootstrap", headers=headers)
        if resp.status_code == 304:
            return None
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict):
                self._bootstrap_config = data
                return dict(data)
        return dict(self._bootstrap_config or {}) if if_none_match is None else None

    def fetch_bootstrap_sync(self, *, if_none_match: Optional[str] = None) -> Optional[dict[str, Any]]:
        """Synchronous bootstrap fetch for background polling threads (avoids cross-loop AsyncClient issues)."""
        with httpx.Client(base_url=self.base_url, timeout=15.0) as client:
            auth_resp = client.post("/api/sdk/auth", headers={"Authorization": f"Bearer {self.api_key}"})
            if auth_resp.status_code != 200:
                raise ApprovalUnavailableError(f"SDK authentication failed (HTTP {auth_resp.status_code})")
            auth_data = auth_resp.json()
            token = auth_data.get("sdk_token")
            if not token:
                raise ApprovalUnavailableError("Approval service returned empty sdk_token")
            headers: dict[str, str] = {"Authorization": f"Bearer {token}"}
            if if_none_match:
                etag = if_none_match if if_none_match.startswith('"') else f'"{if_none_match}"'
                headers["If-None-Match"] = etag
            resp = client.get("/api/sdk/bootstrap", headers=headers)
            if resp.status_code == 304:
                return None
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict):
                    self._bootstrap_config = data
                    return dict(data)
            return None

    async def fetch_approval_public_keys(self) -> dict[str, str]:
        """Fetch and validate Ed25519 approval public keys from the backend."""
        resp = await self._authed_request("GET", "/api/sdk/approvals/public-keys")
        if resp.status_code != 200:
            raise ApprovalUnavailableError(
                f"Failed to fetch approval verification public keys (HTTP {resp.status_code})"
            )
        data = resp.json()
        raw_keys = data.get("keys") if isinstance(data, dict) else None
        if not isinstance(raw_keys, dict) or not raw_keys:
            raise ApprovalUnavailableError("Approval service returned no Ed25519 verification public keys")
        loaded = load_approval_public_keys(raw_keys)
        self.approval_public_keys = loaded
        return loaded

    async def create_approval(self, req: ApprovalTicketRequest) -> dict[str, Any]:
        resp = await self._authed_request("POST", "/api/sdk/approvals", json=req.to_payload())
        if resp.status_code == 403:
            raise ApprovalDeniedError(f"Approval request rejected by project policy (HTTP 403): {resp.text[:200]}")
        if resp.status_code not in (200, 201):
            raise ApprovalUnavailableError(
                f"Failed to create approval ticket (HTTP {resp.status_code}): {resp.text[:200]}"
            )
        return resp.json()

    async def create_batch(self, requests: list[ApprovalTicketRequest]) -> list[dict[str, Any]]:
        """Submit multiple approval tickets upfront, cancelling already-created peers on failure."""
        if not requests:
            return []
        created: list[dict[str, Any]] = []
        created_ids: list[str] = []
        try:
            for req in requests:
                rec = await self.create_approval(req)
                created.append(rec)
                aid = str(rec.get("approval_id") or "")
                if aid:
                    created_ids.append(aid)
        except Exception:
            await self._cancel_remaining(created_ids, reason="Batch creation aborted")
            raise
        return created

    async def mark_resume_state(
        self,
        approval_id: str,
        *,
        state: str,
        error: Optional[str] = None,
    ) -> dict[str, Any]:
        """Update resume_state on an approved ticket via the SDK endpoint."""
        resp = await self._authed_request(
            "POST",
            f"/api/sdk/approvals/{approval_id}/resume-state",
            json={"state": state, "error": error},
        )
        if resp.status_code != 200:
            raise ApprovalUnavailableError(
                f"Failed to update resume_state on '{approval_id}' (HTTP {resp.status_code}): {resp.text[:200]}"
            )
        return resp.json()

    async def wait_for_batch(
        self,
        requests: list[ApprovalTicketRequest],
        *,
        total_timeout_seconds: Optional[float] = 300.0,
        poll_interval_seconds: float = 1.0,
    ) -> dict[str, ApprovalGrant]:
        return await self.request_and_wait_batch(
            requests,
            total_timeout_seconds=total_timeout_seconds,
            poll_interval_seconds=poll_interval_seconds,
        )

    async def get_approval(self, approval_id: str) -> dict[str, Any]:
        resp = await self._authed_request("GET", f"/api/sdk/approvals/{approval_id}")
        if resp.status_code != 200:
            raise ApprovalUnavailableError(
                f"Failed to poll approval ticket '{approval_id}' (HTTP {resp.status_code})"
            )
        return resp.json()

    async def cancel_approval(self, approval_id: str, *, reason: str = "SDK cancelled batch") -> None:
        try:
            await self._authed_request(
                "POST",
                f"/api/sdk/approvals/{approval_id}/cancel",
                json={"reason": reason},
            )
        except Exception as exc:
            logger.debug("Best-effort cancel failed for %s: %s", approval_id, exc)

    async def cancel_session(
        self,
        *,
        execution_id: Optional[str] = None,
        session_id: Optional[str] = None,
        reason: str = "Session killed",
    ) -> None:
        if not execution_id and not session_id:
            return
        try:
            await self._authed_request(
                "POST",
                "/api/sdk/approvals/cancel-session",
                json={"execution_id": execution_id, "session_id": session_id, "reason": reason},
            )
        except Exception as exc:
            logger.debug("Best-effort cancel_session failed: %s", exc)

    async def _cancel_remaining(self, approval_ids: list[str], *, reason: str) -> None:
        if not approval_ids:
            return
        await asyncio.gather(*(self.cancel_approval(aid, reason=reason) for aid in approval_ids), return_exceptions=True)

    async def request_and_wait_batch(
        self,
        requests: list[ApprovalTicketRequest],
        *,
        total_timeout_seconds: Optional[float] = 300.0,
        poll_interval_seconds: float = 1.0,
    ) -> dict[str, ApprovalGrant]:
        """
        Submit one approval ticket per tool call in the planner step and wait until
        ALL tickets are APPROVED with valid receipts (or fail-closed and cancel peers).
        """
        if not requests:
            return {}

        created_records: dict[str, dict[str, Any]] = {}
        req_by_tc: dict[str, ApprovalTicketRequest] = {r.tool_call_id: r for r in requests}
        pending_ids: list[str] = []

        try:
            for req in requests:
                rec = await self.create_approval(req)
                created_records[req.tool_call_id] = rec
                aid = str(rec.get("approval_id") or "")
                if not aid:
                    raise ApprovalUnavailableError("Approval creation response missing approval_id")
                pending_ids.append(aid)
        except Exception:
            await self._cancel_remaining(pending_ids, reason="Batch creation aborted")
            raise

        deadline_mono = (
            time.monotonic() + float(total_timeout_seconds)
            if total_timeout_seconds is not None and total_timeout_seconds > 0
            else None
        )
        base_interval = max(0.05, float(poll_interval_seconds))
        attempt = 0

        grants: dict[str, ApprovalGrant] = {}
        resolved_ids: set[str] = set()

        def _process_record(tc_id: str, rec: dict[str, Any]) -> None:
            status = str(rec.get("status") or "").upper()
            aid = str(rec.get("approval_id") or "")
            if status == "PENDING":
                return
            resolved_ids.add(aid)
            if status == "APPROVED":
                req = req_by_tc[tc_id]
                keys = (
                    self.approval_public_keys
                    if self.approval_public_keys is not None
                    else load_approval_public_keys()
                )
                grant = ApprovalGrant.from_backend_record(rec, public_keys=keys)
                grant.verify_against(
                    req.tool_name,
                    req.args,
                    execution_id=req.execution_id,
                    tool_call_id=req.tool_call_id,
                    expected_nonce=req.client_nonce,
                    expected_session_id=req.session_id,
                    public_keys=keys,
                )
                grants[tc_id] = grant
                return
            if status == "DENIED":
                reason = rec.get("decision_reason") or "Denied in dashboard approval queue."
                raise ApprovalDeniedError(f"Tool '{req_by_tc[tc_id].tool_name}' denied: {reason}")
            if status == "EXPIRED":
                raise ApprovalTimeoutError(f"Approval expired for tool '{req_by_tc[tc_id].tool_name}'.")
            raise ApprovalUnavailableError(
                f"Approval terminated unexpectedly with status '{status}' for tool '{req_by_tc[tc_id].tool_name}'."
            )

        try:
            if self.approval_public_keys is None:
                try:
                    await self.fetch_approval_public_keys()
                except Exception:
                    pass
            for tc_id, rec in created_records.items():
                _process_record(tc_id, rec)

            while len(grants) < len(requests):
                if deadline_mono is not None and time.monotonic() >= deadline_mono:
                    raise ApprovalTimeoutError("Timed out waiting for dashboard HITL approval.")

                step_delay = min(base_interval * (1.5 ** min(attempt, 4)), 5.0)
                if deadline_mono is not None:
                    rem = max(0.0, deadline_mono - time.monotonic())
                    step_delay = min(step_delay, rem)
                if step_delay > 0:
                    await asyncio.sleep(step_delay)
                attempt += 1

                for tc_id, req in req_by_tc.items():
                    if tc_id in grants:
                        continue
                    aid = str(created_records[tc_id]["approval_id"])
                    rec = await self.get_approval(aid)
                    created_records[tc_id] = rec
                    _process_record(tc_id, rec)

            return grants
        except Exception as exc:
            unresolved = [aid for aid in pending_ids if aid not in resolved_ids]
            await self._cancel_remaining(unresolved, reason=f"Batch aborted: {type(exc).__name__}")
            raise
