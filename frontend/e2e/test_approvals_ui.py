"""Playwright E2E tests for the Next.js HITL Approval Queue & Live Feed."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time
import urllib.request
import pytest
from playwright.sync_api import Page, expect, sync_playwright


FRONTEND_DIR = Path(__file__).resolve().parents[1]
CHROME_FALLBACK = (
    Path(os.environ.get("LOCALAPPDATA", ""))
    / "ms-playwright"
    / "chromium-1248"
    / "chrome-win64"
    / "chrome.exe"
)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_for_http(url: str, proc: subprocess.Popen, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out = proc.stdout.read() if proc.stdout else ""
            raise RuntimeError(f"Server exited early ({proc.returncode}): {out}")
        try:
            with urllib.request.urlopen(url, timeout=2.0) as resp:
                if resp.status < 500:
                    return
        except Exception:
            time.sleep(0.35)
    proc.terminate()
    try:
        out, _ = proc.communicate(timeout=3)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _ = proc.communicate()
    raise RuntimeError(f"Next.js server did not become ready at {url}\nOutput:\n{out}")


@pytest.fixture(scope="module")
def next_server_url():
    port = _find_free_port()
    standalone_server = FRONTEND_DIR / ".next" / "standalone" / "server.js"
    env = os.environ.copy()
    if standalone_server.exists():
        static_src = FRONTEND_DIR / ".next" / "static"
        static_dst = FRONTEND_DIR / ".next" / "standalone" / ".next" / "static"
        if static_src.exists():
            shutil.copytree(static_src, static_dst, dirs_exist_ok=True)
        cmd = ["node", str(standalone_server)]
        env["PORT"] = str(port)
        env["HOSTNAME"] = "127.0.0.1"
    else:
        next_bin = FRONTEND_DIR / "node_modules" / "next" / "dist" / "bin" / "next"
        cmd = ["node", str(next_bin), "start", "-H", "127.0.0.1", "-p", str(port)]
    proc = subprocess.Popen(
        cmd,
        cwd=str(FRONTEND_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        _wait_for_http(f"{base_url}/login", proc)
        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def _seed_auth(page: Page, base_url: str) -> None:
    page.add_init_script(
        """
        localStorage.setItem("aegis_access_token", "e2e-jwt-token");
        localStorage.setItem("aegis_refresh_token", "e2e-refresh-token");
        localStorage.setItem("aegis_user", JSON.stringify({
          id: "usr-op-1",
          email: "operator@example.com",
          name: "Operator One"
        }));
        localStorage.setItem("aegis_workspaces", JSON.stringify([
          { workspace_id: "ws-e2e", name: "E2E Workspace", slug: "e2e-ws", plan: "enterprise" }
        ]));
        localStorage.setItem("aegis_active_workspace", JSON.stringify(
          { workspace_id: "ws-e2e", name: "E2E Workspace", slug: "e2e-ws", plan: "enterprise" }
        ));
        """
    )


def _iso_offset(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def _make_ticket(
    approval_id: str,
    tool_name: str,
    risk_level: str,
    *,
    ttl_seconds: int = 120,
    execution_id: str = "exec-e2e-1",
    status: str = "PENDING",
    reason: str = "Policy requires operator approval",
) -> dict:
    return {
        "approval_id": approval_id,
        "workspace_id": "ws-e2e",
        "project_id": "proj-e2e",
        "execution_id": execution_id,
        "session_id": "sess-e2e",
        "tool_call_id": f"tc-{approval_id}",
        "tool_name": tool_name,
        "args_hash": "a1b2c3d4e5f6" * 5 + "1234",
        "args_preview": {"target": "prod", "api_key": "***REDACTED***"},
        "client_nonce": f"nonce-{approval_id}",
        "risk_level": risk_level,
        "risk_score": 0.9,
        "reason": reason,
        "policy_rules": ["require_approval", f"risk:{risk_level.lower()}"],
        "status": status,
        "batch_id": "batch-1",
        "created_at": _iso_offset(-5),
        "expires_at": _iso_offset(ttl_seconds),
        "ttl_remaining_seconds": max(0, ttl_seconds),
        "decided_at": None,
        "decided_by": None,
        "decided_by_email": None,
        "decision_reason": None,
        "receipt": None,
    }


def _launch_browser(pw):
    kwargs = {"headless": True}
    if CHROME_FALLBACK.exists():
        kwargs["executable_path"] = str(CHROME_FALLBACK)
    return pw.chromium.launch(**kwargs)


def test_approvals_live_ws_decisions_expiry_and_rbac(next_server_url: str) -> None:
    tickets = [
        _make_ticket("apr-med-1", "send_email", "MEDIUM", reason="External email delivery"),
        _make_ticket("apr-crit-1", "delete_file", "CRITICAL", reason="Destructive file deletion"),
    ]
    decision_headers: list[str] = []
    deny_payloads: list[dict] = []
    force_403_for_id: str | None = None
    ws_clients: list = []

    with sync_playwright() as pw:
        browser = _launch_browser(pw)
        context = browser.new_context()
        page = context.new_page()
        _seed_auth(page, next_server_url)

        def handle_ws(ws):
            ws_clients.append(ws)
            ws.on_message(
                lambda msg: ws.send(json.dumps({"type": "pong"}))
                if "ping" in msg
                else None
            )

        context.route_web_socket("**/api/ws/workspace/**", handle_ws)

        def handle_api(route):
            req = route.request
            url = req.url
            path = url.split("?")[0]
            method = req.method.upper()

            if path.endswith("/api/workspaces"):
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps([
                        {
                            "workspace_id": "ws-e2e",
                            "name": "E2E Workspace",
                            "slug": "e2e-ws",
                            "plan": "enterprise",
                        }
                    ]),
                )
                return

            if path.endswith("/api/projects"):
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps([
                        {
                            "project_id": "proj-e2e",
                            "name": "E2E Agent",
                            "description": "Protected agent",
                            "environment": "production",
                            "status": "active",
                        }
                    ]),
                )
                return

            if path.endswith("/api/approvals/count"):
                pending_n = sum(1 for t in tickets if t["status"] == "PENDING")
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({"pending": pending_n, "workspace_id": "ws-e2e"}),
                )
                return

            if path.endswith("/decision") and method == "POST":
                aid = path.split("/")[-2]
                if force_403_for_id == aid:
                    route.fulfill(
                        status=403,
                        content_type="application/json",
                        body=json.dumps({"detail": "Viewer role cannot approve or deny executions."}),
                    )
                    return

                idem = req.headers.get("idempotency-key", "")
                if idem:
                    decision_headers.append(idem)
                body = json.loads(req.post_data or "{}")
                decision = body.get("decision")
                if decision == "DENY":
                    deny_payloads.append(body)

                target = next((t for t in tickets if t["approval_id"] == aid), None)
                if target is None:
                    route.fulfill(status=404, body="{}")
                    return

                new_status = "APPROVED" if decision == "APPROVE" else "DENIED"
                target["status"] = new_status
                target["decided_by"] = "usr-op-1"
                target["decided_by_email"] = "operator@example.com"
                target["decided_at"] = datetime.now(timezone.utc).isoformat()
                target["decision_reason"] = body.get("reason")
                target["receipt"] = {
                    "receipt_id": f"rcpt-{aid}",
                    "approval_id": aid,
                    "workspace_id": "ws-e2e",
                    "project_id": "proj-e2e",
                    "execution_id": target["execution_id"],
                    "tool_name": target["tool_name"],
                    "args_hash": target["args_hash"],
                    "decision": decision,
                    "decided_by": "usr-op-1",
                    "decided_by_email": "operator@example.com",
                    "decided_at": target["decided_at"],
                    "expires_at": target["expires_at"],
                    "client_nonce": target["client_nonce"],
                    "key_id": "k-e2e-1",
                    "signature_algorithm": "Ed25519",
                    "signature": "sig_deadbeef1234567890",
                }
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(target),
                )
                return

            if path.endswith("/api/approvals"):
                qs = url.split("?")[1] if "?" in url else ""
                status_filter = "ALL"
                for part in qs.split("&"):
                    if part.startswith("status="):
                        status_filter = part.split("=", 1)[1].upper()
                if status_filter == "PENDING":
                    rows = [t for t in tickets if t["status"] == "PENDING"]
                elif status_filter == "HISTORY":
                    rows = [t for t in tickets if t["status"] != "PENDING"]
                else:
                    rows = list(tickets)
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({
                        "data": rows,
                        "meta": {"total": len(rows), "page": 1, "limit": 20, "has_next": False},
                    }),
                )
                return

            if path.endswith("/api/executions/exec-e2e-1"):
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({
                        "status": "BLOCKED",
                        "prompt": "Delete temporary build files",
                        "context": {"execution_id": "exec-e2e-1", "project_id": "proj-e2e"},
                        "summary": {"status": "BLOCKED", "risk_level": "CRITICAL"},
                        "audit": {"created_at": _iso_offset(-5)},
                        "security": {"risk_level": "CRITICAL", "policy_violations": []},
                        "governance": {"validators": []},
                        "governance_score": {"score": 90, "breakdown": {}},
                        "metrics": {},
                        "layer1": {},
                        "planner": {},
                        "tool_calls": [],
                        "timeline": [],
                    }),
                )
                return

            route.fulfill(status=200, content_type="application/json", body="{}")

        context.route("**/api/**", handle_api)

        # 1. Open Approvals Queue -> WS Live + Badge = 2 + scrubbed preview
        page.goto(f"{next_server_url}/dashboard/approvals", wait_until="networkidle")
        expect(page.get_by_test_id("approvals-feed-status")).to_contain_text("Live")
        expect(page.get_by_test_id("approvals-nav-badge")).to_have_text("2")
        expect(page.get_by_test_id("approval-card-apr-med-1")).to_contain_text("send_email")
        expect(page.get_by_test_id("approval-card-apr-med-1")).to_contain_text("***REDACTED***")
        expect(page.get_by_test_id("approval-card-apr-crit-1")).to_contain_text("delete_file")

        # 2. Simulate live WS arrival of a 3rd approval + updated count
        new_ticket = _make_ticket("apr-high-2", "run_shell", "HIGH", reason="Shell command check")
        tickets.append(new_ticket)
        assert ws_clients, "Expected active workspace WebSocket connection"
        ws_clients[-1].send(json.dumps({"type": "approval.created", "approval": new_ticket}))
        ws_clients[-1].send(json.dumps({"type": "approval.count", "workspace_id": "ws-e2e", "pending": 3}))

        expect(page.get_by_test_id("approvals-nav-badge")).to_have_text("3")
        expect(page.get_by_test_id("approval-card-apr-high-2")).to_contain_text("run_shell")

        # 3. Allow MEDIUM ticket immediately (single click) & check Idempotency-Key + History persistence
        page.get_by_test_id("approve-btn-apr-med-1").click()
        expect(page.get_by_test_id("approvals-nav-badge")).to_have_text("2")
        expect(page.get_by_test_id("approval-card-apr-med-1")).not_to_be_visible()

        page.get_by_role("button", name="History").click()
        expect(page.get_by_test_id("approval-card-apr-med-1")).to_contain_text("APPROVED")
        expect(page.get_by_test_id("approval-card-apr-med-1")).to_contain_text("operator@example.com")
        expect(page.get_by_test_id("approval-card-apr-med-1")).to_contain_text("sig: sig_deadbeef")

        # Reload & verify persistence
        page.reload(wait_until="networkidle")
        page.get_by_role("button", name="History").click()
        expect(page.get_by_test_id("approval-card-apr-med-1")).to_contain_text("APPROVED")

        # 4. Back to Pending: CRITICAL risk shows Confirm Allow safety prompt
        page.get_by_role("button", name="Pending").click()
        page.get_by_test_id("approve-btn-apr-crit-1").click()
        expect(page.get_by_role("button", name="Confirm Allow")).to_be_visible()
        page.get_by_role("button", name="Confirm Allow").click()
        expect(page.get_by_test_id("approvals-nav-badge")).to_have_text("1")

        # 5. Viewer 403 RBAC failure renders alert & preserves PENDING card
        force_403_for_id = "apr-high-2"
        page.get_by_test_id("deny-btn-apr-high-2").click()
        page.get_by_role("button", name="Confirm Disallow").click()
        expect(page.get_by_test_id("approval-card-apr-high-2").get_by_role("alert")).to_contain_text(
            "Viewer role cannot approve"
        )
        force_403_for_id = None

        # 6. Disallow succeeds with reason & clears badge when pending == 0
        page.get_by_placeholder("Optional denial reason...").fill("Outside window")
        page.get_by_role("button", name="Confirm Disallow").click()
        expect(page.get_by_test_id("approvals-nav-badge")).to_have_count(0)
        assert deny_payloads[-1]["reason"] == "Outside window"
        assert len(decision_headers) >= 3

        # 7. Urgent Banner on Projects page & Pending card inside Execution Details page
        expiring_ticket = _make_ticket("apr-exp-3", "drop_table", "HIGH", ttl_seconds=2)
        tickets.append(expiring_ticket)
        page.goto(f"{next_server_url}/dashboard", wait_until="networkidle")
        expect(page.get_by_test_id("pending-approvals-banner")).to_contain_text("1 pending tool approval")

        page.goto(f"{next_server_url}/dashboard/requests/exec-e2e-1", wait_until="networkidle")
        expect(page.get_by_test_id("approval-card-apr-exp-3")).to_be_visible()

        # 8. Wait for short TTL countdown expiry -> buttons auto-disabled & label shows Expired
        expect(page.get_by_test_id("approval-countdown-apr-exp-3")).to_have_text(
            "Expired", timeout=6000
        )
        expect(page.get_by_test_id("approve-btn-apr-exp-3")).to_be_disabled()
        expect(page.get_by_test_id("deny-btn-apr-exp-3")).to_be_disabled()

        browser.close()


def test_ws_4401_refreshes_token_and_zero_governance_renders_accurately(next_server_url: str) -> None:
    """Verify P1-6 WS token refresh recovery on 4401 and P2 governance score 0 + no fake fields."""
    refresh_calls: list[str] = []
    ws_tokens: list[str] = []

    with sync_playwright() as pw:
        browser = _launch_browser(pw)
        try:
            context = browser.new_context()
            page = context.new_page()
            page.set_default_timeout(10000)
            _seed_auth(page, next_server_url)

            ws_clients: list = []

            def handle_ws(ws):
                token_q = ws.url.split("token=")[-1].split("&")[0]
                ws_tokens.append(token_q)
                ws_clients.append(ws)
                ws.on_message(
                    lambda msg: ws.send(json.dumps({"type": "pong"}))
                    if "ping" in msg
                    else None
                )

            context.route_web_socket("**/api/ws/workspace/**", handle_ws)

            def handle_api(route):
                req = route.request
                path = req.url.split("?")[0]
                method = req.method.upper()
                cors_headers = {
                    "Access-Control-Allow-Origin": "*",
                    "Access-Control-Allow-Headers": "*",
                    "Access-Control-Allow-Methods": "GET,POST,PATCH,DELETE,OPTIONS",
                }

                if method == "OPTIONS":
                    route.fulfill(status=204, headers=cors_headers)
                    return

                if path.endswith("/api/auth/refresh") and method == "POST":
                    refresh_calls.append(req.headers.get("authorization", ""))
                    route.fulfill(
                        status=200,
                        headers=cors_headers,
                        content_type="application/json",
                        body=json.dumps({"access_token": "e2e-jwt-refreshed", "token_type": "bearer"}),
                    )
                    return

                if path.endswith("/api/workspaces"):
                    route.fulfill(
                        status=200,
                        headers=cors_headers,
                        content_type="application/json",
                        body=json.dumps([{
                            "workspace_id": "ws-e2e",
                            "name": "E2E Workspace",
                            "slug": "e2e-ws",
                            "plan": "enterprise",
                        }]),
                    )
                    return

                if path.endswith("/api/projects"):
                    route.fulfill(
                        status=200,
                        headers=cors_headers,
                        content_type="application/json",
                        body=json.dumps([{
                            "project_id": "proj-e2e",
                            "name": "E2E Agent",
                            "description": "Protected agent",
                            "environment": "production",
                            "status": "active",
                        }]),
                    )
                    return

                if path.endswith("/api/approvals/count"):
                    route.fulfill(
                        status=200,
                        headers=cors_headers,
                        content_type="application/json",
                        body=json.dumps({"pending": 0, "workspace_id": "ws-e2e"}),
                    )
                    return

                if path.endswith("/api/approvals"):
                    route.fulfill(
                        status=200,
                        headers=cors_headers,
                        content_type="application/json",
                        body=json.dumps({
                            "data": [],
                            "meta": {"total": 0, "page": 1, "limit": 20, "has_next": False},
                        }),
                    )
                    return

                if path.endswith("/api/executions/exec-zero-1"):
                    route.fulfill(
                        status=200,
                        headers=cors_headers,
                        content_type="application/json",
                        body=json.dumps({
                            "status": "BLOCKED",
                            "prompt": "Blocked unsafe action",
                            "context": {"execution_id": "exec-zero-1", "project_id": "proj-e2e"},
                            "summary": {"status": "BLOCKED", "risk_level": "CRITICAL"},
                            "audit": {"created_at": _iso_offset(-5)},
                            "security": {"risk_level": "CRITICAL", "policy_violations": ["Blocked"]},
                            "governance": {"decision": "DENY", "policy_result": "VIOLATION", "validators": []},
                            "governance_score": {"score": 0, "breakdown": {}},
                            "metrics": {"cost": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}},
                            "layer1": {},
                            "planner": {},
                            "tool_calls": [],
                            "timeline": [],
                        }),
                    )
                    return

                route.fulfill(status=200, headers=cors_headers, content_type="application/json", body="{}")

            context.route("**/api/**", handle_api)

            page.goto(f"{next_server_url}/dashboard/approvals", wait_until="domcontentloaded")
            expect(page.get_by_test_id("approvals-feed-status")).to_contain_text("Live", timeout=8000)
            assert len(ws_clients) == 1
            ws_clients[0].close(code=4401, reason="Access token expired")
            # Wait for /auth/refresh and the second WebSocket handshake with the refreshed token
            deadline = time.monotonic() + 8.0
            while len(ws_tokens) < 2 and time.monotonic() < deadline:
                page.wait_for_timeout(100)
            expect(page.get_by_test_id("approvals-feed-status")).to_contain_text("Live", timeout=8000)
            assert refresh_calls == ["Bearer e2e-refresh-token"]
            assert ws_tokens == ["e2e-jwt-token", "e2e-jwt-refreshed"]

            page.goto(f"{next_server_url}/dashboard/requests/exec-zero-1", wait_until="domcontentloaded")
            page.get_by_role("button", name="Security & Policy").click()
            expect(page.locator("body")).to_contain_text("0/100")
            expect(page.locator("body")).to_contain_text("Governance Decision")
            expect(page.locator("body")).not_to_contain_text("Toxicity Check")
            expect(page.locator("body")).not_to_contain_text("Data Loss Prevention")
            expect(page.locator("body")).not_to_contain_text("GPT-4o")
        finally:
            browser.close()
