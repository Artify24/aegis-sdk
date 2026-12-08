# Changelog

All notable changes to `aegis-security-sdk`, the Aegis Cloud backend, and the Next.js dashboard are documented in this file.

## [2.1.1] - 2026-12-07

### Highlights
- **SDK BEN-01 / BEN-03 Remediation & Planner Retry**: Separated read-only tools via `ToolSemantics` + `FINANCIAL_READ`, added evidence-gated `DATA_EXFILTRATION` calibration, and added one-shot tool-schema repair retries.
- **Non-Blocking Parked Executions & Exact-Action Resume**: Introduced `ExecutionOutcome`, `BlockKind`, `ApprovalKind`, `ExecutionStatus.PARKED`, `SessionTranscript`, `ParkedLedger`, `ResumeWorker`, shared `ToolRunner`, Receipt v2 (`Ed25519`, `aegis.approval.receipt.v2`), two-step prompt-scope `SECURITY_OVERRIDE` gating (`security_override_enabled=False` by default), and `display_model="Aegis"`.
- **Backend & Dashboard Integration**: Added workspace role checks, project `security_override_enabled` toggle, `GET /api/metrics`, WebSocket `execution.parked` / `execution.resumed` / `execution.outcome` live updates, `ParkedExecutionBanner`, and outcome/override UI gates.

## [2.1.0] - 2026-12-06

### Breaking Changes

- **`protect()` now accepts `Aegis` instances only**:
  - Removed the partial `_ProtectedAgent` wrapper that skipped Layer 2 tool validation, memory validation, budgets, and execution stores.
  - Passing raw callables or using `@protect(...)` as a function decorator now raises `AegisError`. Construct a full `Aegis(...).with_provider(...).with_tools(...).with_policy(...)` instance and pass it to `protect(agent)`.
- **Forced re-login due to strict JWT `type="access"` enforcement**:
  - Control-plane HTTP and WebSocket auth endpoints now require explicit `type: "access"` JWTs (`auth_service.py` / `access_service.py`). Refresh tokens, SDK tokens, and legacy untyped JWTs are rejected on dashboard routes, so existing signed-in browser sessions must re-login.
- **Asymmetric Ed25519 approval receipt signing & verification (HMAC removed)**:
  - Out-of-band dashboard HITL receipts use Ed25519 signatures exclusively (`key_id`, `signature_algorithm="Ed25519"`, domain separator `aegis.approval.receipt.v1`).
  - **Backend configuration required**: Set `APPROVAL_RECEIPT_PRIVATE_KEY` and `APPROVAL_RECEIPT_KEY_ID` (generate keys via `python backend/scripts/generate_approval_keys.py --key-id <id>`). Startup fails fast when dashboard HITL is enabled without signing keys.
  - **SDK configuration required**: `Aegis(..., hitl_mode="dashboard")` requires verification public keys via `Aegis.with_approval_public_keys({key_id: pub_pem})`, `AEGIS_APPROVAL_PUBLIC_KEYS`, or `AEGIS_APPROVAL_PUBLIC_KEYS_FILE` (supports multiple public keys for zero-downtime rotation).
- **Long-running ASGI backend required (Vercel/serverless removed)**:
  - Deleted `backend/vercel.json`, `backend/api/`, and Vercel CORS/hosting defaults (`DEFAULT_BACKEND_URL` is now `http://localhost:8000`).
  - The backend now requires a long-running ASGI host (e.g. `uvicorn`) with lifespan support for WebSocket approval events and background approval expiry sweeping.
  - Multi-worker production deployments (`ENVIRONMENT=production` with workers > 1) require `REDIS_URL` and fail fast on startup if omitted.

### Security & Multi-Tenancy

- Fixed Ed25519 signature verification and canonical JSON signing fixture parity across `backend/app/services/approval_service.py` and `aegis/packages/hitl/binding.py`.
- Preserved `hitl_mode`, `approval_client`, and `approval_public_keys` across dynamic `register_tool()` / `unregister_tool()` graph rebuilds.
- Fixed SDK caller `allowed_tools` intersection across Layer 1, Planner tool binding, Executor `ToolScopeInvariantGuard`, and Layer 2 `ToolScopeValidator`.
- Hardened raw-input validation (`validate_raw_input`) before normalization/truncation in Layer 1 and `QwenBrainEngine.predict()` with NUL/bidi/delimiter blocking and sliding-window chunk scanning across `n_ctx`.
- Scanned the full persisted LangGraph message history in `MemoryValidationStage` (removing the `[-4:]` blind spot), fixed `validation_result["memory_safe"]` updates when `model_scan` flags content, and wired `context` policies through `MemoryManager.read()` and `search()`.
- Isolated per-session state (`_session_states`) and session-scoped `KillSwitchManager` cancellation callbacks by `correlation_id`.
- Standardized mode normalization (`"enforce"` / `"monitor"`, `"monitoring"` -> `"monitor"`) via shared `normalize_aegis_mode()`, rejecting unknown modes fail-closed.
- Enforced multi-tenant `workspace_id` ownership, strict workspace RBAC roles, project-scoped `execution_id` idempotency with compound MongoDB indexes, unique registration slugs, rate limiting on auth routes, and zero traceback leaks.

### SDK, Dashboard & Frontend

- Sliced planner token, LLM call, `tool_telemetry`, and `execution_plan` metrics strictly to the active turn and added `estimated_cost_usd` calculation.
- Exposed `ExecutionResult.report` and `Aegis.last_report`; forwarded `event_bus`, `temperature`, `max_tokens`, `timeout_seconds`, and `fallback_model` cleanly through `RuntimeFactory.build`.
- Deleted all mock Next.js `/api/*` routes and `frontend/lib/db.ts`.
- Added single-flight `/auth/refresh` locking (`refreshAccessToken`) and automatic WebSocket `4401` reconnect recovery in `LiveEventsProvider` and `useLiveExecutions`.
- Fixed governance score `0` rendering (`0/100`), removed fake placeholder fields (`toxicContent`, `dataLossPrevention`, `"GPT-4o"`), surfaced real Ed25519 receipt key/algorithm metadata, replaced fake stubs on Settings and Forgot Password pages, and resolved all ESLint errors and warnings.
