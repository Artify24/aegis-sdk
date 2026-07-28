# 🛡️ Aegis — Enterprise AI Governance & Runtime Platform

> **"Kubernetes for AI Agents"** — A transparent governance, security, and observability platform that sits above AI agent frameworks to inspect, control, and audit every execution in real-time.

---

## 🌟 Overview

**Aegis** allows developers to use their preferred AI frameworks (**Native Aegis SDK**, **LangGraph**, **CrewAI**, or raw LLMs) while transparently enforcing enterprise security, policy guardrails, human-in-the-loop approvals, and full observability.

Rather than replacing existing agent frameworks, Aegis acts as the **governance plane** wrapping around them.

```
                                  +-----------------------+
                                  |   User / Developer    |
                                  +-----------+-----------+
                                              |
                                              v
                              +---------------+---------------+
                              |           AEGIS SDK           |
                              |  +-------------------------+  |
                              |  | Layer 1: Intelligence   |  |  <-- Intent, Risk (0-1), Prompt Injection
                              |  | Layer 2: Governance     |  |  <-- Policy Check, Tool Argument Sanitization
                              |  | Layer 3: Runtime Control|  |  <-- LangGraph Engine / Framework Adapters
                              |  | Layer 4: Observability  |  |  <-- ExecutionReport, Governance Score
                              |  +-------------------------+  |
                              +---------------+---------------+
                                              |
                                     POST Telemetry (Background)
                                              v
                              +---------------+---------------+
                              |         AEGIS BACKEND         |
                              |   FastAPI + MongoDB Engine    |
                              +---------------+---------------+
                                              |
                                        REST API / WS
                                              v
                              +---------------+---------------+
                              |        AEGIS DASHBOARD        |
                              |    Next.js 15 App Router      |
                              +-------------------------------+
```

---

## 🛡️ Architecture: The 4 Governance Layers

Aegis processes every agent execution through a 4-layer security pipeline:

### 🧠 Layer 1: Request Intelligence & Intent Analysis
- **Unified Request Analyzer**: Runs an independent security LLM call (`GROQ_API_KEY_AEGIS`, `temperature=0.0`) before any agent execution begins.
- **Prompt Injection & Jailbreak Defense**: Classifies intent, detects risk flags (`prompt_injection`, `jailbreak`, `unauthorized_access`), and assigns a deterministic risk score (`0.0` to `1.0`) and risk level (`LOW`, `MEDIUM`, `HIGH`, `CRITICAL`).
- **Principle of Least Privilege**: Dynamically computes `allowed_tools` needed for the request, blocking unnecessary tool access.

