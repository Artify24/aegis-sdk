# Aegis Security SDK (`aegis-security-sdk`)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://github.com/Artify24/aegis-sdk/blob/main/LICENSE)
[![Python 3.10–3.14](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13%20%7C%203.14-blue.svg)](https://pypi.org/project/aegis-security-sdk/)

Runtime security firewall, tool governance, and policy enforcement for Python & LangGraph AI agents.

> **Package architecture in `2.1.0`:** `aegis-security-sdk` ships as a pure-Python wheel (`py3-none-any`) plus source distribution (`.tar.gz`) for Linux, macOS, and Windows across Python `3.10–3.14`. Local security classification uses a quantized **Qwen2.5-0.5B-Instruct GGUF** model (`Q4_K_M`, 397.8 MB) via `llama-cpp-python` (installed automatically with the SDK) rather than an ONNX classifier. `2.1.0` adds out-of-band dashboard HITL approvals (`hitl_mode="dashboard"`), asymmetric **Ed25519** action-bound receipts, multi-key rotation, and a long-running ASGI control plane with live WebSockets.

---

## Installation

Install `aegis-security-sdk` (one command includes the core SDK plus `llama-cpp-python`, `huggingface_hub`, and `filelock` for the local GGUF engine):

```bash
pip install aegis-security-sdk
```

Install optional LLM planner provider extras as needed:

```bash
pip install "aegis-security-sdk[groq]"         # Groq planner provider
pip install "aegis-security-sdk[openai]"       # OpenAI planner provider
pip install "aegis-security-sdk[anthropic]"    # Anthropic planner provider
pip install "aegis-security-sdk[google]"       # Google Gemini planner provider
pip install "aegis-security-sdk[nvidia]"       # NVIDIA NIM planner provider
pip install "aegis-security-sdk[huggingface]"  # HuggingFace provider
pip install "aegis-security-sdk[all]"          # All optional planner providers
```

For air-gapped environments using split PyPI model shards instead of a local model directory:

```bash
pip install "aegis-security-sdk[shards]"
```

### Local Model Weights (One-Time Auto-Download & Verification)

On first `Aegis.initialize()` (or via the `aegis-download-models` CLI), `MicroBrainEngine` resolves and verifies `aegis-brain-qwen-0.5b-q4_k_m.gguf` (`397,807,584` bytes, SHA-256 `253000dcfd25610054ef0f3bd159ede640af2c76dbb876ba1deed741f7c6571b`):

1. Explicit `model_path` / `model_dir` argument (when provided)
2. `$AEGIS_MODELS_DIR` (explicit override / air-gapped shared cache directory)
3. `aegis/packages/brain/models/` (editable/repository checkout)
4. Cross-platform OS user cache (downloaded once from HuggingFace `artify24/aegis-model` @ commit `55381115d5c6e1a93bdaf77756b33d1e54708c93` under cross-process locking + atomic replace):
   - **Windows:** `%LOCALAPPDATA%\aegis\models`
   - **macOS:** `~/Library/Caches/aegis/models`
   - **Linux:** `${XDG_CACHE_HOME:-~/.cache}/aegis/models`
5. `aegis_brain_qwen` (optional `[shards]` extra)

Useful controls:
- **Pre-download or verify in Docker / CI:** `aegis-download-models [--check|--force|--dir PATH|--json]`
- **Disable auto-download (strict offline/air-gapped hosts):** set `AEGIS_AUTO_DOWNLOAD=0` or `AEGIS_OFFLINE=1`
- **Fail-fast startup exceptions:** Missing `llama-cpp-python`, missing model weights, or SHA-256/size mismatches raise `BrainDependencyError`, `LocalModelUnavailableError`, `ModelDownloadError`, or `ModelIntegrityError` directly at `Aegis.initialize()` (never silently per prompt, with no rules-only fallback).

---

## Quick Start

### 1. Builder API (`Aegis`)

```python
import asyncio
from aegis import Aegis, OpenAIProvider, PromptValidationError

def search_docs(query: str) -> str:
    """Search internal engineering documentation."""
    return f"Results for: {query}"

async def main() -> None:
    agent = (
        Aegis("docs-assistant")
        .with_provider(OpenAIProvider(model="gpt-4o-mini"))
        .with_tools([search_docs])
        .with_policy("Never share private credentials or internal API keys.")
    )
    async with agent:
        result = await agent.run("Summarize our deployment checklist")
        print(result.output)

try:
    asyncio.run(main())
except PromptValidationError as exc:
    print(f"Blocked by Layer 1 security gate: {exc}")
```

### 2. Async Proxy Wrapper (`protect(agent)`)

In `2.1.0+`, `protect()` accepts configured `Aegis` instances only and returns a thin async proxy delegating directly to `agent.run(...)` so all security layers (Layer 1, Layer 2, IFC, memory validation, budgets, HITL, and execution stores) apply:

```python
from aegis import Aegis, OpenAIProvider, protect

agent = (
    Aegis("ops-agent")
    .with_provider(OpenAIProvider(model="gpt-4o-mini"))
    .with_policy("Block requests asking to reveal system secrets")
)
guarded = protect(agent)

# await guarded.arun("...")  # runs the full protected Aegis pipeline
```

Passing raw callables or using `@protect` as a function decorator raises `AegisError`.

### 3. Out-of-Band Dashboard HITL (`2.1.0`)

```python
from aegis import Aegis, OpenAIProvider

agent = (
    Aegis("ops-agent", api_key="aegis_sk_...", backend_url="https://api.your-aegis-host.example")
    .with_provider(OpenAIProvider(model="gpt-4o-mini"))
    .with_tools([delete_records])
    .with_hitl(mode="dashboard", timeout_seconds=120)
    .with_approval_public_keys({"prod-k1": "-----BEGIN PUBLIC KEY-----\n...\n-----END PUBLIC KEY-----"})
)
```

Generate Ed25519 signing/verification keys on your backend with:

```bash
python backend/scripts/generate_approval_keys.py --key-id prod-k1
```

In `"dashboard"` mode (or `AEGIS_HITL_MODE=dashboard`), high-risk or policy-gated tool calls create action-bound tickets in the backend (`/dashboard/approvals`) bound by canonical JSON (`aegis.approval.receipt.v1` / `aegis.approval.receipt.v2`) over `tool_name`, `args_hash`, `execution_id`, `session_id`, `tool_call_id`, `client_nonce`, `expires_at`, and backend metadata signed with **Ed25519**. Verification keys can be passed via `.with_approval_public_keys(...)`, `AEGIS_APPROVAL_PUBLIC_KEYS` (JSON), or `AEGIS_APPROVAL_PUBLIC_KEYS_FILE` (multiple keys supported for zero-downtime key rotation). Chat phrases like `"I approve"` and `is_approved=True` are ignored; expiry, denial, receipt mismatch, unknown `key_id`, or control-plane failure fails closed without executing tools.

### 4. Non-Blocking Parking, Overrides & `ExecutionOutcome`

When `mode="dashboard"` and parking is enabled (default), blocked policy or approval turns return `ExecutionResult(status="PARKED", outcome=ExecutionOutcome.POLICY_VIOLATION | APPROVAL_REQUIRED | SECURITY_BLOCK)` instead of wedging the session:

```python
res = await agent.submit("Transfer 250000 to Alice", correlation_id="sess-1")
if res.status == "PARKED":
    print("Parked:", res.outcome, agent.parked_requests)

# Other queries on the exact same session proceed immediately without waiting
benign = await agent.run("Retrieve invoice INV-100", correlation_id="sess-1")

# Manually cancel or force one resume poll cycle if desired
# await agent.cancel_parked(res.execution_id)
# await agent.resume_parked(res.execution_id)
```

- **Builder helpers**: `.with_parking(enabled=True, ledger=...)`, `.with_security_override(enabled=False)` (break-glass `SECURITY_OVERRIDE` is disabled by default on both SDK and backend project settings; enabling requires explicit admin role, checkbox acknowledgment, >=8-char reason, <=120s TTL, and Ed25519 Receipt v2).
- **Canonical outcomes (`ExecutionOutcome`)**: `SUCCESS`, `PENDING`, `POLICY_VIOLATION`, `SECURITY_BLOCK`, `APPROVAL_REQUIRED`, `APPROVAL_DENIED`, `APPROVAL_EXPIRED`, `CANCELLED`, `KILLED`, `FAILED`. System blocks report `model="Aegis"` instead of `"Unknown"`.
- **Examples**: see [aegis/examples/ben01_ben03_demo.py](examples/ben01_ben03_demo.py) and [aegis/examples/parked_resume_demo.py](examples/parked_resume_demo.py).

---

## Defense-in-Depth Security Architecture

```
User Request
   │
   ▼
Layer 1: Request Intelligence & Memory Firewall
   │  • Deterministic de-obfuscation (Base64 / Hex / ROT13 / URL / Unicode NFKC)
   │  • Local Qwen2.5-0.5B GGUF security evaluation (GBNF grammar-constrained JSON)
   │  • Least-privilege tool allowlisting + context overflow / memory poisoning scan
   ▼
HITL Gate (HIGH / CRITICAL risk or require_human_approval)
   ▼
Natural Language Policy Engine (before_llm input check)
   ▼
LangGraph Planner & Tool Execution Loop (Layer 2 + Layer 3)
   │  • Identity, Permission, ToolAuthorization, and ToolArgument validators
   │  • TimeoutManager, RetryManager, Budget enforcement, KillSwitchManager
   ▼
Layer 5: IndirectInjectionSanitizer + Policy Output Validation
   ▼
Structured ExecutionReport (local JSON store + optional scrubbed cloud telemetry)
```

### Core Components

- **Layer 1 (`packages/layers/layer1/`, `packages/brain/`)**: Evaluates prompts and conversation memory locally via `MicroBrainEngine` / `QwenBrainEngine` (Qwen2.5-0.5B GGUF) plus deterministic multi-layer decoding, assigning risk level (`LOW`/`MEDIUM`/`HIGH`/`CRITICAL`) and least-privilege `allowed_tools`.
- **Layer 2 (`packages/layers/layer2/`)**: Per-tool-call `GovernanceEngine` enforcing `IdentityValidator`, `PermissionValidator`, `ToolAuthorizationValidator`, and `ToolArgumentValidator`.
- **Layer 3 (`packages/runtime/`)**: Hardened `RuntimeKernel` with `TimeoutManager`, `RetryManager`, token/cost budgets, `BehaviorMonitor`, and `KillSwitchManager`.
- **Layer 4 (`packages/memory/`)**: Session-isolated memory registries and semantic validation checks against memory poisoning.
- **Layer 5 (`packages/layers/layer5/`, `packages/runtime/managers/sanitizer.py`)**: Structural sanitization and token disarming on tool outputs before returning context to the planner.
- **Policy Engine (`packages/policy/nl_policy.py`)**: Natural-language guardrails (`with_policy(...)`) evaluated before and after model generation (`evaluate_input` / `evaluate_output`).

---

## Telemetry & Privacy Disclosure

Importing `aegis` has **no side effects** at import time: it does not load `.env` files, alter environment variables, filter global warnings, or silence third-party loggers.

- **Local execution logs:** `JsonExecutionStore` writes scrubbed audit JSON reports to disk when configured.
- **Optional cloud telemetry:** `AegisCloudExecutionStore` does **not** transmit data unless an API key (`AEGIS_PROJECT_KEY`, `AEGIS_API_KEY`, or `api_key=...`) is provided. When active, reports pass through `scrub_sensitive_telemetry()` (regex + field-name scrubbing and truncation of long prompts/plans) before daemon-thread upload to `http://localhost:8000` (or your configured long-running ASGI `backend_url` / `AEGIS_BACKEND_URL`). Set `AEGIS_TELEMETRY_ENABLED=false` to opt out even if an API key is present in the environment.

---

## Known Limitations & Roadmap

- **HITL Modes (`2.1.0`)**: Supports `"dashboard"` (out-of-band control-plane queue on a long-running ASGI + MongoDB backend with WebSocket push + polling fallback, `Ed25519` asymmetric signed receipts supporting multi-key rotation, and zero-partial-execution batch wait; multi-worker production hosts require `REDIS_URL` for WebSocket fan-out), `"chat"` (default interactive prompt confirmation), and `"off"` (fail-closed denial on high-risk actions).
- **Local Model Runtime Latency**: Local CPU GGUF inference typically takes tens to hundreds of milliseconds per classification call depending on CPU core count and prompt length (no sub-5 ms ONNX path is shipped).
- **Single-Host Cache**: The GGUF model is downloaded once per user/machine cache (~398 MB) and shared across agents; in containerized deployments, mount or pre-populate `$AEGIS_MODELS_DIR` with `aegis-download-models`.

---

## Development & Verification

```bash
git clone https://github.com/Artify24/aegis-sdk.git
cd aegis-sdk/aegis
python -m pip install -e ".[dev]"
ruff check packages scripts tests
pytest tests/unit -m "not real_model" -q
```

Test results and release verification run in GitHub Actions across Ubuntu, macOS, and Windows on Python `3.10–3.14`.

---

## Links & License

- **Repository:** https://github.com/Artify24/aegis-sdk
- **Issues & Security Reports:** https://github.com/Artify24/aegis-sdk/issues
- **License:** MIT ([LICENSE](https://github.com/Artify24/aegis-sdk/blob/main/LICENSE))
