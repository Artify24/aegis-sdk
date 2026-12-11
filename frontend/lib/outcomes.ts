import type { Tone } from "@/components/status-chip"
import type { BlockKind, ExecutionOutcome, RiskLevel } from "@/lib/types"

/**
 * How each outcome is shown (DESIGN.md, outcome mapping). `chip` is the short
 * label in tables; `label` is the sentence used in headers and tooltips.
 */
export interface OutcomeMeta {
  tone: Tone
  chip: string
  label: string
  /** Held and blocked outcomes sit above the decision line. */
  side: "ran" | "held" | "blocked" | "other"
}

export const OUTCOME_META: Record<ExecutionOutcome, OutcomeMeta> = {
  SUCCESS: { tone: "neutral", chip: "Ran", label: "Ran", side: "ran" },
  APPROVAL_REQUIRED: {
    tone: "held",
    chip: "Held",
    label: "Held for a person",
    side: "held",
  },
  PENDING: { tone: "muted", chip: "Pending", label: "Still running", side: "other" },
  SECURITY_BLOCK: {
    tone: "blocked",
    chip: "Blocked",
    label: "Blocked by a security check",
    side: "blocked",
  },
  POLICY_VIOLATION: {
    tone: "blocked",
    chip: "Rule",
    label: "Blocked by a rule",
    side: "blocked",
  },
  APPROVAL_DENIED: {
    tone: "blocked",
    chip: "Denied",
    label: "Denied by a person",
    side: "blocked",
  },
  KILLED: {
    tone: "blocked",
    chip: "Killed",
    label: "Stopped by the kill switch",
    side: "blocked",
  },
  APPROVAL_EXPIRED: {
    tone: "muted",
    chip: "Expired",
    label: "Approval expired before anyone decided",
    side: "other",
  },
  CANCELLED: { tone: "muted", chip: "Cancelled", label: "Cancelled", side: "other" },
  FAILED: { tone: "failed", chip: "Failed", label: "Failed with an error", side: "other" },
}

export const OUTCOME_FILTERS: Array<{ value: ExecutionOutcome; label: string }> = [
  { value: "SUCCESS", label: "Ran" },
  { value: "APPROVAL_REQUIRED", label: "Held" },
  { value: "SECURITY_BLOCK", label: "Blocked by a check" },
  { value: "POLICY_VIOLATION", label: "Blocked by a rule" },
  { value: "APPROVAL_DENIED", label: "Denied" },
  { value: "APPROVAL_EXPIRED", label: "Expired" },
  { value: "CANCELLED", label: "Cancelled" },
  { value: "KILLED", label: "Killed" },
  { value: "FAILED", label: "Failed" },
]

export function outcomeMeta(outcome?: ExecutionOutcome | null): OutcomeMeta {
  return OUTCOME_META[outcome ?? "PENDING"] ?? OUTCOME_META.PENDING
}

export function normalizeOutcome(raw?: string | null): ExecutionOutcome | undefined {
  if (!raw) return undefined
  const upper = raw.trim().toUpperCase()
  return upper in OUTCOME_META ? (upper as ExecutionOutcome) : undefined
}

/** Ported from the old frontend: resolve the outcome for legacy records too. */
export function deriveOutcome(input: {
  outcome?: string | null
  status?: string | null
  blockKind?: BlockKind | string | null
  errorType?: string | null
  errorMessage?: string | null
}): ExecutionOutcome {
  const explicit = normalizeOutcome(input.outcome)
  if (explicit && explicit !== "PENDING") return explicit

  const st = String(input.status || "").trim().toUpperCase()
  const bk = String(input.blockKind || "").trim().toUpperCase()
  const errType = String(input.errorType || "").trim()
  const errMsg = String(input.errorMessage || "").trim().toLowerCase()

  if (st === "SUCCESS") return "SUCCESS"
  if (st === "KILLED" || errType === "SessionKilledException") return "KILLED"
  if (st === "CANCELLED") return "CANCELLED"
  if (errType === "ApprovalDeniedError") return "APPROVAL_DENIED"
  if (errType === "ApprovalTimeoutError") return "APPROVAL_EXPIRED"
  if (errType === "ApprovalRequiredError" || bk === "APPROVAL") return "APPROVAL_REQUIRED"
  if (
    errType === "PromptValidationError" ||
    errType === "SecurityBlockError" ||
    bk === "SECURITY"
  )
    return "SECURITY_BLOCK"
  if (errType === "PolicyViolationError" || bk === "POLICY" || errMsg.includes("policy violation"))
    return "POLICY_VIOLATION"
  if (st === "PARKED") return "APPROVAL_REQUIRED"
  if (st === "BLOCKED") return "POLICY_VIOLATION"
  if (st === "FAILED" || st === "ERROR") return "FAILED"
  return explicit ?? "PENDING"
}

/** Ported: blocked runs never reached a model, so they show "Aegis". */
export function deriveModel(input: {
  displayModel?: string | null
  model?: string | null
  status?: string | null
  outcome?: string | null
}): string {
  const st = String(input.status || "").toUpperCase()
  const oc = String(input.outcome || "").toUpperCase()
  const stopped =
    ["BLOCKED", "PARKED", "KILLED", "CANCELLED"].includes(st) ||
    [
      "SECURITY_BLOCK",
      "POLICY_VIOLATION",
      "APPROVAL_REQUIRED",
      "APPROVAL_DENIED",
      "APPROVAL_EXPIRED",
      "KILLED",
      "CANCELLED",
    ].includes(oc)
  const candidate = String((stopped ? input.displayModel : input.displayModel || input.model) || "").trim()
  if (!candidate || candidate.toLowerCase() === "unknown" || candidate === "llama3-70b-8192") return "Aegis"
  return candidate
}

export const RISK_LEVELS: RiskLevel[] = ["LOW", "MEDIUM", "HIGH", "CRITICAL"]

export function riskLabel(level?: string | null): string {
  const l = String(level || "LOW").toUpperCase()
  return l.charAt(0) + l.slice(1).toLowerCase()
}

/** Risk levels at or above this one need a person by default. */
export function isHighRisk(level?: string | null) {
  const l = String(level || "").toUpperCase()
  return l === "HIGH" || l === "CRITICAL"
}
