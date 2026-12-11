/**
 * Project settings the dashboard offers, and the SDK snippets that connect an
 * agent to a project. Provider classes and environment variables match the
 * Python SDK (aegis/packages/providers.py and Aegis.__init__).
 */

import { API_BASE_URL } from "@/lib/api"

export const ENVIRONMENTS = [
  { value: "development", label: "Development" },
  { value: "staging", label: "Staging" },
  { value: "production", label: "Production" },
] as const

export function environmentLabel(env: string | null | undefined): string {
  const v = String(env || "development").toLowerCase()
  return ENVIRONMENTS.find((e) => e.value === v)?.label ?? v.charAt(0).toUpperCase() + v.slice(1)
}

/** Model providers the SDK ships a class for, and where each reads its own key. */
export const PROVIDERS = [
  { value: "OpenAI", cls: "OpenAIProvider", keyEnv: "OPENAI_API_KEY" },
  { value: "Anthropic", cls: "AnthropicProvider", keyEnv: "ANTHROPIC_API_KEY" },
  { value: "Gemini", cls: "GeminiProvider", keyEnv: "GEMINI_API_KEY" },
  { value: "Groq", cls: "GroqProvider", keyEnv: "GROQ_API_KEY" },
  { value: "NVIDIA", cls: "NVIDIAProvider", keyEnv: "NVIDIA_API_KEY" },
  { value: "Ollama", cls: "OllamaProvider", keyEnv: null },
  { value: "Hugging Face", cls: "HuggingFaceProvider", keyEnv: null },
] as const

export type ProviderInfo = (typeof PROVIDERS)[number]

const squash = (s: string) => s.toLowerCase().replace(/[\s_-]/g, "")

/** The SDK provider for a project's provider name; OpenAI when unknown. */
export function providerOf(name: string | null | undefined): ProviderInfo {
  const n = squash(String(name || ""))
  if (n === "google") return PROVIDERS[2]
  return PROVIDERS.find((p) => squash(p.value) === n) ?? PROVIDERS[0]
}

/** Where the SDK sends its reports: the API host, without the /api path. */
export const SDK_BACKEND_URL = API_BASE_URL.replace(/\/api$/, "")

export const INSTALL_COMMAND = "pip install aegis-security-sdk"

/** The two variables the SDK reads to report to this dashboard. */
export function envSnippet(): string {
  return [
    "# paste the project's API key",
    'export AEGIS_API_KEY="ag_..."',
    `export AEGIS_BACKEND_URL="${SDK_BACKEND_URL}"`,
  ].join("\n")
}

/** A minimal agent for this project, with its provider and held calls sent here. */
export function agentSnippet(project: { name: string; provider: string }): string {
  const p = providerOf(project.provider)
  const providerNote = p.keyEnv ? `  # reads ${p.keyEnv}` : p.value === "Ollama" ? "  # runs on your machine" : ""
  return `from aegis import Aegis, ${p.cls}

agent = (
    Aegis(name=${JSON.stringify(project.name)}, mode="enforce")
    .with_provider(${p.cls}())${providerNote}
    .with_tools([lookup_order, issue_refund])  # your agent's tools
    .with_hitl("dashboard")  # held calls wait in Approvals
)

async with agent:
    result = await agent.run("Where is order 48213?")`
}
