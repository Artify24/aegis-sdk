"use client";

import { useState } from "react";
import { Navbar } from "@/components/navbar";
import { Footer } from "@/components/footer";
import { motion, AnimatePresence } from "motion/react";
import {
  Shield,
  Search,
  BookOpen,
  Lock,
  Zap,
  AlertTriangle,
  Info,
  CheckCircle2,
  Server,
  KeyRound,
} from "lucide-react";
import { CodeBlock } from "@/components/markdown-renderer";

interface DocSection {
  id: string;
  title: string;
  category: string;
  description: string;
  badge?: string;
  content: React.ReactNode;
}

export default function DocsPage() {
  const [searchQuery, setSearchQuery] = useState("");
  const [activeCategory, setActiveCategory] = useState<string>("all");
  const [activeSection, setActiveSection] = useState<string>("quickstart");

  const categories = [
    { id: "all", label: "All Docs" },
    { id: "getting-started", label: "Getting Started" },
    { id: "governance", label: "HITL & Outcomes" },
    { id: "providers", label: "LLM Providers" },
    { id: "scaling", label: "Scaling & Enterprise" },
  ];

  const sections: DocSection[] = [
    {
      id: "quickstart",
      title: "Start Using Aegis (Zero-Config)",
      category: "getting-started",
      description:
        "Go from project API key to a fully protected, HITL-governed AI agent in under 2 minutes.",
      badge: "Start Here",
      content: (
        <div className="space-y-6">
          <p className="text-slate-300 leading-relaxed">
            You only need <strong>two credentials</strong>: your{" "}
            <code className="text-sky-300">AEGIS_API_KEY</code> from the Aegis Cloud
            dashboard and your external LLM provider key (such as{" "}
            <code className="text-sky-300">OPENAI_API_KEY</code> or{" "}
            <code className="text-sky-300">GROQ_API_KEY</code>). When{" "}
            <code>api_key</code> is provided, Aegis automatically configures Cloud
            telemetry, dashboard HITL approvals, Ed25519 receipt verification keys,
            encrypted parked-execution persistence, and active dashboard policies.
          </p>

          <div className="grid sm:grid-cols-3 gap-4">
            <div className="p-4 rounded-xl border border-slate-800 bg-slate-900/60">
              <p className="text-xs font-mono text-sky-400 mb-1">Step 1</p>
              <h4 className="font-semibold text-white text-sm mb-1">Create a Project</h4>
              <p className="text-xs text-slate-400 leading-relaxed">
                Sign in to Aegis Cloud, create a project, and copy your project API key.
              </p>
            </div>
            <div className="p-4 rounded-xl border border-slate-800 bg-slate-900/60">
              <p className="text-xs font-mono text-sky-400 mb-1">Step 2</p>
              <h4 className="font-semibold text-white text-sm mb-1">Install the SDK</h4>
              <p className="text-xs text-slate-400 leading-relaxed">
                Install <code>aegis-security-sdk</code> with your LLM provider extra.
              </p>
            </div>
            <div className="p-4 rounded-xl border border-slate-800 bg-slate-900/60">
              <p className="text-xs font-mono text-sky-400 mb-1">Step 3</p>
              <h4 className="font-semibold text-white text-sm mb-1">Pass Only Your Key</h4>
              <p className="text-xs text-slate-400 leading-relaxed">
                Aegis bootstraps policies, keys, HITL, and telemetry automatically on startup.
              </p>
            </div>
          </div>

          <h3 className="text-lg font-semibold text-white pt-2">.env Configuration</h3>
          <CodeBlock
            language="env"
            code={`# 1. Your Aegis Cloud Project Key (auto-configures telemetry, HITL, keys & policies)
AEGIS_API_KEY=agk_live_your_project_key

# 2. Your external LLM provider key
OPENAI_API_KEY=sk-proj-...`}
          />

          <h3 className="text-lg font-semibold text-white pt-2">Minimal Production Agent</h3>
          <CodeBlock
            language="python"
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

    protect(agent)  # Validates Aegis instance contract (v2.1+)

    async with agent:
        # Read-only queries run immediately; high-risk refunds park for dashboard approval
        result = await agent.run("Check invoice INV-8841")
        print(result.output)

if __name__ == "__main__":
    asyncio.run(main())`}
          />

          <div className="p-4 rounded-xl bg-sky-500/10 border border-sky-500/20 flex items-start gap-3">
            <Info className="w-5 h-5 text-sky-400 shrink-0 mt-0.5" />
            <p className="text-xs text-slate-300 leading-relaxed">
              <strong>Self-hosted / Custom Backend?</strong> Set{" "}
              <code>AEGIS_BACKEND_URL=https://api.yourdomain.com</code> or pass{" "}
              <code>backend_url=&quot;https://api.yourdomain.com&quot;</code> to{" "}
              <code>Aegis(...)</code>.
            </p>
          </div>
        </div>
      ),
    },
    {
      id: "installation",
      title: "Installation & Model Setup",
      category: "getting-started",
      description:
        "Install aegis-security-sdk (Python 3.10–3.14), provider extras, and pre-warm local MicroBrain weights.",
      badge: "Install",
      content: (
        <div className="space-y-6">
          <p className="text-slate-300 leading-relaxed">
            <code>aegis-security-sdk</code> is a pure-Python package supporting{" "}
            <strong>Python 3.10 through 3.14</strong>. On first{" "}
            <code>initialize()</code>, Aegis automatically downloads and SHA-256 verifies
            its local quantized Qwen 0.5B MicroBrain GGUF model (or you can pre-warm it in
            Docker builds).
          </p>

          <h3 className="text-lg font-semibold text-white pt-2">Install SDK & Extras</h3>
          <CodeBlock
            language="bash"
            code={`# Core SDK
pip install aegis-security-sdk

# With specific LLM providers
pip install "aegis-security-sdk[openai,groq]"
pip install "aegis-security-sdk[anthropic,google,nvidia,huggingface]"

# Multi-node scaling (Redis + Postgres LangGraph checkpointer)
pip install "aegis-security-sdk[distributed]"

# Air-gapped GGUF shard wheel (no HuggingFace download at runtime)
pip install "aegis-security-sdk[shards]"

# Everything
pip install "aegis-security-sdk[all]"`}
          />

          <h3 className="text-lg font-semibold text-white pt-2">
            Pre-Download Models for Containers / CI
          </h3>
          <CodeBlock
            language="bash"
            code={`# Pre-fetch & SHA-256 verify local MicroBrain weights into cache
aegis-download-models

# Optional air-gapped overrides
export AEGIS_MODELS_DIR=/opt/aegis/models
export AEGIS_OFFLINE=true`}
          />
        </div>
      ),
    },
    {
      id: "architecture",
      title: "Defense-in-Depth Architecture",
      category: "getting-started",
      description:
        "How Layer 1, Layer 2, Layer 3/4, and Layer 5 protect prompts, tools, memory, and telemetry.",
      badge: "Architecture",
      content: (
        <div className="space-y-6">
          <p className="text-slate-300 leading-relaxed">
            Aegis treats the LLM planner as untrusted and enforces strict fail-closed
            boundaries before, during, and after every turn.
          </p>

          <div className="grid md:grid-cols-2 gap-4 my-4">
            <div className="p-5 rounded-2xl border border-sky-500/20 bg-sky-950/10">
              <div className="w-10 h-10 rounded-xl bg-sky-500/20 border border-sky-500/30 flex items-center justify-center text-sky-400 mb-3">
                <Shield className="w-5 h-5" />
              </div>
              <h4 className="font-semibold text-white mb-1">
                Layer 1: Local MicroBrain & Memory Guard
              </h4>
              <p className="text-xs text-slate-400 leading-relaxed">
                Validates raw inputs before normalization (blocking NUL/bidi/overflow),
                runs deterministic de-obfuscation + local Qwen 0.5B GGUF classification,
                and scans full persisted LangGraph message history for memory poisoning.
              </p>
            </div>

            <div className="p-5 rounded-2xl border border-indigo-500/20 bg-indigo-950/10">
              <div className="w-10 h-10 rounded-xl bg-indigo-500/20 border border-indigo-500/30 flex items-center justify-center text-indigo-400 mb-3">
                <Lock className="w-5 h-5" />
              </div>
              <h4 className="font-semibold text-white mb-1">
                Layer 2: Execution Governance Gate
              </h4>
              <p className="text-xs text-slate-400 leading-relaxed">
                Enforces caller <code>allowed_tools</code> intersection,{" "}
                <code>ToolSemantics</code> read-vs-write checks, argument validation,
                Information Flow Control (IFC) taint tracking, and cryptographic HITL
                receipt verification.
              </p>
            </div>

            <div className="p-5 rounded-2xl border border-amber-500/20 bg-amber-950/10">
              <div className="w-10 h-10 rounded-xl bg-amber-500/20 border border-amber-500/30 flex items-center justify-center text-amber-400 mb-3">
                <Server className="w-5 h-5" />
              </div>
              <h4 className="font-semibold text-white mb-1">
                Layer 3 & 4: ToolRunner, Budgets & MemoryWriteGate
              </h4>
              <p className="text-xs text-slate-400 leading-relaxed">
                Shared <code>ToolRunner</code> executes approved tools with timeouts,
                retries, and session budgets, while <code>MemoryWriteGate</code> prevents
                poisoned content from entering persistent memory.
              </p>
            </div>

            <div className="p-5 rounded-2xl border border-purple-500/20 bg-purple-950/10">
              <div className="w-10 h-10 rounded-xl bg-purple-500/20 border border-purple-500/30 flex items-center justify-center text-purple-400 mb-3">
                <Zap className="w-5 h-5" />
              </div>
              <h4 className="font-semibold text-white mb-1">
                Layer 5: Scrubbed Cloud Telemetry
              </h4>
              <p className="text-xs text-slate-400 leading-relaxed">
                Secret-scrubbed <code>ExecutionReport</code> payloads stream
                asynchronously to Aegis Cloud with canonical outcomes, token cost
                attribution, and real-time WebSocket updates.
              </p>
            </div>
          </div>
        </div>
      ),
    },
    {
      id: "hitl-parked",
      title: "Non-Blocking HITL & Parked Executions",
      category: "governance",
      description:
        "Park high-risk tool calls or policy overrides without blocking concurrent user chats, then resume with Ed25519 receipts.",
      badge: "HITL v2",
      content: (
        <div className="space-y-6">
          <p className="text-slate-300 leading-relaxed">
            In <code>hitl_mode=&quot;dashboard&quot;</code> (enabled automatically when you
            provide an Aegis API key), gated actions return immediately with{" "}
            <code>status=&quot;PARKED&quot;</code> instead of blocking the session. A
            background <code>ResumeWorker</code> verifies the dashboard&apos;s{" "}
            <strong>Ed25519 action-bound receipt</strong> and executes the exact approved
            tool call once.
          </p>

          <CodeBlock
            language="python"
            code={`res = await agent.run("Refund $2,500 to customer CUST-91")

if res.status == "PARKED":
    print("Parked awaiting human decision:", res.parked_batch_id)
    print("Active parked requests:", agent.parked_requests)
    # The user can immediately continue chatting on the same session!
    chat_res = await agent.run("What is our standard refund SLA?")
    print(chat_res.output)`}
          />

          <div className="space-y-2">
            <h3 className="text-lg font-semibold text-white pt-2">
              Canonical Execution Outcomes
            </h3>
            <div className="grid sm:grid-cols-2 gap-3 text-xs">
              <div className="p-3 rounded-xl border border-red-500/30 bg-red-500/10">
                <strong className="text-red-300 font-mono">SECURITY_BLOCK</strong>
                <p className="text-slate-400 mt-1">
                  Prompt injection, jailbreak, or exfiltration. Admin/owner break-glass
                  override requires explicit acknowledgment + reason.
                </p>
              </div>
              <div className="p-3 rounded-xl border border-amber-500/30 bg-amber-500/10">
                <strong className="text-amber-300 font-mono">POLICY_VIOLATION</strong>
                <p className="text-slate-400 mt-1">
                  Action crossed a configured policy rule. Approvers can click{" "}
                  <em>Allow once &amp; execute</em>.
                </p>
              </div>
              <div className="p-3 rounded-xl border border-sky-500/30 bg-sky-500/10">
                <strong className="text-sky-300 font-mono">APPROVAL_REQUIRED</strong>
                <p className="text-slate-400 mt-1">
                  High-risk legitimate action parked cleanly for{" "}
                  <em>Approve &amp; execute</em>.
                </p>
              </div>
              <div className="p-3 rounded-xl border border-slate-700 bg-slate-900/60">
                <strong className="text-slate-200 font-mono">
                  APPROVAL_DENIED / EXPIRED
                </strong>
                <p className="text-slate-400 mt-1">
                  Terminal state when a human denies the request or its TTL expires.
                </p>
              </div>
            </div>
          </div>

          <div className="p-4 rounded-xl bg-amber-500/10 border border-amber-500/20 flex items-start gap-3">
            <AlertTriangle className="w-5 h-5 text-amber-400 shrink-0 mt-0.5" />
            <p className="text-xs text-slate-300 leading-relaxed">
              <strong>Project Security Override Toggle:</strong> Security overrides are
              enabled by default so workspace admins can unblock false positives. You can
              disable them per project in <strong>Project → Settings</strong>.
            </p>
          </div>
        </div>
      ),
    },
    {
      id: "operating-modes",
      title: "Operating Modes & Policies",
      category: "governance",
      description:
        "Switch between strict blocking ('enforce') and shadow auditing ('monitor'), and combine dashboard + code policies.",
      badge: "Modes",
      content: (
        <div className="space-y-6">
          <p className="text-slate-300 leading-relaxed">
            Aegis supports <code>enforce</code> (strict fail-closed blocking) and{" "}
            <code>monitor</code> (shadow audit — logs violations without blocking).
            Policies created in the Aegis Cloud <strong>Policies</strong> tab are
            synced automatically at startup alongside any policies passed via{" "}
            <code>.with_policy([...])</code>.
          </p>

          <CodeBlock
            language="python"
            code={`from aegis import Aegis

# 1. Strict Blocking Mode (Default)
prod_agent = (
    Aegis("prod-agent", api_key="agk_live_...", mode="enforce")
    .with_policy([
        "Never share internal database credentials.",
        "Require approval for refunds above $500.",
    ])
)

# 2. Shadow Audit Mode
shadow_agent = Aegis("shadow-agent", api_key="agk_live_...", mode="monitor")`}
          />
        </div>
      ),
    },
    {
      id: "llm-providers",
      title: "Multi-LLM Provider Setup",
      category: "providers",
      description:
        "Swap between OpenAI, Groq, Anthropic, Google Gemini, NVIDIA NIM, HuggingFace, and local Ollama without changing policies.",
      badge: "Providers",
      content: (
        <div className="space-y-6">
          <p className="text-slate-300 leading-relaxed">
            Import any provider directly from <code>aegis</code> and pass your external
            provider API key via environment variable or constructor.
          </p>

          <CodeBlock
            language="python"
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

# OpenAI
Aegis("openai-bot", api_key="agk_...").with_provider(OpenAIProvider(model_id="gpt-4o-mini"))

# Groq
Aegis("groq-bot", api_key="agk_...").with_provider(GroqProvider(model_id="llama-3.3-70b-versatile"))

# Anthropic
Aegis("claude-bot", api_key="agk_...").with_provider(AnthropicProvider(model_id="claude-3-5-sonnet-20241022"))

# Google Gemini
Aegis("gemini-bot", api_key="agk_...").with_provider(GeminiProvider(model_id="gemini-2.5-flash"))

# NVIDIA NIM / HuggingFace / Local Ollama
Aegis("nvidia-bot", api_key="agk_...").with_provider(NVIDIAProvider(model_id="meta/llama-3.3-70b-instruct"))
Aegis("hf-bot", api_key="agk_...").with_provider(HuggingFaceProvider(model_id="meta-llama/Llama-3.3-70B-Instruct"))
Aegis("ollama-bot", api_key="agk_...").with_provider(OllamaProvider(model_id="llama3", base_url="http://localhost:11434/v1"))`}
          />
        </div>
      ),
    },
    {
      id: "multi-node-scaling",
      title: "Multi-Node Scaling & Enterprise Auth",
      category: "scaling",
      description:
        "Scale agent pods horizontally with Redis/Postgres state backends, TOTP MFA, and OIDC Enterprise SSO.",
      badge: "Production",
      content: (
        <div className="space-y-6">
          <p className="text-slate-300 leading-relaxed">
            For multi-replica Kubernetes/ECS deployments, switch the SDK from in-memory
            state to a shared <code>redis</code> or <code>postgres</code> backend so
            parked batches, resume leases, conversation transcripts, budgets, LangGraph
            checkpoints, and kill switches are shared across every pod.
          </p>

          <CodeBlock
            language="python"
            code={`import os
from aegis import Aegis, OpenAIProvider

agent = (
    Aegis("prod-cluster-agent", api_key=os.environ["AEGIS_API_KEY"])
    .with_provider(OpenAIProvider(model_id="gpt-4o-mini"))
    .with_budget(max_tool_calls=50, max_executions=20, window_seconds=3600)
    .with_state_backend("redis", url=os.environ["REDIS_URL"])
)`}
          />

          <div className="grid sm:grid-cols-2 gap-4">
            <div className="p-4 rounded-xl border border-slate-800 bg-slate-900/60">
              <div className="flex items-center gap-2 text-emerald-400 font-medium text-sm mb-1">
                <CheckCircle2 className="w-4 h-4" /> Distributed Resume Leases
              </div>
              <p className="text-xs text-slate-400 leading-relaxed">
                <code>RedisParkedLedger</code> uses atomic <code>SET NX EX</code> leases
                so two replicas never double-execute an approved tool, and crashed pods
                recover automatically after lease expiry.
              </p>
            </div>
            <div className="p-4 rounded-xl border border-slate-800 bg-slate-900/60">
              <div className="flex items-center gap-2 text-sky-400 font-medium text-sm mb-1">
                <KeyRound className="w-4 h-4" /> Dashboard Auth, MFA & SSO
              </div>
              <p className="text-xs text-slate-400 leading-relaxed">
                Aegis Cloud uses <code>HttpOnly</code> cookies + CSRF protection, single-use
                WebSocket tickets, email verification &amp; password reset, TOTP MFA
                (Settings), and domain-scoped OIDC PKCE SSO.
              </p>
            </div>
          </div>
        </div>
      ),
    },
  ];

  const filteredSections = sections.filter((sec) => {
    const matchesCategory = activeCategory === "all" || sec.category === activeCategory;
    const matchesQuery =
      searchQuery === "" ||
      sec.title.toLowerCase().includes(searchQuery.toLowerCase()) ||
      sec.description.toLowerCase().includes(searchQuery.toLowerCase());
    return matchesCategory && matchesQuery;
  });

  const selectedSection = sections.find((s) => s.id === activeSection) || sections[0];

  return (
    <div className="min-h-screen flex flex-col bg-slate-950 text-slate-50 relative selection:bg-sky-500/20">
      <div className="absolute inset-0 bg-grid-pattern opacity-20 fixed pointer-events-none" />
      <div className="absolute top-0 right-1/4 w-96 h-96 bg-sky-500/10 rounded-full blur-3xl pointer-events-none" />
      <Navbar />

      <main className="flex-1 pt-28 pb-20 px-4 sm:px-8 max-w-7xl mx-auto w-full relative z-10">
        <div className="mb-10 text-center sm:text-left flex flex-col sm:flex-row sm:items-end justify-between gap-6 border-b border-slate-800/80 pb-8">
          <div>
            <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full border border-sky-500/30 bg-sky-500/10 text-sky-400 text-xs font-semibold uppercase tracking-widest mb-3">
              <BookOpen className="w-3.5 h-3.5" />
              <span>Aegis v2.1 Documentation</span>
            </div>
            <h1 className="text-4xl sm:text-5xl font-display font-bold text-white tracking-tight">
              Aegis <span className="text-sky-400">SDK &amp; Cloud</span> Docs
            </h1>
            <p className="text-slate-400 text-base mt-2 max-w-2xl">
              Zero-config quickstart, non-blocking HITL approvals, local MicroBrain
              protection, and multi-node scaling.
            </p>
          </div>

          <div className="relative w-full sm:w-80">
            <Search className="w-4 h-4 absolute left-3.5 top-1/2 -translate-y-1/2 text-slate-400" />
            <input
              type="text"
              placeholder="Search documentation..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              className="w-full pl-10 pr-4 py-2.5 bg-slate-900/80 border border-slate-800 rounded-xl text-sm text-slate-200 placeholder-slate-500 focus:outline-none focus:border-sky-500/50 focus:ring-1 focus:ring-sky-500/50 transition-all shadow-inner"
            />
          </div>
        </div>

        <div className="flex items-center gap-2 overflow-x-auto pb-4 mb-8 no-scrollbar border-b border-slate-800/50">
          {categories.map((cat) => (
            <button
              key={cat.id}
              onClick={() => setActiveCategory(cat.id)}
              className={`px-4 py-2 rounded-xl text-xs font-medium whitespace-nowrap transition-all ${
                activeCategory === cat.id
                  ? "bg-sky-500 text-white shadow-lg shadow-sky-500/20 font-semibold"
                  : "bg-slate-900/60 text-slate-400 hover:text-slate-200 hover:bg-slate-800/60 border border-slate-800/60"
              }`}
            >
              {cat.label}
            </button>
          ))}
        </div>

        <div className="grid lg:grid-cols-12 gap-8">
          <div className="lg:col-span-4 space-y-2">
            <h3 className="text-xs font-semibold text-slate-400 uppercase tracking-wider px-3 mb-3">
              Documentation Topics ({filteredSections.length})
            </h3>
            <div className="space-y-1.5 max-h-[650px] overflow-y-auto pr-1">
              {filteredSections.map((sec) => {
                const isSelected = selectedSection.id === sec.id;
                return (
                  <button
                    key={sec.id}
                    onClick={() => setActiveSection(sec.id)}
                    className={`w-full text-left p-3.5 rounded-xl transition-all border ${
                      isSelected
                        ? "bg-sky-500/10 border-sky-500/30 text-white shadow-md"
                        : "bg-slate-900/40 border-slate-800/60 text-slate-400 hover:text-slate-200 hover:bg-slate-800/40"
                    }`}
                  >
                    <div className="flex items-center justify-between mb-1">
                      <span className="font-semibold text-sm truncate">{sec.title}</span>
                      {sec.badge && (
                        <span className="px-2 py-0.5 rounded text-[10px] font-mono font-medium bg-slate-800 text-sky-400 border border-slate-700 shrink-0">
                          {sec.badge}
                        </span>
                      )}
                    </div>
                    <p className="text-xs text-slate-500 line-clamp-2 leading-relaxed">
                      {sec.description}
                    </p>
                  </button>
                );
              })}
            </div>
          </div>

          <div className="lg:col-span-8">
            <AnimatePresence mode="wait">
              <motion.div
                key={selectedSection.id}
                initial={{ opacity: 0, y: 10 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -10 }}
                transition={{ duration: 0.2 }}
                className="p-6 sm:p-8 rounded-2xl bg-[#0A0E17]/90 border border-slate-800/80 shadow-2xl backdrop-blur-xl"
              >
                <div className="flex items-center justify-between border-b border-slate-800/80 pb-6 mb-6">
                  <div>
                    {selectedSection.badge && (
                      <span className="px-2.5 py-1 rounded-md text-xs font-mono font-semibold bg-sky-500/10 text-sky-400 border border-sky-500/20 inline-block mb-2">
                        {selectedSection.badge}
                      </span>
                    )}
                    <h2 className="text-2xl sm:text-3xl font-display font-bold text-white">
                      {selectedSection.title}
                    </h2>
                    <p className="text-sm text-slate-400 mt-1">
                      {selectedSection.description}
                    </p>
                  </div>
                </div>

                {selectedSection.content}
              </motion.div>
            </AnimatePresence>
          </div>
        </div>
      </main>

      <Footer />
    </div>
  );
}
