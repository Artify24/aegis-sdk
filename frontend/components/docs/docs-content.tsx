"use client"

import { useState } from "react"
import { SearchIcon } from "lucide-react"

import { PageHeader } from "@/components/app/page-header"
import { Segmented } from "@/components/app/segmented"
import { CodePanel } from "@/components/projects/code-panel"
import { StatusChip } from "@/components/status-chip"
import { Input } from "@/components/ui/input"
import { cn } from "@/lib/utils"

interface DocSection {
  id: string
  title: string
  category: "getting-started" | "governance" | "providers" | "scaling"
  description: string
  badge?: string
  content: React.ReactNode
}

const CATEGORIES = [
  { value: "all", label: "All" },
  { value: "getting-started", label: "Getting started" },
  { value: "governance", label: "HITL & outcomes" },
  { value: "providers", label: "Providers" },
  { value: "scaling", label: "Scaling & auth" },
] as const

type Category = (typeof CATEGORIES)[number]["value"]

const SECTIONS: DocSection[] = [
  {
    id: "quickstart",
    title: "Start using Aegis (zero-config)",
    category: "getting-started",
    badge: "Start here",
    description:
      "Go from a project API key to a protected, HITL-governed AI agent in under two minutes.",
    content: (
      <div className="flex flex-col gap-5">
        <p className="type-body text-body">
          You only need two credentials: your <code className="type-mono text-ink">AEGIS_API_KEY</code> from
          the Aegis dashboard and your LLM provider key (such as{" "}
          <code className="type-mono text-ink">OPENAI_API_KEY</code> or{" "}
          <code className="type-mono text-ink">GROQ_API_KEY</code>). When{" "}
          <code className="type-mono text-ink">api_key</code> is provided, Aegis automatically configures
          telemetry, dashboard approvals, Ed25519 receipt verification keys, encrypted parked-run
          persistence, and active workspace rules.
        </p>

        <div className="grid gap-3 sm:grid-cols-3">
          {[
            {
              step: "1",
              title: "Create a project",
              text: "Sign in to Aegis, create a project, and copy its default API key.",
            },
            {
              step: "2",
              title: "Install the SDK",
              text: "Install aegis-security-sdk with your LLM provider extra.",
            },
            {
              step: "3",
              title: "Pass only your key",
              text: "Aegis bootstraps rules, keys, HITL, and telemetry on startup.",
            },
          ].map((item) => (
            <div
              key={item.step}
              className="rounded-[12px] bg-surface-2 p-4 ring-1 ring-hairline"
            >
              <p className="type-small font-medium text-muted-ink">Step {item.step}</p>
              <h4 className="mt-1 type-small font-semibold text-ink">{item.title}</h4>
              <p className="mt-1 type-small text-muted-ink">{item.text}</p>
            </div>
          ))}
        </div>

        <CodePanel
          title=".env"
          copyLabel="Copy env config"
          code={`# 1. Your Aegis Cloud Project Key (auto-configures telemetry, HITL, keys & rules)
AEGIS_API_KEY=agk_live_your_project_key

# 2. Your external LLM provider key
OPENAI_API_KEY=sk-proj-...`}
        />

        <CodePanel
          title="agent.py"
          mono
          copyLabel="Copy agent code"
          code={`import asyncio
import os
from langchain_core.tools import tool
from aegis import Aegis, OpenAIProvider, protect

@tool
def lookup_invoice(invoice_id: str) -> str:
    """Read-only invoice lookup."""
    return f"Invoice {invoice_id}: $240.00 (Paid)"

@tool
def refund_customer(customer_id: str, amount: float) -> str:
    """Issue a financial refund."""
    return f"Refunded \${amount:.2f} to {customer_id}"

async def main():
    agent = (
        Aegis(name="billing-agent", api_key=os.environ["AEGIS_API_KEY"])
        .with_provider(OpenAIProvider(model_id="gpt-4o-mini"))
        .with_tools([lookup_invoice, refund_customer])
        .with_budget(max_tool_calls=20, max_total_tokens=100_000)
    )

    protect(agent)

    async with agent:
        result = await agent.run("Check invoice INV-8841")
        print(result.output)

if __name__ == "__main__":
    asyncio.run(main())`}
        />

        <p className="rounded-[12px] bg-surface-2 px-4 py-3 type-small text-body ring-1 ring-hairline">
          <strong className="font-medium text-ink">Self-hosted backend?</strong> Set{" "}
          <code className="type-mono text-ink">AEGIS_BACKEND_URL=https://api.yourdomain.com</code> or
          pass <code className="type-mono text-ink">backend_url=&quot;...&quot;</code> to{" "}
          <code className="type-mono text-ink">Aegis(...)</code>.
        </p>
      </div>
    ),
  },
  {
    id: "installation",
    title: "Installation & model setup",
    category: "getting-started",
    badge: "Install",
    description:
      "Install aegis-security-sdk (Python 3.10–3.14), provider extras, and pre-warm local MicroBrain weights.",
    content: (
      <div className="flex flex-col gap-5">
        <p className="type-body text-body">
          <code className="type-mono text-ink">aegis-security-sdk</code> supports Python 3.10 through
          3.14. On first <code className="type-mono text-ink">initialize()</code>, Aegis downloads
          and SHA-256 verifies its local quantized Qwen 0.5B MicroBrain GGUF model, or you can
          pre-warm it in container builds.
        </p>

        <CodePanel
          title="Terminal"
          prompt
          copyLabel="Copy install commands"
          code={`# Core SDK
pip install aegis-security-sdk

# With specific LLM providers
pip install "aegis-security-sdk[openai,groq]"
pip install "aegis-security-sdk[anthropic,google,nvidia,huggingface]"

# Multi-node scaling (Redis + Postgres LangGraph checkpointer)
pip install "aegis-security-sdk[distributed]"

# Air-gapped GGUF shard wheel
pip install "aegis-security-sdk[shards]"`}
        />

        <CodePanel
          title="Container / CI pre-download"
          prompt
          copyLabel="Copy model setup"
          code={`aegis-download-models

# Optional air-gapped overrides
export AEGIS_MODELS_DIR=/opt/aegis/models
export AEGIS_OFFLINE=true`}
        />
      </div>
    ),
  },
  {
    id: "architecture",
    title: "Defense-in-depth architecture",
    category: "getting-started",
    badge: "Architecture",
    description:
      "How Layer 1, Layer 2, Layer 3/4, and Layer 5 protect prompts, tools, memory, and telemetry.",
    content: (
      <div className="grid gap-3 sm:grid-cols-2">
        {[
          {
            title: "Layer 1: Local MicroBrain & memory guard",
            body: "Validates raw inputs before normalization, runs deterministic de-obfuscation + local Qwen 0.5B GGUF classification, and scans persisted LangGraph history for memory poisoning.",
          },
          {
            title: "Layer 2: Execution governance gate",
            body: "Enforces caller allowed_tools intersection, ToolSemantics read-vs-write checks, argument validation, IFC taint tracking, and cryptographic HITL receipt verification.",
          },
          {
            title: "Layer 3 & 4: ToolRunner, budgets & MemoryWriteGate",
            body: "ToolRunner executes approved tools with timeouts, retries, and session budgets while MemoryWriteGate prevents poisoned content from entering persistent memory.",
          },
          {
            title: "Layer 5: Scrubbed cloud telemetry",
            body: "Secret-scrubbed ExecutionReport payloads stream asynchronously to Aegis Cloud with canonical outcomes, token cost attribution, and live WebSocket updates.",
          },
        ].map((layer) => (
          <div
            key={layer.title}
            className="rounded-[12px] bg-surface-2 p-4 ring-1 ring-hairline"
          >
            <h4 className="type-small font-semibold text-ink">{layer.title}</h4>
            <p className="mt-1.5 type-small text-muted-ink">{layer.body}</p>
          </div>
        ))}
      </div>
    ),
  },
  {
    id: "hitl-parked",
    title: "Non-blocking HITL & parked executions",
    category: "governance",
    badge: "HITL v2",
    description:
      "Park held tool calls without blocking concurrent user chats, then resume with Ed25519 receipts.",
    content: (
      <div className="flex flex-col gap-5">
        <p className="type-body text-body">
          In <code className="type-mono text-ink">hitl_mode=&quot;dashboard&quot;</code>, gated actions
          return immediately with <code className="type-mono text-ink">status=&quot;PARKED&quot;</code>{" "}
          instead of blocking the session. A background{" "}
          <code className="type-mono text-ink">ResumeWorker</code> verifies the dashboard&apos;s
          Ed25519 action-bound receipt and runs the approved tool call once.
        </p>

        <CodePanel
          title="parked.py"
          mono
          copyLabel="Copy parked example"
          code={`res = await agent.run("Refund $2,500 to customer CUST-91")

if res.status == "PARKED":
    print("Parked awaiting human decision:", res.parked_batch_id)
    print("Active parked requests:", agent.parked_requests)
    # The user can immediately continue chatting on the same session:
    chat_res = await agent.run("What is our standard refund SLA?")
    print(chat_res.output)`}
        />

        <div className="grid gap-3 sm:grid-cols-2">
          <div className="rounded-[12px] bg-surface-2 p-4 ring-1 ring-hairline">
            <StatusChip tone="blocked">SECURITY_BLOCK</StatusChip>
            <p className="mt-2 type-small text-muted-ink">
              Prompt injection, jailbreak, or exfiltration. Admin/owner break-glass override
              requires explicit acknowledgement.
            </p>
          </div>
          <div className="rounded-[12px] bg-surface-2 p-4 ring-1 ring-hairline">
            <StatusChip tone="blocked">POLICY_VIOLATION</StatusChip>
            <p className="mt-2 type-small text-muted-ink">
              Action crossed a configured rule. Approvers can grant a one-time override.
            </p>
          </div>
          <div className="rounded-[12px] bg-surface-2 p-4 ring-1 ring-hairline">
            <StatusChip tone="held">APPROVAL_REQUIRED</StatusChip>
            <p className="mt-2 type-small text-muted-ink">
              High-risk legitimate action parked cleanly for human review in Approvals.
            </p>
          </div>
          <div className="rounded-[12px] bg-surface-2 p-4 ring-1 ring-hairline">
            <StatusChip tone="muted">APPROVAL_DENIED / EXPIRED</StatusChip>
            <p className="mt-2 type-small text-muted-ink">
              Terminal state when a person denies the call or its TTL expires.
            </p>
          </div>
        </div>
      </div>
    ),
  },
  {
    id: "operating-modes",
    title: "Operating modes & policies",
    category: "governance",
    badge: "Modes",
    description:
      "Switch between strict blocking (enforce) and shadow auditing (monitor), and combine dashboard + code rules.",
    content: (
      <div className="flex flex-col gap-5">
        <p className="type-body text-body">
          Aegis supports <code className="type-mono text-ink">enforce</code> (fail-closed blocking)
          and <code className="type-mono text-ink">monitor</code> (shadow audit). Rules created in
          the dashboard <strong>Rules</strong> page sync automatically at startup alongside any
          rules passed via <code className="type-mono text-ink">.with_policy([...])</code>.
        </p>

        <CodePanel
          title="modes.py"
          mono
          copyLabel="Copy modes example"
          code={`from aegis import Aegis

prod_agent = (
    Aegis("prod-agent", api_key="agk_live_...", mode="enforce")
    .with_policy([
        "Never share internal database credentials.",
        "Require approval for refunds above $500.",
    ])
)

shadow_agent = Aegis("shadow-agent", api_key="agk_live_...", mode="monitor")`}
        />
      </div>
    ),
  },
  {
    id: "llm-providers",
    title: "Multi-LLM provider setup",
    category: "providers",
    badge: "Providers",
    description:
      "Swap between OpenAI, Groq, Anthropic, Google Gemini, NVIDIA NIM, HuggingFace, and local Ollama.",
    content: (
      <CodePanel
        title="providers.py"
        mono
        copyLabel="Copy provider examples"
        code={`from aegis import (
    Aegis,
    OpenAIProvider,
    GroqProvider,
    AnthropicProvider,
    GeminiProvider,
    NVIDIAProvider,
    HuggingFaceProvider,
    OllamaProvider,
)

Aegis("openai-bot", api_key="agk_...").with_provider(OpenAIProvider(model_id="gpt-4o-mini"))
Aegis("groq-bot", api_key="agk_...").with_provider(GroqProvider(model_id="llama-3.3-70b-versatile"))
Aegis("claude-bot", api_key="agk_...").with_provider(AnthropicProvider(model_id="claude-3-5-sonnet-20241022"))
Aegis("gemini-bot", api_key="agk_...").with_provider(GeminiProvider(model_id="gemini-2.5-flash"))
Aegis("nvidia-bot", api_key="agk_...").with_provider(NVIDIAProvider(model_id="meta/llama-3.3-70b-instruct"))
Aegis("hf-bot", api_key="agk_...").with_provider(HuggingFaceProvider(model_id="meta-llama/Llama-3.3-70B-Instruct"))
Aegis("ollama-bot", api_key="agk_...").with_provider(OllamaProvider(model_id="llama3", base_url="http://localhost:11434/v1"))`}
      />
    ),
  },
  {
    id: "multi-node-scaling",
    title: "Multi-node scaling & enterprise auth",
    category: "scaling",
    badge: "Production",
    description:
      "Scale agent pods horizontally with Redis/Postgres state backends, TOTP MFA, and OIDC Enterprise SSO.",
    content: (
      <div className="flex flex-col gap-5">
        <p className="type-body text-body">
          For multi-replica deployments, switch from in-memory state to{" "}
          <code className="type-mono text-ink">redis</code> or{" "}
          <code className="type-mono text-ink">postgres</code> so parked batches, resume leases,
          transcripts, budgets, and kill switches are shared across every pod.
        </p>

        <CodePanel
          title="distributed.py"
          mono
          copyLabel="Copy distributed setup"
          code={`import os
from aegis import Aegis, OpenAIProvider

agent = (
    Aegis("prod-cluster-agent", api_key=os.environ["AEGIS_API_KEY"])
    .with_provider(OpenAIProvider(model_id="gpt-4o-mini"))
    .with_budget(max_tool_calls=50, max_executions=20, window_seconds=3600)
    .with_state_backend("redis", url=os.environ["REDIS_URL"])
)`}
        />

        <div className="grid gap-3 sm:grid-cols-2">
          <div className="rounded-[12px] bg-surface-2 p-4 ring-1 ring-hairline">
            <h4 className="type-small font-semibold text-ink">Distributed resume leases</h4>
            <p className="mt-1 type-small text-muted-ink">
              RedisParkedLedger uses atomic SET NX EX leases so two replicas never double-execute
              an approved tool.
            </p>
          </div>
          <div className="rounded-[12px] bg-surface-2 p-4 ring-1 ring-hairline">
            <h4 className="type-small font-semibold text-ink">Dashboard auth, MFA &amp; SSO</h4>
            <p className="mt-1 type-small text-muted-ink">
              HttpOnly cookies + CSRF protection, single-use WebSocket tickets, TOTP MFA, and
              domain-scoped OIDC PKCE SSO.
            </p>
          </div>
        </div>
      </div>
    ),
  },
]

