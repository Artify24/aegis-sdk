# Changelog (`aegis-security-sdk`)

See the root [CHANGELOG.md](../CHANGELOG.md) for full release notes across `aegis-security-sdk`, Aegis Cloud backend, and the Next.js dashboard.

## [2.1.2] - 2026-12-08

### Fixes & Improvements

- **Zero-Config Cloud Dashboard HITL & Key Discovery**: Auto-enables `hitl_mode="dashboard"` when `api_key` and `backend_url` are set (unless overridden) and discovers Ed25519 receipt verification keys from `/api/sdk/approvals/public-keys`.
- **Unified Non-Blocking Approval Queue Routing**: Routes Layer 1 prompt/memory validation blocks, Layer 2 `GovernanceEngine` blocks and non-caller tool-scope mismatches, `NaturalLanguagePolicy` empty/deferred blocks, and `ResultNormalizer` indirect-injection blocks into signed-receipt approval tickets without blocking concurrent requests or activating session kill switches prematurely.
- **Idempotent Verified Resume & Concurrency**: Honors verified Ed25519 `ApprovalGrant`s across `ToolAuthorizationValidator`, `ToolArgumentValidator`, `ResultNormalizer` (`bypass_model_scan=True`), `PolicyHook.after_llm`, and `_resume_prompt_scope`; executes multiple approved batches concurrently in `ResumeWorker.tick()`.

## [2.1.1] - 2026-12-07

### Fixes & Improvements

- **BEN-01 Read-Only Policy Exemption**: Added `ToolSemantics` (`READ_ONLY` vs mutating/transfer/destructive actions) and `FINANCIAL_READ` intent separation so read-only lookups (`get_invoice`) never trip transfer-threshold HITL policies, including read-only safe siblings batched alongside transfer tools.
- **BEN-03 Evidence-Gated Calibration**: Calibrated `DATA_EXFILTRATION` verdicts in `verdict_policy.py` against corroborated sensitive source + external sink + egress verb signals, and offloaded blocking Qwen calls with `asyncio.to_thread`.
- **Planner Tool-Schema Repair Retry**: Auto-retries once on transient `tool_use_failed` / malformed tool-call syntax errors with schema feedback and records `planner.tool_schema_retries`.
- **Non-Blocking Parked Executions & Exact-Action Resume**: Added `ExecutionOutcome`, `BlockKind`, `ApprovalKind`, `ParkedLedger`, isolated per-execution LangGraph threads (`{session_id}:{execution_id}`) + `SessionTranscript`, `ResumeWorker`, `ToolRunner.execute_one`, Receipt v2 (`aegis.approval.receipt.v2`), two-step prompt-scope `SECURITY_OVERRIDE` gating (disabled by default), and `"Aegis"` display attribution on system blocks.

## [2.1.0] - 2026-12-06

### Breaking Changes

- `protect()` accepts `Aegis` instances only (`AegisError` raised for raw callables or decorators).
- `hitl_mode="dashboard"` uses Ed25519 asymmetric approval receipt signatures exclusively (HMAC removed) and requires verification public keys (`Aegis.with_approval_public_keys`, `AEGIS_APPROVAL_PUBLIC_KEYS`, or `AEGIS_APPROVAL_PUBLIC_KEYS_FILE`) at `Aegis.initialize()`.
- `DEFAULT_BACKEND_URL` changed from Vercel serverless to `http://localhost:8000` (backend requires a long-running ASGI process with lifespan support; forced re-login on `type="access"` JWTs).

### Fixes & Improvements

- Preserved `hitl_mode` and Ed25519 keys across `register_tool()` / `unregister_tool()` rebuilds.
- Fixed per-request `allowed_tools` enforcement across Layer 1, Planner, Executor, and `ToolScopeValidator`.
- Hardened raw-input validation before normalization (`NUL`, bidi overrides, chat delimiters, max raw length, sliding-window `n_ctx` scan).
- Audited full persisted conversation history in `MemoryValidationStage` and propagated `context` to `MemoryManager.read()` / `search()`.
- Isolated session state and kill-switch cancellables per `correlation_id`.
- Unified strict `normalize_aegis_mode()`.
- Fixed per-turn token/plan/tool telemetry slicing, cost estimation, builder parameter forwarding, and `ExecutionResult.report` / `Aegis.last_report`.
