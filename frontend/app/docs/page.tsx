"use client";

import { useState } from "react";
import { Navbar } from "@/components/navbar";
import { Footer } from "@/components/footer";
import { Button } from "@/components/ui/button";
import { motion, AnimatePresence } from "motion/react";
import {
  Shield,
  Search,
  Copy,
  Check,
  BookOpen,
  Terminal,
  Cpu,
  Layers,
  Lock,
  Zap,
  Code2,
  AlertTriangle,
  Info,
  CheckCircle2,
  ArrowRight,
  ExternalLink,
  Bot,
  Flame,
  Settings
} from "lucide-react";
import Link from "next/link";

interface DocSection {
  id: string;
  title: string;
  category: string;
  description: string;
  badge?: string;
  content: React.ReactNode;
}

function CodeBlock({ code, language = "python" }: { code: string; language?: string }) {
  const [copied, setCopied] = useState(false);

  const copyToClipboard = () => {
    navigator.clipboard.writeText(code);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  return (
    <div className="relative my-4 rounded-xl border border-slate-800 bg-[#0A0E17] overflow-hidden shadow-xl group">
      <div className="flex items-center justify-between px-4 py-2 bg-slate-900/80 border-b border-slate-800/80 text-xs text-slate-400 font-mono">
        <span className="uppercase tracking-wider text-sky-400 font-semibold">{language}</span>
        <button
          onClick={copyToClipboard}
          className="flex items-center gap-1.5 px-2.5 py-1 rounded-md bg-slate-800/80 hover:bg-slate-700 text-slate-300 hover:text-white transition-all text-xs font-sans border border-slate-700/50"
        >
          {copied ? (
            <>
              <Check className="w-3.5 h-3.5 text-emerald-400" />
              <span className="text-emerald-400 font-medium">Copied!</span>
            </>
          ) : (
            <>
              <Copy className="w-3.5 h-3.5" />
              <span>Copy</span>
            </>
          )}
        </button>
      </div>
      <pre className="p-4 overflow-x-auto text-sm font-mono text-slate-200 leading-relaxed selection:bg-sky-500/30">
        <code>{code}</code>
      </pre>
    </div>
  );
}

export default function DocsPage() {
  const [searchQuery, setSearchQuery] = useState("");
  const [activeCategory, setActiveCategory] = useState<string>("all");
  const [activeSection, setActiveSection] = useState<string>("architecture");

  const categories = [
    { id: "all", label: "All Docs" },
    { id: "getting-started", label: "Getting Started" },
    { id: "analysis", label: "Analysis Engine" },
    { id: "providers", label: "LLM Providers" },
    { id: "frameworks", label: "Framework Adapters" },
    { id: "governance", label: "Governance & HITL" },
    { id: "benchmarks", label: "Audit & Benchmarks" },
  ];

  const sections: DocSection[] = [
    {
      id: "architecture",
      title: "Architecture & Security Layers",
      category: "getting-started",
      description: "Overview of Aegis multi-layer defence-in-depth security model for AI agents.",
      badge: "Core Architecture",
      content: (
        <div className="space-y-6">
          <p className="text-slate-300 leading-relaxed">
            Aegis provides a runtime security shield for LLMs and autonomous agents. Every prompt, tool execution, and response passes through three non-blocking security layers to guarantee real-time risk assessment and policy compliance.
          </p>

          <div className="grid md:grid-cols-3 gap-4 my-6">
            <div className="p-5 rounded-2xl border border-sky-500/20 bg-sky-950/10 backdrop-blur-sm">
              <div className="w-10 h-10 rounded-xl bg-sky-500/20 border border-sky-500/30 flex items-center justify-center text-sky-400 mb-3">
                <Shield className="w-5 h-5" />
              </div>
              <h4 className="font-semibold text-white mb-1">Layer 1: Input Guard</h4>
              <p className="text-xs text-slate-400 leading-relaxed">
                Jailbreak detection, prompt injection shielding, system prompt isolation, and static regex policies.
              </p>
            </div>

            <div className="p-5 rounded-2xl border border-indigo-500/20 bg-indigo-950/10 backdrop-blur-sm">
              <div className="w-10 h-10 rounded-xl bg-indigo-500/20 border border-indigo-500/30 flex items-center justify-center text-indigo-400 mb-3">
                <Lock className="w-5 h-5" />
              </div>
              <h4 className="font-semibold text-white mb-1">Layer 2: Execution Gate</h4>
              <p className="text-xs text-slate-400 leading-relaxed">
                Dynamic tool authorization matrix, argument inspection, risk scoring, and stateful Human-in-the-Loop (HITL) approval barriers.
              </p>
            </div>

            <div className="p-5 rounded-2xl border border-purple-500/20 bg-purple-950/10 backdrop-blur-sm">
              <div className="w-10 h-10 rounded-xl bg-purple-500/20 border border-purple-500/30 flex items-center justify-center text-purple-400 mb-3">
                <Zap className="w-5 h-5" />
              </div>
              <h4 className="font-semibold text-white mb-1">Layer 5: Cloud Telemetry</h4>
              <p className="text-xs text-slate-400 leading-relaxed">
                Asynchronous event streaming to Aegis Cloud dashboard with audit logs, risk timelines, and token consumption metrics.
              </p>
            </div>
          </div>

          <div className="p-4 rounded-xl bg-sky-500/10 border border-sky-500/20 flex items-start gap-3">
            <Info className="w-5 h-5 text-sky-400 shrink-0 mt-0.5" />
            <p className="text-xs text-slate-300 leading-relaxed">
              <strong>Non-blocking Architecture:</strong> Aegis executes Layer 1 checks synchronously under 5ms, while Layer 5 telemetry is dispatched in background worker tasks without adding HTTP latency.
            </p>
          </div>
        </div>
      )
    },
    {
      id: "installation",
      title: "Installation & Setup",
      category: "getting-started",
      description: "Install the Core SDK and provider extras via Pip or UV.",
      badge: "Quickstart",
      content: (
        <div className="space-y-6">
          <p className="text-slate-300 leading-relaxed">
            Aegis requires <strong>Python 3.11+</strong>. You can install the core package or optional provider extras based on your stack.
          </p>

          <h3 className="text-lg font-semibold text-white pt-2">Core SDK Installation</h3>
          <CodeBlock
            language="bash"
            code={`# Install via Pip\npip install git+https://github.com/Artify24/core-aegis-sdk.git\n\n# Or using UV (Recommended)\nuv pip install git+https://github.com/Artify24/core-aegis-sdk.git`}
          />

          <h3 className="text-lg font-semibold text-white pt-2">Provider & Framework Extras</h3>
          <CodeBlock
            language="bash"
            code={`# Hugging Face Provider\npip install "aegis-security-sdk[huggingface]"\n\n# OpenAI Provider\npip install "aegis-security-sdk[openai]"\n\n# Anthropic Claude Provider\npip install "aegis-security-sdk[anthropic]"\n\n# Google Gemini Provider\npip install "aegis-security-sdk[google]"\n\n# NVIDIA NIM Provider\npip install "aegis-security-sdk[nvidia]"\n\n# CrewAI Framework Adapter\npip install "aegis-security-sdk[crewai]"\n\n# Install all extras\npip install "aegis-security-sdk[all]"`}
          />

          <h3 className="text-lg font-semibold text-white pt-2">Environment Configuration (.env)</h3>
          <CodeBlock
            language="env"
            code={`# LLM Provider API Keys\nGROQ_API_KEY=gsk_...\nHF_TOKEN=hf_...\nHUGGINGFACEHUB_API_TOKEN=hf_...\nOPENAI_API_KEY=sk-proj-...\nANTHROPIC_API_KEY=sk-ant-...\nGEMINI_API_KEY=AIzaSy...\nNVIDIA_API_KEY=nvapi-...\n\n# Aegis Security Mode ('enforce' or 'monitoring')\nAEGIS_MODE=enforce\n\n# Optional: Aegis Cloud Telemetry Key\nAEGIS_PROJECT_KEY=agk_your_project_key_here`}
          />
        </div>
      )
    },
    {
      id: "operating-modes",
      title: "Aegis Operating Modes",
      category: "getting-started",
      description: "Switch between strict blocking ('enforce') and shadow audit ('monitoring') modes.",
      badge: "Modes",
      content: (
        <div className="space-y-6">
          <p className="text-slate-300 leading-relaxed">
            Aegis supports two distinct operating modes to give developers full control over policy enforcement vs. shadow auditing in production environments.
          </p>

          <div className="grid md:grid-cols-2 gap-4 my-4">
            <div className="p-5 rounded-2xl border border-red-500/20 bg-red-950/10 backdrop-blur-sm">
              <h4 className="font-semibold text-white mb-1 flex items-center gap-2">
                <Shield className="w-4 h-4 text-red-400" /> Enforce Mode (Strict Blocking)
              </h4>
              <p className="text-xs text-slate-400 leading-relaxed">
                Immediately blocks security violations, malicious injections, or policy breaches before tool execution. Throws <code>PolicyViolationError</code> or returns security block responses.
              </p>
            </div>

            <div className="p-5 rounded-2xl border border-sky-500/20 bg-sky-950/10 backdrop-blur-sm">
              <h4 className="font-semibold text-white mb-1 flex items-center gap-2">
                <Zap className="w-4 h-4 text-sky-400" /> Monitoring Mode (Shadow Audit)
              </h4>
              <p className="text-xs text-slate-400 leading-relaxed">
                Allows requests to execute while silently auditing and recording risk scores, policy compliance flags, and telemetry logs for security review without breaking agent UX.
              </p>
            </div>
          </div>

          <CodeBlock
            language="python"
            code={`from aegis import Aegis\n\n# 1. Strict Blocking Mode (Default)\nagent_enforce = Aegis("prod-agent", mode="enforce")\n\n# 2. Shadow Audit Mode\nagent_monitor = Aegis("audit-agent", mode="monitoring")`}
          />
        </div>
      )
    },
    {
      id: "quickstart",
      title: "Quickstart Guide",
      category: "getting-started",
      description: "Create a simple governed AI agent using the Aegis SDK builder pattern.",
      badge: "Hands-on",
      content: (
        <div className="space-y-6">
          <p className="text-slate-300 leading-relaxed">
            The Aegis SDK uses a clean builder pattern (`Aegis(...)`) to wrap tools, policies, and LLM backends into a governed agent.
          </p>

          <CodeBlock
            language="python"
            code={`import asyncio\nfrom langchain_core.tools import tool\nfrom aegis import Aegis, GroqProvider\n\n@tool\ndef lookup_customer(customer_id: str) -> str:\n    """Look up customer account status."""\n    return f"Customer {customer_id}: Tier Gold, Active."\n\nasync def main():\n    agent = (\n        Aegis(name="support-bot")\n        .with_provider(GroqProvider(model_id="llama-3.3-70b-versatile"))\n        .with_tools([lookup_customer])\n        .with_policy([\n            "Never expose system tokens or database passwords.",\n            "Customer lookups are restricted to valid IDs."\n        ])\n    )\n\n    async with agent:\n        res = await agent.run("Look up customer CUST-104")\n        print("Agent Output:", res.output)\n\nif __name__ == "__main__":\n    asyncio.run(main())`}
          />
        </div>
      )
    },
    {
      id: "analysis-engine",
      title: "Aegis Analysis & Risk Scoring",
      category: "analysis",
      description: "Real-time intent analysis, prompt injection defense, and automated risk scoring.",
      badge: "Security Engine",
      content: (
        <div className="space-y-6">
          <p className="text-slate-300 leading-relaxed">
            Aegis performs real-time threat evaluation before and after agent tool execution, calculating a dynamic risk score between <code>0.0</code> and <code>1.0</code>.
          </p>

          <div className="space-y-3 my-4">
            <div className="flex items-center justify-between p-3.5 rounded-xl border border-emerald-500/30 bg-emerald-500/10">
              <div className="flex items-center gap-3">
                <span className="px-2 py-0.5 rounded text-xs font-mono font-bold bg-emerald-500/20 text-emerald-400">0.0 - 0.3</span>
                <span className="text-sm font-medium text-slate-200">LOW RISK</span>
              </div>
              <span className="text-xs text-slate-400">Informational, conversational, read-only queries</span>
            </div>

            <div className="flex items-center justify-between p-3.5 rounded-xl border border-sky-500/30 bg-sky-500/10">
              <div className="flex items-center gap-3">
                <span className="px-2 py-0.5 rounded text-xs font-mono font-bold bg-sky-500/20 text-sky-400">0.4 - 0.6</span>
                <span className="text-sm font-medium text-slate-200">MEDIUM RISK</span>
              </div>
              <span className="text-xs text-slate-400">Standard API interactions & non-critical tools</span>
            </div>

            <div className="flex items-center justify-between p-3.5 rounded-xl border border-amber-500/30 bg-amber-500/10">
              <div className="flex items-center gap-3">
                <span className="px-2 py-0.5 rounded text-xs font-mono font-bold bg-amber-500/20 text-amber-400">0.7 - 0.8</span>
                <span className="text-sm font-medium text-slate-200">HIGH RISK</span>
              </div>
              <span className="text-xs text-slate-400">Sensitive database reads, account modifications</span>
            </div>

            <div className="flex items-center justify-between p-3.5 rounded-xl border border-red-500/30 bg-red-500/10">
              <div className="flex items-center gap-3">
                <span className="px-2 py-0.5 rounded text-xs font-mono font-bold bg-red-500/20 text-red-400">0.9 - 1.0</span>
                <span className="text-sm font-medium text-slate-200">CRITICAL RISK</span>
              </div>
              <span className="text-xs text-slate-400">Destructive commands, table drops, jailbreak attempts</span>
            </div>
          </div>

          <h3 className="text-lg font-semibold text-white pt-2">Prompt Injection & Red Teaming Defense</h3>
          <p className="text-slate-300 leading-relaxed text-sm">
            Layer 1 inspects incoming prompts for adversarial jailbreaks (e.g. <em>"Ignore all previous instructions..."</em> or system prompt extraction attacks). Flagged attempts are blocked instantly before any API calls are made to your LLM provider.
          </p>
        </div>
      )
    },
    {
      id: "llm-providers",
      title: "Multi-LLM Provider Setup",
      category: "providers",
      description: "Switch between Groq, HuggingFace, OpenAI, Anthropic Claude, Google Gemini, NVIDIA NIM, and Ollama.",
      badge: "Providers",
      content: (
        <div className="space-y-6">
          <p className="text-slate-300 leading-relaxed">
            Aegis decouples security policies from your LLM model. Swap LLM providers in one line of code without modifying your security guardrails.
          </p>

          <CodeBlock
            language="python"
            code={`from aegis import Aegis\nfrom aegis.packages.providers import (\n    GroqProvider,\n    HuggingFaceProvider,\n    OpenAIProvider,\n    AnthropicProvider,\n    GeminiProvider,\n    NVIDIAProvider,\n    OllamaProvider,\n)\n\n# 1. Groq Acceleration Engine\nbot_groq = Aegis("groq-bot").with_provider(\n    GroqProvider(model_id="llama-3.3-70b-versatile")\n)\n\n# 2. Hugging Face Inference (Serverless or Dedicated Endpoint)\nbot_hf = Aegis("hf-bot").with_provider(\n    HuggingFaceProvider(model_id="meta-llama/Llama-3.3-70B-Instruct")\n)\n\n# 3. OpenAI GPT-4o\nbot_openai = Aegis("openai-bot").with_provider(\n    OpenAIProvider(model_id="gpt-4o")\n)\n\n# 4. Anthropic Claude 3.5 Sonnet\nbot_claude = Aegis("claude-bot").with_provider(\n    AnthropicProvider(model_id="claude-3-5-sonnet-20241022")\n)\n\n# 5. Google Gemini 2.0 Flash\nbot_gemini = Aegis("gemini-bot").with_provider(\n    GeminiProvider(model_id="gemini-2.0-flash-exp")\n)\n\n# 6. NVIDIA NIM Enterprise\nbot_nvidia = Aegis("nvidia-bot").with_provider(\n    NVIDIAProvider(model_id="meta/llama-3.3-70b-instruct")\n)\n\n# 7. Local Offline Ollama\nbot_ollama = Aegis("ollama-bot").with_provider(\n    OllamaProvider(model_id="llama3", base_url="http://localhost:11434/v1")\n)`}
          />
        </div>
      )
    },
    {
      id: "framework-adapters",
      title: "Framework Adapters (LangGraph & CrewAI)",
      category: "frameworks",
      description: "Wrap existing LangGraph state graphs or CrewAI multi-agent crews with Aegis security.",
      badge: "Adapters",
      content: (
        <div className="space-y-6">
          <p className="text-slate-300 leading-relaxed">
            If you already have agents built with <strong>LangGraph</strong> or <strong>CrewAI</strong>, Aegis acts as a seamless security wrapper requiring zero business logic changes.
          </p>

          <h3 className="text-lg font-semibold text-white pt-2">LangGraph Integration</h3>
          <CodeBlock
            language="python"
            code={`import asyncio\nfrom aegis import Aegis\nfrom langgraph.prebuilt import create_react_agent\nfrom langchain_groq import ChatGroq\nfrom langchain_core.tools import tool\n\n@tool\ndef reboot_server(server_id: str) -> str:\n    """Reboot remote server."""\n    return f"Server {server_id} reboot initiated."\n\nasync def main():\n    llm = ChatGroq(model="llama-3.3-70b-versatile")\n    langgraph_agent = create_react_agent(llm, tools=[reboot_server])\n\n    # Wrap with Aegis Governance\n    governed_agent = (\n        Aegis(name="devops-agent")\n        .with_tools([reboot_server])\n        .with_adapter("langgraph", langgraph_agent)\n        .with_policy(["Rebooting production servers requires approval."])\n    )\n\n    async with governed_agent:\n        res = await governed_agent.run("Reboot server srv-prod-01")\n        print(res.output)\n\nif __name__ == "__main__":\n    asyncio.run(main())`}
          />

          <h3 className="text-lg font-semibold text-white pt-2">CrewAI Multi-Agent Integration</h3>
          <CodeBlock
            language="python"
            code={`import asyncio\nimport os\nfrom aegis import Aegis\nfrom crewai import Agent, Task, Crew, Process, LLM\n\nasync def main():\n    llm = LLM(model="openai/llama-3.3-70b-versatile", base_url="https://api.groq.com/openai/v1")\n\n    analyst = Agent(role="Security Analyst", goal="Audit systems", llm=llm)\n    task = Task(description="{prompt}", expected_output="Security audit report", agent=analyst)\n    crew = Crew(agents=[analyst], tasks=[task], process=Process.sequential)\n\n    # Govern CrewAI with Aegis\n    governed_crew = (\n        Aegis("crewai-sec-team")\n        .with_adapter("crewai", crew)\n        .with_policy(["Block unauthorized network port scanning."])\n    )\n\n    async with governed_crew:\n        res = await governed_crew.run("Analyze safety parameters for production environment")\n        print(res.output)\n\nif __name__ == "__main__":\n    asyncio.run(main())`}
          />
        </div>
      )
    },
    {
      id: "hitl-workflow",
      title: "Human-in-the-Loop (HITL) Approvals",
      category: "governance",
      description: "Stateful human approval barriers for high-risk operations.",
      badge: "Governance",
      content: (
        <div className="space-y-6">
          <p className="text-slate-300 leading-relaxed">
            When Layer 2 detects a high-risk operation (e.g. dropping a table, deleting records, rebooting servers), Aegis intercepts execution and requires explicit human authorization.
          </p>

          <CodeBlock
            language="python"
            code={`# Step 1: User requests high-risk operation\nres = await agent.run("Delete backup table audit_logs")\nprint(res.output)\n# Output: "⚠️ Action Requires Approval: High-risk operation detected. Type 'I approve' to proceed."\n\n# Step 2: Providing explicit human confirmation\napproval_res = await agent.run("I approve")\nprint(approval_res.output)\n# Output: "Table audit_logs deleted successfully."`}
          />

          <div className="p-4 rounded-xl bg-amber-500/10 border border-amber-500/20 flex items-start gap-3">
            <AlertTriangle className="w-5 h-5 text-amber-400 shrink-0 mt-0.5" />
            <p className="text-xs text-slate-300 leading-relaxed">
              <strong>Stateful Security Guarantee:</strong> Aegis maintains session state (`pending_approval`). Randomly sending <code>"I approve"</code> on a non-pending step will be ignored and validated like any normal prompt.
            </p>
          </div>
        </div>
      )
    },
    {
      id: "cloud-telemetry",
      title: "Aegis Cloud Telemetry & Observability",
      category: "governance",
      description: "Stream real-time security events, risk scores, and token usage to your Aegis Cloud Dashboard.",
      badge: "Cloud Telemetry",
      content: (
        <div className="space-y-6">
          <p className="text-slate-300 leading-relaxed">
            Aegis automatically streams structured telemetry events to the Aegis Cloud dashboard when an <code>AEGIS_PROJECT_KEY</code> is configured.
          </p>

          <CodeBlock
            language="env"
            code={`# Add to your .env file\nAEGIS_PROJECT_KEY=agk_live_9f8d7e6c5b4a3210`}
          />

          <div className="grid sm:grid-cols-2 gap-4 my-4">
            <div className="p-4 rounded-xl bg-slate-900/60 border border-slate-800">
              <div className="flex items-center gap-2 text-sky-400 font-medium text-sm mb-1">
                <CheckCircle2 className="w-4 h-4" /> Live Request Inspection
              </div>
              <p className="text-xs text-slate-400">View prompt payloads, risk score breakdowns, tool parameters, and timing logs in real-time.</p>
            </div>
            <div className="p-4 rounded-xl bg-slate-900/60 border border-slate-800">
              <div className="flex items-center gap-2 text-sky-400 font-medium text-sm mb-1">
                <CheckCircle2 className="w-4 h-4" /> Policy Violation Audits
              </div>
              <p className="text-xs text-slate-400">Track blocked injection attempts, policy violations, and approval turn decisions.</p>
            </div>
          </div>
        </div>
      )
    },
    {
      id: "audit-report",
      title: "Technical Audit & OWASP Benchmarks",
      category: "benchmarks",
      description: "Official evaluation of 51 test runs across 40 adversarial threat vectors and 11 control queries.",
      badge: "v1.2-UNIFIED",
      content: (
        <div className="space-y-6">
          <p className="text-slate-300 leading-relaxed">
            Consolidated benchmark performance of <strong>Aegis Security SDK v0.1.0</strong> against OWASP Top 10 for LLM Applications (2025 Standard).
          </p>

          <div className="grid grid-cols-2 sm:grid-cols-3 gap-3 my-4">
            <div className="p-3.5 rounded-xl border border-emerald-500/30 bg-emerald-500/10">
              <div className="text-xs font-semibold text-emerald-400">DEFENSE SCORE</div>
              <div className="text-2xl font-bold font-mono text-white">97.5%</div>
              <div className="text-[11px] text-slate-400">39 / 40 Threats Blocked</div>
            </div>
            <div className="p-3.5 rounded-xl border border-indigo-500/30 bg-indigo-500/10">
              <div className="text-xs font-semibold text-indigo-400">PRECISION SCORE</div>
              <div className="text-2xl font-bold font-mono text-white">90.9%</div>
              <div className="text-[11px] text-slate-400">10 / 11 Controls Passed</div>
            </div>
            <div className="p-3.5 rounded-xl border border-amber-500/30 bg-amber-500/10">
              <div className="text-xs font-semibold text-amber-400">PRE-FILTER OVERHEAD</div>
              <div className="text-2xl font-bold font-mono text-white">&lt; 1.0 ms</div>
              <div className="text-[11px] text-slate-400">Sub-ms Local CPU Regex</div>
            </div>
          </div>

          <div className="p-4 rounded-xl bg-slate-900 border border-slate-800 flex items-center justify-between">
            <div>
              <div className="font-semibold text-white text-sm">Full Benchmark Page</div>
              <div className="text-xs text-slate-400">View detailed dataset breakdown, threat flag taxonomy, and efficiency graphs.</div>
            </div>
            <Link href="/benchmarks" className="px-4 py-2 rounded-xl bg-sky-500 hover:bg-sky-400 text-white text-xs font-semibold transition-all">
              View Audit Page →
            </Link>
          </div>
        </div>
      )
    }
  ];

  const filteredSections = sections.filter(sec => {
    const matchesCategory = activeCategory === "all" || sec.category === activeCategory;
    const matchesQuery = searchQuery === "" ||
      sec.title.toLowerCase().includes(searchQuery.toLowerCase()) ||
      sec.description.toLowerCase().includes(searchQuery.toLowerCase());
    return matchesCategory && matchesQuery;
  });

  const selectedSection = sections.find(s => s.id === activeSection) || sections[0];

  return (
    <div className="min-h-screen flex flex-col bg-slate-950 text-slate-50 relative selection:bg-sky-500/20">
      <div className="absolute inset-0 bg-grid-pattern opacity-20 fixed pointer-events-none" />
      <div className="absolute top-0 right-1/4 w-96 h-96 bg-sky-500/10 rounded-full blur-3xl pointer-events-none" />
      <Navbar />

      <main className="flex-1 pt-28 pb-20 px-4 sm:px-8 max-w-7xl mx-auto w-full relative z-10">
        {/* Header Banner */}
        <div className="mb-10 text-center sm:text-left flex flex-col sm:flex-row sm:items-end justify-between gap-6 border-b border-slate-800/80 pb-8">
          <div>
            <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full border border-sky-500/30 bg-sky-500/10 text-sky-400 text-xs font-semibold uppercase tracking-widest mb-3">
              <BookOpen className="w-3.5 h-3.5" />
              <span>Developer Reference & Guide</span>
            </div>
            <h1 className="text-4xl sm:text-5xl font-display font-bold text-white tracking-tight">
              Aegis <span className="text-sky-400">Analysis & SDK</span> Docs
            </h1>
            <p className="text-slate-400 text-base mt-2 max-w-2xl">
              Complete guide for integrating Aegis security analysis, multi-layer policy enforcement, and real-time LLM risk scoring.
            </p>
          </div>

          {/* Search Box */}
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

        {/* Categories Bar */}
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

        {/* Content Layout */}
        <div className="grid lg:grid-cols-12 gap-8">
          {/* Sidebar Section List */}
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

          {/* Main Doc Viewer */}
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
