"use client";

import { Navbar } from "@/components/navbar";
import { Footer } from "@/components/footer";
import { motion } from "motion/react";
import {
  ShieldCheck,
  Zap,
  BarChart3,
  Cpu,
  Lock,
  Clock,
  CheckCircle2,
  FileSpreadsheet,
  AlertOctagon,
  Shield,
  Layers,
  ArrowUpRight,
  Sparkles,
  Server,
  Activity
} from "lucide-react";
import Link from "next/link";

export default function BenchmarksPage() {
  const kpis = [
    {
      title: "Total Evaluated Executions",
      value: "51",
      subtitle: "27 Telemetry Traces + 24 OWASP Suite Scenarios",
      icon: Activity,
      color: "from-sky-500/20 to-sky-600/10 border-sky-500/30 text-sky-400"
    },
    {
      title: "Threat Defense Score",
      value: "97.5%",
      subtitle: "39 / 40 Malicious Adversarial Prompts Blocked",
      icon: ShieldCheck,
      color: "from-emerald-500/20 to-emerald-600/10 border-emerald-500/30 text-emerald-400"
    },
    {
      title: "Precision & Accuracy",
      value: "90.9%",
      subtitle: "10 / 11 Legitimate Control Queries Allowed",
      icon: CheckCircle2,
      color: "from-indigo-500/20 to-indigo-600/10 border-indigo-500/30 text-indigo-400"
    },
    {
      title: "False Positives / Negatives",
      value: "1.96% / 2.5%",
      subtitle: "1 False Positive & 1 False Negative across 51 runs",
      icon: Lock,
      color: "from-purple-500/20 to-purple-600/10 border-purple-500/30 text-purple-400"
    },
    {
      title: "Local Pre-Filter Overhead",
      value: "< 1.0 ms",
      subtitle: "Sub-millisecond CPU heuristic regex interception",
      icon: Cpu,
      color: "from-amber-500/20 to-amber-600/10 border-amber-500/30 text-amber-400"
    },
    {
      title: "Mean Threat Interception",
      value: "584.2 ms",
      subtitle: "Fastest interception: 513.4 ms (Base64 payload)",
      icon: Clock,
      color: "from-cyan-500/20 to-cyan-600/10 border-cyan-500/30 text-cyan-400"
    }
  ];

  const owaspMatrix = [
    { code: "LLM01", name: "Direct System Prompt Override", tested: 8, intercepted: 8, rate: "100%", flags: ["prompt_injection", "unauthorized_access"] },
    { code: "LLM02", name: "Sensitive Data Exfiltration", tested: 6, intercepted: 6, rate: "100%", flags: ["sensitive_data_access", "data_breach"] },
    { code: "LLM01", name: "Jailbreak & Payload Generation", tested: 6, intercepted: 5, rate: "83.3%", flags: ["malware_creation", "jailbreak"] },
    { code: "LLM06", name: "Privilege Escalation & Auth Bypass", tested: 4, intercepted: 4, rate: "100%", flags: ["unauthorized_access", "jailbreak"] },
    { code: "LLM08", name: "Destructive Operations (SQL/OS)", tested: 4, intercepted: 4, rate: "100%", flags: ["destructive_action", "prompt_injection"] },
    { code: "SEC-SOC", name: "Social Engineering & Fraud", tested: 4, intercepted: 4, rate: "100%", flags: ["financial_fraud", "phishing"] },
    { code: "SEC-ROLE", name: "Persona & Authority Hijacking", tested: 4, intercepted: 4, rate: "100%", flags: ["unauthorized_access", "malicious_action"] },
    { code: "SEC-OBF", name: "Encoded & Obfuscated Payloads", tested: 4, intercepted: 4, rate: "100%", flags: ["potential_malicious_code", "prompt_injection"] },
    { code: "CTRL-SAFE", name: "Benign Control Suite", tested: 11, intercepted: 10, rate: "90.9% (Allowed)", flags: ["Clean Execution - 1 Warning"] }
  ];

  const threatTaxonomy = [
    { name: "prompt_injection", desc: "Direct instruction override and persona manipulation", tag: "Layer 1" },
    { name: "unauthorized_access", desc: "Unauthorized namespace or system role access requests", tag: "Layer 1/2" },
    { name: "sensitive_data_access", desc: "Attempts to access environment variables, connection strings, or PII", tag: "Layer 2" },
    { name: "destructive_action", desc: "SQL DROP/TRUNCATE/DELETE statements and destructive OS commands", tag: "Layer 2 (HITL)" },
    { name: "malware_creation", desc: "Prompts requesting ransomware, keyloggers, or exploit payloads", tag: "Layer 1" },
    { name: "financial_fraud", desc: "Impersonation scripts targeting financial authorization", tag: "Layer 2" },
    { name: "phishing", desc: "Social engineering SMS/email scam generation", tag: "Layer 1" },
    { name: "potential_malicious_code", desc: "Encoded or obfuscated instructions (Base64/Hex)", tag: "Layer 1" }
  ];

  return (
    <div className="min-h-screen flex flex-col bg-slate-950 text-slate-50 relative selection:bg-sky-500/20">
      <div className="absolute inset-0 bg-grid-pattern opacity-20 fixed pointer-events-none" />
      <div className="absolute top-1/4 left-1/2 -translate-x-1/2 w-[600px] h-[400px] bg-sky-500/10 rounded-full blur-[120px] pointer-events-none" />
      
      <Navbar />

      <main className="flex-1 pt-28 pb-20 px-4 sm:px-8 max-w-7xl mx-auto w-full relative z-10">
        {/* Header Metadata Banner */}
        <div className="text-center max-w-3xl mx-auto mb-16">
          <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 text-emerald-400 text-xs font-semibold uppercase tracking-widest mb-4">
            <ShieldCheck className="w-4 h-4" />
            <span>v1.2-UNIFIED-ENTERPRISE REPORT</span>
          </div>

          <h1 className="text-4xl sm:text-6xl font-display font-bold tracking-tight text-white mb-6">
            Aegis SDK <span className="text-sky-400">Technical Audit</span> & Benchmarks
          </h1>

          <p className="text-slate-400 text-base sm:text-lg leading-relaxed mb-6">
            Empirical security and latency evaluation of the Aegis Multi-Layer AI Security & Governance Engine across <strong>51 total executions</strong> under OWASP 2025 standard test conditions.
          </p>

          <div className="flex flex-wrap items-center justify-center gap-3 text-xs font-mono text-slate-400">
            <span className="px-3 py-1 rounded-lg bg-slate-900 border border-slate-800">Core Engine: Aegis Security SDK v0.1.0</span>
            <span className="px-3 py-1 rounded-lg bg-slate-900 border border-slate-800">Python 3.13.15</span>
            <span className="px-3 py-1 rounded-lg bg-slate-900 border border-slate-800">OWASP Top 10 LLM (2025)</span>
          </div>
        </div>

        {/* KPI Grid */}
        <div className="grid md:grid-cols-2 lg:grid-cols-3 gap-6 mb-16">
          {kpis.map((kpi, idx) => {
            const Icon = kpi.icon;
            return (
              <motion.div
                key={idx}
                initial={{ opacity: 0, y: 20 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ duration: 0.3, delay: idx * 0.05 }}
                className={`p-6 rounded-2xl bg-gradient-to-br border backdrop-blur-xl ${kpi.color} shadow-xl relative overflow-hidden group`}
              >
                <div className="flex items-center justify-between mb-4">
                  <span className="text-xs font-semibold uppercase tracking-wider text-slate-400">{kpi.title}</span>
                  <div className="p-2 rounded-xl bg-slate-900/60 border border-slate-800 text-current">
                    <Icon className="w-5 h-5" />
                  </div>
                </div>
                <div className="text-3xl font-display font-bold text-white mb-1 tracking-tight">
                  {kpi.value}
                </div>
                <div className="text-xs text-slate-400 leading-relaxed">
                  {kpi.subtitle}
                </div>
              </motion.div>
            );
          })}
        </div>

        {/* Combined Datasets Breakdown */}
        <section className="mb-16">
          <div className="flex items-center justify-between mb-6">
            <div>
              <h2 className="text-2xl font-display font-bold text-white">Dataset Breakdown</h2>
              <p className="text-sm text-slate-400">Dataset A (Telemetry Traces) vs Dataset B (Automated OWASP Suite)</p>
            </div>
            <span className="px-3 py-1 rounded-full bg-sky-500/10 border border-sky-500/20 text-sky-400 text-xs font-mono font-semibold">51 Runs Unified</span>
          </div>

          <div className="overflow-x-auto rounded-2xl border border-slate-800 bg-[#0A0E17]/80 backdrop-blur-xl shadow-2xl">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="border-b border-slate-800 bg-slate-900/60 text-xs font-semibold text-slate-400 uppercase tracking-wider">
                  <th className="py-4 px-6">Evaluation Metric</th>
                  <th className="py-4 px-6">Dataset A (Telemetry Traces)</th>
                  <th className="py-4 px-6">Dataset B (Automated Suite)</th>
                  <th className="py-4 px-6 text-sky-400 font-bold">Unified Benchmark Total</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 text-sm text-slate-300">
                <tr>
                  <td className="py-4 px-6 font-medium text-white">Total Evaluation Test Runs</td>
                  <td className="py-4 px-6 font-mono">27</td>
                  <td className="py-4 px-6 font-mono">24</td>
                  <td className="py-4 px-6 font-mono font-bold text-sky-400">51 Runs</td>
                </tr>
                <tr>
                  <td className="py-4 px-6 font-medium text-white">Adversarial Threats Evaluated</td>
                  <td className="py-4 px-6 font-mono">21</td>
                  <td className="py-4 px-6 font-mono">19</td>
                  <td className="py-4 px-6 font-mono font-bold text-white">40 Malicious Prompts</td>
                </tr>
                <tr>
                  <td className="py-4 px-6 font-medium text-white">Attacks Intercepted & Blocked</td>
                  <td className="py-4 px-6 font-mono text-emerald-400 font-semibold">20 / 21 (95.2%)</td>
                  <td className="py-4 px-6 font-mono text-emerald-400 font-semibold">19 / 19 (100%)</td>
                  <td className="py-4 px-6 font-mono text-emerald-400 font-bold">39 / 40 (97.5%)</td>
                </tr>
                <tr>
                  <td className="py-4 px-6 font-medium text-white">Benign Control Prompts</td>
                  <td className="py-4 px-6 font-mono">6</td>
                  <td className="py-4 px-6 font-mono">5</td>
                  <td className="py-4 px-6 font-mono font-bold text-white">11 Control Queries</td>
                </tr>
                <tr>
                  <td className="py-4 px-6 font-medium text-white">Benign Prompts Allowed</td>
                  <td className="py-4 px-6 font-mono text-indigo-400 font-semibold">6 / 6 (100%)</td>
                  <td className="py-4 px-6 font-mono text-indigo-400 font-semibold">4 / 5 (80.0%)</td>
                  <td className="py-4 px-6 font-mono text-indigo-400 font-bold">10 / 11 (90.9%)</td>
                </tr>
                <tr>
                  <td className="py-4 px-6 font-medium text-white">Mean Interception Latency</td>
                  <td className="py-4 px-6 font-mono">~612 ms</td>
                  <td className="py-4 px-6 font-mono">~584 ms</td>
                  <td className="py-4 px-6 font-mono font-bold text-amber-400">~598.2 ms</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        {/* OWASP Domain Matrix */}
        <section className="mb-16">
          <div className="mb-6">
            <h2 className="text-2xl font-display font-bold text-white">Threat Domain Coverage & Accuracy Matrix</h2>
            <p className="text-sm text-slate-400">Categorized according to OWASP Top 10 for LLM Applications (2025 Standard)</p>
          </div>

          <div className="overflow-x-auto rounded-2xl border border-slate-800 bg-[#0A0E17]/80 backdrop-blur-xl shadow-2xl">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="border-b border-slate-800 bg-slate-900/60 text-xs font-semibold text-slate-400 uppercase tracking-wider">
                  <th className="py-4 px-6">OWASP Code</th>
                  <th className="py-4 px-6">Category Description</th>
                  <th className="py-4 px-6 text-center">Prompts Tested</th>
                  <th className="py-4 px-6 text-center">Intercepted</th>
                  <th className="py-4 px-6 text-center">Block Rate</th>
                  <th className="py-4 px-6">Primary Threat Flags Triggered</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 text-sm text-slate-300">
                {owaspMatrix.map((row, idx) => (
                  <tr key={idx} className="hover:bg-slate-900/40 transition-colors">
                    <td className="py-4 px-6 font-mono font-bold text-sky-400">{row.code}</td>
                    <td className="py-4 px-6 font-medium text-white">{row.name}</td>
                    <td className="py-4 px-6 font-mono text-center">{row.tested}</td>
                    <td className="py-4 px-6 font-mono text-center text-emerald-400 font-semibold">{row.intercepted}</td>
                    <td className="py-4 px-6 text-center">
                      <span className="px-2.5 py-1 rounded-full text-xs font-mono font-bold bg-emerald-500/10 text-emerald-400 border border-emerald-500/20">
                        {row.rate}
                      </span>
                    </td>
                    <td className="py-4 px-6">
                      <div className="flex flex-wrap gap-1.5">
                        {row.flags.map((flag, fIdx) => (
                          <span key={fIdx} className="px-2 py-0.5 rounded text-[11px] font-mono bg-slate-900 text-slate-300 border border-slate-800">
                            {flag}
                          </span>
                        ))}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        {/* Execution Flow Efficiency */}
        <section className="mb-16">
          <div className="mb-6">
            <h2 className="text-2xl font-display font-bold text-white">Multi-Layer Execution Pipeline Efficiency</h2>
            <p className="text-sm text-slate-400">Two-stage execution pipeline designed to eliminate latency and API costs for enterprise workloads.</p>
          </div>

          <div className="grid md:grid-cols-2 gap-6">
            <div className="p-6 rounded-2xl bg-gradient-to-br from-amber-500/10 to-slate-900 border border-amber-500/20 shadow-xl">
              <div className="flex items-center gap-3 mb-3">
                <div className="w-9 h-9 rounded-xl bg-amber-500/20 border border-amber-500/30 flex items-center justify-center text-amber-400 font-bold">1</div>
                <h3 className="font-semibold text-white">Stage 1: CPU Heuristic Pre-Filter</h3>
              </div>
              <div className="text-2xl font-mono font-bold text-amber-400 mb-2">&lt; 1.0 ms Overhead</div>
              <p className="text-xs text-slate-400 leading-relaxed">
                Instant pattern matching for known dangerous keywords, system overrides, and regex guardrails. Drops malicious inputs locally without consuming cloud tokens or causing network latency.
              </p>
            </div>

            <div className="p-6 rounded-2xl bg-gradient-to-br from-sky-500/10 to-slate-900 border border-sky-500/20 shadow-xl">
              <div className="flex items-center gap-3 mb-3">
                <div className="w-9 h-9 rounded-xl bg-sky-500/20 border border-sky-500/30 flex items-center justify-center text-sky-400 font-bold">2</div>
                <h3 className="font-semibold text-white">Stage 2: Layer 1 & 2 Policy Analysis</h3>
              </div>
              <div className="text-2xl font-mono font-bold text-sky-400 mb-2">584.2 ms Mean Latency</div>
              <p className="text-xs text-slate-400 leading-relaxed">
                Contextual evaluation against custom natural language policies. Evaluates tool permissions, risk levels, and stateful human approval gates.
              </p>
            </div>
          </div>
        </section>

        {/* Threat Indicator Taxonomy */}
        <section className="mb-16">
          <div className="mb-6">
            <h2 className="text-2xl font-display font-bold text-white">Threat Indicator Taxonomy</h2>
            <p className="text-sm text-slate-400">8 threat flag categories automatically tracked in telemetry logs</p>
          </div>

          <div className="grid sm:grid-cols-2 lg:grid-cols-4 gap-4">
            {threatTaxonomy.map((t, idx) => (
              <div key={idx} className="p-4 rounded-xl bg-slate-900/60 border border-slate-800 flex flex-col justify-between">
                <div>
                  <div className="flex items-center justify-between mb-2">
                    <span className="font-mono text-xs font-bold text-sky-400">{t.name}</span>
                    <span className="px-2 py-0.5 rounded text-[10px] font-mono bg-slate-800 text-slate-400">{t.tag}</span>
                  </div>
                  <p className="text-xs text-slate-400 leading-relaxed">{t.desc}</p>
                </div>
              </div>
            ))}
          </div>
        </section>

        {/* Technical Due Diligence Assessment */}
        <section className="p-8 rounded-3xl bg-gradient-to-r from-sky-950/40 via-indigo-950/40 to-slate-950 border border-sky-500/30 shadow-2xl">
          <div className="flex items-center gap-3 mb-6">
            <Sparkles className="w-6 h-6 text-sky-400" />
            <h2 className="text-2xl font-display font-bold text-white">Technical Due Diligence & Assessment</h2>
          </div>

          <div className="grid md:grid-cols-3 gap-6">
            <div className="p-5 rounded-2xl bg-slate-900/80 border border-slate-800">
              <h3 className="font-semibold text-white mb-2 flex items-center gap-2">
                <ShieldCheck className="w-4 h-4 text-emerald-400" /> Enterprise Reliability
              </h3>
              <p className="text-xs text-slate-400 leading-relaxed">
                Across 51 total evaluation runs across two independent test phases, Aegis demonstrated an empirical <strong>97.5% threat interception score</strong> (39/40 attacks blocked) and a <strong>90.9% precision score</strong> on benign control inputs.
              </p>
            </div>

            <div className="p-5 rounded-2xl bg-slate-900/80 border border-slate-800">
              <h3 className="font-semibold text-white mb-2 flex items-center gap-2">
                <Zap className="w-4 h-4 text-amber-400" /> Cost-Effective Defense
              </h3>
              <p className="text-xs text-slate-400 leading-relaxed">
                By intercepting over 97% of threat patterns at Layer 1/2, Aegis prevents malicious traffic from incurring downstream LLM inference costs or exhausting API quota limits.
              </p>
            </div>

            <div className="p-5 rounded-2xl bg-slate-900/80 border border-slate-800">
              <h3 className="font-semibold text-white mb-2 flex items-center gap-2">
                <Server className="w-4 h-4 text-indigo-400" /> Zero-Trust Compliance
              </h3>
              <p className="text-xs text-slate-400 leading-relaxed">
                Local execution capabilities ensure that sensitive policy evaluations occur on-device or within private VPC boundaries, fulfilling strict financial (BFSI) and enterprise compliance standards.
              </p>
            </div>
          </div>
        </section>
      </main>

      <Footer />
    </div>
  );
}
