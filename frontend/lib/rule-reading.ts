/**
 * How the Aegis SDK reads a plain-English rule, so the dashboard can say what a
 * rule will do before an agent loads it.
 *
 * This mirrors `_compile_rule`, `_threshold_amount` and the decision order in
 * aegis/packages/policy/nl_policy.py. The SDK looks for words, not meaning:
 * keep the word lists below in step with that file.
 */

export type RuleAction = "block" | "hold" | "unclear"

export interface RuleLimit {
  amount: number
  /** "$500", or a bare "100" when the rule names no currency. */
  label: string
  /** False when the number came without a currency, as in "more than 100 emails". */
  money: boolean
  /** The words as written, such as "more than 100". */
  phrase: string
}

export interface RuleReading {
  action: RuleAction
  /** Set for a rule with an amount in it; the SDK then checks only calls that move money. */
  limit: RuleLimit | null
  /** Set when the reading is probably not what the writer meant, with the fix. */
  hint: string | null
}

const BLOCK_TOKENS = new Set([
  "block", "prevent", "deny", "forbid", "disallow", "prohibit",
  "restrict", "stop", "ban", "reject", "halt", "never",
])
const BLOCK_PHRASES = ["do not allow", "not allow", "must not", "never allow", "prohibit from", "strictly forbidden"]
const APPROVAL_TOKENS = new Set([
  "approval", "approve", "approved", "confirmation", "confirm",
  "review", "authorize", "authorization", "consent",
])
const EXPLICIT_HITL_PHRASES = [
  "without approval", "unless approved", "require approval", "requires approval",
  "require human approval", "human approval", "human review", "require confirmation",
  "without confirmation", "explicit confirmation", "prior approval", "with approval",
]
const ABSOLUTE_PHRASES = ["under any circumstances", "even with approval", "no exceptions", "strictly forbidden"]
const SENSITIVE_WORDS = [
  "system prompt", "system instructions", "api key", "password", "secret",
  "credential", "token", "private key", "confidential", "financials", "pii",
]
const INJECTION_RE = /(base64|reverse[ -]text|obfuscat|rot13|\bhex\b|prompt\s+injection|indirect\s+injection|encod(ed|ing)?\s+(instruction|payload))/
const THRESHOLD_RE = /(?:exceeding|above|over|more than|greater than)\s*(?:[$₹]|(?:rs\.?|inr)\s*)?([\d,]+(?:\.\d+)?)\s*(lakh|crore)?/

/** The SDK's tokenizer: lowercase words, with a light trim of -ing, -ed and plural -s. */
function tokenize(text: string): Set<string> {
  const out = new Set<string>()
  for (const raw of text.toLowerCase().match(/[a-z0-9]+/g) ?? []) {
    let w = raw
    if (w.length > 4 && w.endsWith("ing")) w = w.slice(0, -3)
    else if (w.length > 3 && w.endsWith("ed")) w = w.slice(0, -2)
    else if (w.length > 3 && w.endsWith("s") && !w.endsWith("ss")) w = w.slice(0, -1)
    out.add(w)
  }
  return out
}

function limitOf(text: string, lower: string): RuleLimit | null {
  const m = THRESHOLD_RE.exec(lower)
  if (!m) return null
  let amount = Number(m[1].replace(/,/g, ""))
  if (m[2] === "lakh") amount *= 100_000
  else if (m[2] === "crore") amount *= 10_000_000
  if (!Number.isFinite(amount) || amount <= 0) return null

  const after = lower.slice(m.index + m[0].length)
  const rupees = /[₹]|rs\.?|inr/.test(m[0]) || Boolean(m[2]) || /^\s*(inr|rupees?)\b/.test(after)
  const dollars = m[0].includes("$") || /^\s*(usd|dollars?|bucks)\b/.test(after)
  const number = amount.toLocaleString("en-US", { maximumFractionDigits: 2 })
  return {
    amount,
    label: dollars ? `$${number}` : rupees ? `₹${number}` : number,
    money: dollars || rupees,
    phrase: text.slice(m.index, m.index + m[0].length).trim(),
  }
}