export function DocsContent({ embedded = false }: { embedded?: boolean }) {
  const [searchQuery, setSearchQuery] = useState("")
  const [category, setCategory] = useState<Category>("all")
  const [activeId, setActiveId] = useState<string>("quickstart")

  const filtered = SECTIONS.filter((s) => {
    const matchCat = category === "all" || s.category === category
    const q = searchQuery.trim().toLowerCase()
    const matchQ =
      !q ||
      s.title.toLowerCase().includes(q) ||
      s.description.toLowerCase().includes(q)
    return matchCat && matchQ
  })

  const selected =
    filtered.find((s) => s.id === activeId) ?? filtered[0] ?? SECTIONS[0]

  return (
    <div className={cn(!embedded && "shell pt-28 pb-20")}>
      <PageHeader
        title="SDK & Cloud documentation"
        description="Zero-config quickstart, non-blocking HITL approvals, local MicroBrain protection, and multi-node scaling."
      />

      <div className="mb-6 flex flex-wrap items-center gap-3">
        <Segmented
          label="Documentation category"
          size="md"
          value={category}
          onValueChange={(v) => setCategory(v)}
          options={[...CATEGORIES]}
        />
        <div className="relative w-full sm:ml-auto sm:w-72">
          <SearchIcon
            aria-hidden="true"
            className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-ink"
          />
          <Input
            type="search"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Search documentation"
            aria-label="Search documentation"
            className="border-hairline-strong bg-surface pl-9 dark:bg-surface"
          />
        </div>
      </div>

      <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-12">
        <nav
          aria-label="Documentation topics"
          className="flex flex-col gap-1 rounded-[16px] bg-surface p-2 ring-1 ring-hairline lg:col-span-4"
        >
          {filtered.length === 0 ? (
            <p className="px-3 py-4 type-small text-muted-ink">
              No topics match &ldquo;{searchQuery}&rdquo;.
            </p>
          ) : (
            filtered.map((sec) => {
              const active = selected.id === sec.id
              return (
                <button
                  key={sec.id}
                  type="button"
                  onClick={() => setActiveId(sec.id)}
                  className={cn(
                    "flex flex-col gap-1 rounded-[10px] px-3 py-2.5 text-left transition-colors",
                    active ? "bg-wash text-ink" : "text-body hover:bg-surface-2 hover:text-ink"
                  )}
                >
                  <span className="flex items-center justify-between gap-2">
                    <span className="type-small font-medium">{sec.title}</span>
                    {sec.badge ? (
                      <span className="shrink-0 rounded-full bg-surface-2 px-2 py-0.5 type-small text-muted-ink ring-1 ring-hairline">
                        {sec.badge}
                      </span>
                    ) : null}
                  </span>
                  <span className="line-clamp-2 type-small text-muted-ink">
                    {sec.description}
                  </span>
                </button>
              )
            })
          )}
        </nav>

        <article className="flex min-w-0 flex-col gap-5 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-7 lg:col-span-8">
          <header className="flex flex-col gap-1.5 border-b border-hairline pb-4">
            {selected.badge ? (
              <span className="w-fit rounded-full bg-surface-2 px-2.5 py-0.5 type-small text-muted-ink ring-1 ring-hairline">
                {selected.badge}
              </span>
            ) : null}
            <h2 className="type-title text-ink">{selected.title}</h2>
            <p className="type-small text-muted-ink">{selected.description}</p>
          </header>
          {selected.content}
        </article>
      </div>
    </div>
  )
}