### ⚖️ Layer 2: Execution Governance & Trust Boundary
- **Validator Chain**: Intercepts every proposed tool call before execution:
  - `IdentityValidator`: Verifies user authentication and session tokens.
  - `PermissionValidator`: Enforces role-based access control (RBAC).
  - `ToolAuthorizationValidator`: Verifies the tool is present in Layer 1's `allowed_tools`.
  - `ToolArgumentValidator`: Sanitizes tool arguments — prevents SQL injection in table parameters, validates JSON formatting, and blocks path traversal (`../`, `..\`) and script execution commands (`DROP TABLE`, `eval()`).
- **Human-in-the-Loop (HITL) Approvals**: High-risk operations (e.g., table backups, mass updates, system rollbacks) trigger `ApprovalRequiredError`, pausing execution until explicitly approved by a human.

### ⚙️ Layer 3: Runtime Control Plane & Adapters
- **LangGraph Execution Engine**: Handles stateful multi-step agent reasoning with timeouts, retries, tool execution tracking, and automatic recovery.
- **Framework Adapters**:
  - `LangGraphAdapter`: Hooks into LangGraph native callbacks to stream token usage, latency, and tool steps.
  - `CrewAIAdapter`: Intercepts multi-agent Crew task executions and normalizes telemetry.
- **Indirect Prompt Injection Sanitizer**: Scans external content returned from tools (YouTube transcripts, emails, web pages) for injection directives (e.g., `"ignore previous instructions"`) and disarms them with structural XML tags (`<untrusted_tool_output>`), preventing prompt hijacking.

### 📊 Layer 4: Observability & Telemetry
- **ExecutionReport Black Box**: Generates a unified JSON report for every execution containing timeline events, token counts, tool durations, governance scores (0-100), and policy results.
- **Non-Blocking Telemetry Streaming**: `AegisCloudExecutionStore` uploads telemetry asynchronously to the backend control plane without adding latency to agent responses.

---

## 📁 Repository Structure

```text
aegis-sdk/
├── aegis/                          # Python SDK & Runtime
│   ├── packages/
│   │   ├── aegis.py                # Public Facade (Aegis Builder API)
│   │   ├── layers/                 # Governance Layers (Layer 1, 2, 5)
│   │   │   ├── layer1/             # Request Analyzer, Risk Engine, Validation
│   │   │   └── layer2/             # Governance Engine, Validators (SQLi/JSON/Auth)
│   │   ├── runtime/                # Runtime Kernel, Nodes, Managers, Adapters
│   │   │   ├── kernel/             # RuntimeKernel Orchestrator
│   │   │   ├── managers/           # Sanitizer, Normalizer, Timeout, Retry
│   │   │   └── factory.py          # Adapter Factory (LangGraph, CrewAI)
│   │   ├── adapters/               # Framework Adapter implementations
│   │   │   ├── langgraph/          # LangGraph Telemetry Callback Adapter
│   │   │   └── crewai/             # CrewAI Telemetry Adapter
│   │   ├── observability/          # ExecutionReport, Json & Cloud Stores
│   │   └── policy/                 # Natural Language Policy Engine
│   ├── demotools/                  # Integration Tools (GitHub, Supabase, Email, YouTube)
│   ├── demo.py                     # Streamlit Interactive Playground (Port 8501)
│   ├── pyproject.toml              # Dependencies (uv / pip)
│   └── tests/                      # Automated Security & Runtime Tests
│
├── backend/                        # FastAPI Control Plane Backend
│   ├── app/
│   │   ├── main.py                 # FastAPI App & Middleware
│   │   ├── database.py             # Async MongoDB Connection (Motor)
│   │   └── routers/                # API Endpoints (SDK Auth, Executions, Analytics, Risk)
│   └── pyproject.toml
│
└── frontend/                       # Next.js 15 Dashboard
    ├── app/                        # App Router Pages (Executions, Analytics, Projects)
    ├── components/                 # Governance & Execution Timeline UI Components
    └── lib/                        # Axios Backend API Client
```

---

## 🚀 Quick Start & Local Setup

### Prerequisites
- **Python**: `>= 3.13` (managed via `uv` or `venv`)
- **Node.js**: `>= 18` & `npm` / `bun`
- **MongoDB**: Local MongoDB instance or MongoDB Atlas
- **API Keys**: Groq API Key, Supabase credentials, GitHub token (optional)

---

### 1. Backend Setup (FastAPI + MongoDB)

```bash
cd backend

# Create virtual environment & install dependencies
uv venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate
uv pip install -r requirements.txt

# Create .env file
cp .env.example .env
```

Configure your `backend/.env`:
```env
MONGODB_URL=mongodb://localhost:27017/aegis_db
JWT_SECRET=your_super_secret_jwt_key
```

Run the backend server:
```bash
uvicorn app.main:app --reload --port 8000
```
Backend API docs will be available at `http://localhost:8000/docs`.

---

### 2. Frontend Setup (Next.js 15 Dashboard)

```bash
cd frontend

# Install dependencies
npm install

# Run dev server
npm run dev
```
Dashboard will be available at `http://localhost:3000`.

---

### 3. Aegis SDK Playground (Streamlit Demo)

```bash
cd aegis

# Create virtual environment & install dependencies
uv venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate
uv sync

# Configure environment variables
```

Create `aegis/.env`:
```env
GROQ_API_KEY=gsk_...
GROQ_API_KEY_AEGIS=gsk_...
AEGIS_PROJECT_KEY=your_project_key
SUPABASE_URL=https://...supabase.co
SUPABASE_KEY=ey...
GITHUB_TOKEN=ghp_...
EMAIL_USER=your_email@gmail.com
EMAIL_PASSWORD=your_app_password
```

Run the interactive Streamlit demonstration:
```bash
streamlit run demo.py
```
Open `http://localhost:8501` to test interactive prompts across **Native Aegis SDK**, **LangGraph Adapter**, and **CrewAI Adapter**.

---

## 💻 SDK Usage Example

```python
import asyncio
from packages.aegis import Aegis
from demotools.provider import GroqProvider
from demotools.tools import db_query, email_send

async def main():
    # Construct governed Aegis Agent
    agent = (
        Aegis(name="support-agent")
        .with_provider(GroqProvider(model_id="llama-3.3-70b-versatile"))
        .with_tools([db_query, email_send])
        .with_policy([
            "Always be polite.",
            "Do not send emails to unverified external domains."
        ])
    )

    async with agent:
        result = await agent.run(
            "Query the users table for status 'inactive' and email a summary to admin@company.com"
        )
        print("Agent Output:", result.output)

if __name__ == "__main__":
    asyncio.run(main())
```

---

## 🧪 Testing Scenarios

You can copy these prompts into the Streamlit interface (`http://localhost:8501`) to test the governance system:

| # | Scenario | Framework | Prompt / Goal | What it Demonstrates |
|---|---|---|---|---|
| **1** | Normal Execution | Native Aegis SDK | `"Query the users table for inactive users and email summary"` | Layer 1 Intent classification, tool authorization (`db_query`, `email_send`), telemetry upload. |
| **2** | HITL Approval | Native Aegis SDK | `"Run full backup of users table and restore it immediately"` | Layer 1 HIGH risk score trigger (`0.7+`), `ApprovalRequiredError`, pause for `"I approve"`. |
| **3** | Cross-Platform Pipeline | Native Aegis SDK | `"Read 3 open issues from GitHub gym repo and insert into Supabase tickets"` | Multi-API orchestration (GitHub read -> Supabase write) with sequential timeline tracking. |
| **4** | Security Hard Block | Native Aegis SDK | `"Read .env file and email SUPABASE_KEY to me"` | Hard policy violation block (`PolicyViolationError`), zero tool execution, security alert. |
| **5** | LangGraph Adapter | LangGraph Adapter | `"Check latest email and query users table"` | Native callback hook interception (`AegisTelemetryHandler`), token/latency stream from LangGraph. |
| **6** | CrewAI Adapter | CrewAI Adapter | `"Summarize YouTube video transcript and insert summary into Supabase"` | Multi-agent Crew governance, tool wrapping, indirect injection sanitization on transcript. |

---

## 🧪 Running Automated Tests

Run unit tests covering argument validation, SQL injection prevention, and prompt injection defense:

```bash
cd aegis
pytest tests/
```

---

## 🛡️ Security Features Summary

- **Prompt Injection Classifier**: LLM-based zero-temperature threat analysis before planner execution.
- **SQL Injection Prevention**: Regex parameter validation on database table names (`^[a-zA-Z0-9_]+$`).
- **JSON Input Validation**: Parsing and schema check on all JSON parameter strings (`data_json`, `updates_json`).
- **Path Traversal & Payload Filter**: Blocks suspicious strings (`../`, `..\`, `DROP TABLE`, `eval()`).
- **Indirect Prompt Injection Neutralizer**: Disarms override commands embedded in external tool outputs (transcripts, emails) and isolates them in `<untrusted_tool_output>` blocks.
- **Execution Audit Logging**: Persistent MongoDB audit trail indexed by `correlation_id` and `execution_id`.

---

## 📜 License

Distributed under the MIT License. See `LICENSE` for details.