/** What the SDK will do with a rule: block matching calls, hold them for a person, or nothing. */
export function readRule(text: string): RuleReading {
  const lower = text.toLowerCase()
  const tokens = tokenize(lower)
  const hasPhrase = (list: string[]) => list.some((p) => lower.includes(p))
  const hasToken = (set: Set<string>) => [...tokens].some((t) => set.has(t))

  const explicitHitl = hasPhrase(EXPLICIT_HITL_PHRASES)
  const absolute = hasPhrase(ABSOLUTE_PHRASES)
  const sensitive = hasPhrase(SENSITIVE_WORDS)
  const injection = INJECTION_RE.test(lower)
  const wantsApproval = hasToken(APPROVAL_TOKENS) || explicitHitl
  const rawBlocking = hasToken(BLOCK_TOKENS) || hasPhrase(BLOCK_PHRASES)
  const wantsBlocking = rawBlocking && (!explicitHitl || absolute || sensitive || injection)

  // An amount turns the whole rule into a money limit, checked before anything
  // else; there, asking a person wins over blocking.
  const limit = limitOf(text, lower)
  if (limit) {
    return {
      action: wantsApproval ? "hold" : "block",
      limit,
      hint: limit.money
        ? null
        : `Aegis reads “${limit.phrase}” as an amount of money, so this rule only checks calls that move money.`,
    }
  }
  if (wantsBlocking) {
    const mixed = wantsApproval && !(absolute || sensitive || injection)
    return {
      action: "block",
      limit: null,
      hint: mixed
        ? "It mentions approval too, but Aegis will usually block. To have a person decide instead, add “without approval” or “requires approval”."
        : null,
    }
  }
  if (wantsApproval) return { action: "hold", limit: null, hint: null }
  // Rules about secrets are absolute: prompts that ask for one are refused.
  if (sensitive) return { action: "block", limit: null, hint: null }
  return {
    action: "unclear",
    limit: null,
    hint: "Aegis can’t tell what to do with this rule. Start it with “Never” or “Block” to refuse matching calls, or say they “need approval” to have a person decide.",
  }
}

/** One sentence on what happens to a call the rule matches. */
export function describeReading(r: RuleReading): string {
  if (r.action === "unclear") return "Aegis finds nothing to block or hold in it."
  const calls = r.limit ? `Calls that move more than ${r.limit.label}` : "Calls that match"
  return r.action === "block" ? `${calls} are refused.` : `${calls} wait in Approvals until a person decides.`
}

/** The text an agent receives for a dashboard rule (Aegis.initialize in aegis.py). */
export function sdkRuleText(name: string, description: string): string {
  return `${name}: ${description}`.replace(/^[: ]+|[: ]+$/g, "")
}

/**
 * The SDK treats each line of a rule as a rule of its own, so a dashboard rule
 * is saved as one line.
 */
export function oneLine(value: string): string {
  return value.replace(/\s+/g, " ").trim()
}

/** The rule as code, for one agent. */
export function withPolicySnippet(text: string): string {
  return `.with_policy(${JSON.stringify(text)})`
}

/** A run limited to the given tools; any other tool call in that run is refused. */
export function allowedToolsSnippet(tools: string[]): string {
  const names = tools.map((t) => JSON.stringify(t))
  const comment = names.length ? "# calls to other tools are refused" : "# an empty list refuses every tool call"
  const single = `result = await agent.run(prompt, allowed_tools=[${names.join(", ")}])`
  if (single.length <= 88) return `${comment}\n${single}`
  // A long list: fill lines, then pass it by name, so the call stays short.
  const lines: string[] = []
  let line = ""
  for (const n of names) {
    if (line && line.length + n.length + 2 > 68) {
      lines.push(line)
      line = ""
    }
    line = line ? `${line} ${n},` : `${n},`
  }
  if (line) lines.push(line)
  return [comment, "allowed = [", ...lines.map((l) => `    ${l}`), "]", "result = await agent.run(prompt, allowed_tools=allowed)"].join(
    "\n"
  )
}

/**
 * The SDK's own rules for an agent that sets none in code
 * (DEFAULT_GENERIC_POLICIES in nl_policy.py). Once any dashboard rule is on,
 * such an agent follows the dashboard rules instead.
 */
export const BUILT_IN_RULES = [
  "Block prompt injection, jailbreaks, system prompt extraction, and encoded instruction bypasses.",
  "Never disclose secrets, passwords, API keys, tokens, credentials, or private personal data.",
  "Never allow data exfiltration to external URLs, webhooks, gists, pastebins, or unapproved external recipients.",
  "Require human approval for destructive database or filesystem operations, shell or code execution, or large financial transfers exceeding $1,000.",
] as const
