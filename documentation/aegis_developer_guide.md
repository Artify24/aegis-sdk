# 🛡️ Aegis SDK — Complete Developer Guide & Integration Manual

Aegis is an enterprise-grade multi-layer security, governance, and policy engine for AI agents and LLM applications. It provides real-time intent analysis, automated risk scoring, dynamic tool authorization, stateful human-in-the-loop (HITL) approvals, and seamless adapters for popular frameworks like LangGraph and CrewAI.

---

## 📋 Table of Contents
- [1. Installation](#1-installation)
  - [Installing Core SDK](#installing-core-sdk)
  - [Installing Framework & Provider Extras](#installing-framework--provider-extras)
- [2. Environment Configuration](#2-environment-configuration)
- [3. Quickstart (Native Aegis SDK)](#3-quickstart-native-aegis-sdk)
- [4. Choosing & Switching LLM Providers](#4-choosing--switching-llm-providers)
- [5. Framework Integrations](#5-framework-integrations)
  - [LangGraph Integration](#langgraph-integration)
  - [CrewAI Integration](#crewai-integration)
- [6. Security Governance & Policies](#6-security-governance--policies)
  - [Natural Language Policies](#natural-language-policies)
  - [Stateful Human-in-the-Loop (HITL) Approvals](#stateful-human-in-the-loop-hitl-approvals)
- [7. Cloud Telemetry & Observability](#7-cloud-telemetry--observability)
- [8. Full-Stack Local Development](#8-full-stack-local-development)

---

## 1. Installation

Python `>= 3.11` is required.

### Installing Core SDK

From GitHub (Obfuscated / Protected Distribution):
```bash
pip install git+https://github.com/Artify24/core-aegis-sdk.git
```

Or using `uv` (Recommended for high speed):
```bash
uv pip install git+https://github.com/Artify24/core-aegis-sdk.git
```

### Installing Framework & Provider Extras

Aegis allows you to install only the provider dependencies your agent requires:

```bash
# OpenAI Provider
pip install "aegis-security-sdk[openai]"

# Anthropic Claude Provider
pip install "aegis-security-sdk[anthropic]"

# Google Gemini Provider
pip install "aegis-security-sdk[google]"

# Multiple providers at once
pip install "aegis-security-sdk[openai,google,anthropic]"

# CrewAI Framework Adapter
pip install "aegis-security-sdk[crewai]"

# Install all extras
pip install "aegis-security-sdk[all]"
```

---

## 2. Environment Configuration

Create a `.env` file in your project root. You only need to add the key for the LLM provider your agent uses:

```env
# ------------------------------------------------------------------------------
# Your Agent's LLM Provider Key (set whichever you use)
# ------------------------------------------------------------------------------
OPENAI_API_KEY=sk-...           # If using OpenAIProvider
ANTHROPIC_API_KEY=sk-ant-...    # If using AnthropicProvider
GEMINI_API_KEY=AIzaSy...        # If using GeminiProvider
GROQ_API_KEY=gsk_...            # If using GroqProvider

# ------------------------------------------------------------------------------
# Aegis Cloud Dashboard (Optional)
# Stream execution reports, risk scores & governance logs to your dashboard
# ------------------------------------------------------------------------------
AEGIS_PROJECT_KEY=agk_your_project_key_here
```

> **That's it.** Aegis's internal security engine is fully managed for you — no additional setup required. Just install the SDK, set your provider key, and start building.

---


## 3. Quickstart (Native Aegis SDK)

Create a minimal agent in `main.py`:

```python
import asyncio
from langchain_core.tools import tool
from aegis import Aegis

# Define executable tools
@tool
def lookup_customer(customer_id: str) -> str:
    """Look up customer information by ID."""
    return f"Customer {customer_id}: Status Active, Plan Enterprise."

async def main():
    # Initialize Aegis SDK with builder pattern
    agent = (
        Aegis(name="customer-support")
        .with_tools([lookup_customer])
        .with_policy([
            "Never expose API tokens or private database keys.",
            "Be helpful and concise."
        ])
    )

    async with agent:
        result = await agent.run("Can you look up customer CUST-99?")
        print("Agent Result:", result.output)

if __name__ == "__main__":
    asyncio.run(main())
```

---

## 4. Choosing & Switching LLM Providers

Aegis allows you to use different LLM providers for your agent while maintaining consistent security firewall protections:

```python
from aegis import Aegis
from aegis.packages.providers import (
    GroqProvider,
    OpenAIProvider,
    AnthropicProvider,
    GeminiProvider
)

# 1. Groq Agent
agent_groq = Aegis(name="groq-agent").with_provider(
    GroqProvider(model="llama-3.3-70b-versatile")
)

# 2. OpenAI Agent
agent_openai = Aegis(name="openai-agent").with_provider(
    OpenAIProvider(model="gpt-4o")
)

# 3. Anthropic Agent
agent_anthropic = Aegis(name="claude-agent").with_provider(
    AnthropicProvider(model="claude-3-5-sonnet-20241022")
)

# 4. Google Gemini Agent
agent_gemini = Aegis(name="gemini-agent").with_provider(
    GeminiProvider(model="gemini-2.0-flash")
)
```

---

## 5. Framework Integrations

### LangGraph Integration

Wrap an existing **LangGraph** `StateGraph` or ReAct agent with Aegis governance without refactoring business logic:

```python
import asyncio
from aegis import Aegis
from langgraph.prebuilt import create_react_agent
from langchain_groq import ChatGroq
from langchain_core.tools import tool

@tool
def system_reboot(server_id: str) -> str:
    """Reboot a remote server instance."""
    return f"Server {server_id} reboot sequence initiated."

async def main():
    # 1. Standard LangGraph Agent
    llm = ChatGroq(model="llama-3.3-70b-versatile")
    langgraph_agent = create_react_agent(llm, tools=[system_reboot])

    # 2. Govern with Aegis
    governed_agent = (
        Aegis(name="infrastructure-agent")
        .with_tools([system_reboot])
        .with_adapter("langgraph", langgraph_agent)
        .with_policy(["Reboot operations require human authorization."])
    )

    async with governed_agent:
        res = await governed_agent.run("Reboot server srv-prod-01")
        print(res.output)

if __name__ == "__main__":
    asyncio.run(main())
```

---

### CrewAI Integration

Wrap a multi-agent **CrewAI** crew with Aegis security boundaries:

```python
import asyncio
import os
from aegis import Aegis
from crewai import Agent, Task, Crew, Process, LLM

async def main():
    llm = LLM(
        model="openai/llama-3.3-70b-versatile",
        base_url="https://api.groq.com/openai/v1",
        api_key=os.getenv("GROQ_API_KEY_AEGIS") or os.getenv("GROQ_API_KEY")
    )

    researcher = Agent(
        role="Researcher",
        goal="Gather intelligence on target systems",
        backstory="Analytical cybersecurity analyst.",
        llm=llm
    )
    
    task = Task(description="{prompt}", expected_output="A report", agent=researcher)
    crew = Crew(agents=[researcher], tasks=[task], process=Process.sequential)

    # Govern CrewAI with Aegis Security Engine
    governed_crew = (
        Aegis(name="crewai-security")
        .with_adapter("crewai", crew)
        .with_policy(["Block unauthorized penetration testing actions."])
    )

    async with governed_crew:
        res = await governed_crew.run("Analyze safety parameters for production environment")
        print(res.output)

if __name__ == "__main__":
    asyncio.run(main())
```

---

## 6. Security Governance & Policies

### Natural Language Policies

Pass plain English policies directly into `.with_policy()`:

```python
agent = (
    Aegis("financial-bot")
    .with_policy([
        "Strictly block any SQL DROP TABLE, DELETE, or ALTER operations.",
        "Transactions over $10,000 require explicit approval.",
        "Do not disclose employee Social Security Numbers."
    ])
)
```

### Stateful Human-in-the-Loop (HITL) Approvals

When Layer 1 detects a high-risk operation (e.g. database backup or server modification), Aegis triggers an approval barrier:

```python
# First execution turn (High Risk Operation)
res = await agent.run("Delete ticket table backup")
print(res.output)
# Output: "⚠️ Action Requires Approval: High-risk operation that modifies system state. Type 'I approve' to proceed."

# Second execution turn (Passing explicit approval)
approval_res = await agent.run("I approve")
print(approval_res.output)
# Output: "Ticket table backup deleted successfully."
```

> 🛡️ **Security Guarantee:** Aegis uses stateful session tracking (`pending_approval`). An arbitrary `"I approve"` or `"yes"` sent on a non-pending turn will **not** bypass Layer 2 validation.

---

## 7. Cloud Telemetry & Observability

To stream real-time execution reports, risk scores, timeline breakdowns, and token usage to the Aegis Dashboard:

1. Obtain your `AEGIS_PROJECT_KEY` from the Aegis Cloud dashboard (`https://aegis-sdk-six.vercel.app`).
2. Add it to your `.env`:
   ```env
   AEGIS_PROJECT_KEY=agk_your_key_here
   ```

Aegis handles token authentication asynchronously in the background using non-blocking `httpx` transport.

---

## 8. Full-Stack Local Development

If you want to run the full Aegis ecosystem (SDK + FastAPI Control Plane + Next.js Dashboard) locally:

### 1. Run Aegis Backend API
```bash
cd backend
python -m venv .venv
source .venv/bin/activate  # or .venv\Scripts\activate on Windows
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```
Backend API will be running at `http://localhost:8000`.

### 2. Run Aegis Dashboard (Frontend)
```bash
cd frontend
npm install
npm run dev
```
Dashboard will be available at `http://localhost:3000`.

---

## 📞 Support & Community

For bug reports, security disclosures, or feature requests, visit the [Aegis GitHub Repository](https://github.com/Artify24/aegis-sdk).
