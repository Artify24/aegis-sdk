import { CheckIcon, MinusIcon, PauseIcon, XIcon } from "lucide-react"

import type { ApprovalRecord } from "@/lib/approvals"
import { formatDuration, formatTimestamp, sentence } from "@/lib/format"
import { riskLabel } from "@/lib/outcomes"
import type { ExecutionDetail } from "@/lib/types"
import { cn } from "@/lib/utils"

type State = "pass" | "held" | "blocked" | "approved" | "failed" | "skipped" | "muted"

interface Step {
  key: string
  title: string
  detail: string
  state: State
  ms?: number
}

const PERSON_OUTCOMES = new Set(["APPROVAL_REQUIRED", "APPROVAL_DENIED", "APPROVAL_EXPIRED"])

function humanize(s: string) {
  const t = s.replace(/[_-]+/g, " ").trim()
  return t ? t.charAt(0).toLowerCase() + t.slice(1) : t
}

/** The validator that asked for a person, if the checks name one. */
function holdReason(d: ExecutionDetail, approval?: ApprovalRecord) {
  return (
    sentence(
      approval?.reason ||
        d.layer2.validators.find((v) => /approv/i.test(v.status))?.reason ||
        d.layer2.failureReason
    ) || "A rule asked for a person before this call runs."
  )
}

/**
 * The path one request took through Aegis, in order: prompt check, plan,
 * rules, a person (when one was asked), tools, result. The step that decided
 * the outcome carries its colour; steps after a stop read "Didn’t run".
 */
export function buildTrail(d: ExecutionDetail, approval?: ApprovalRecord): Step[] {
  const o = d.outcome
  const approvedRun = o === "SUCCESS" && String(d.approvalStatus).toUpperCase() === "APPROVED"
  const atPrompt = o === "SECURITY_BLOCK"
  const byRule = o === "POLICY_VIOLATION"
  const person = PERSON_OUTCOMES.has(o) || approvedRun || Boolean(approval)
  const personStopped = PERSON_OUTCOMES.has(o)
  const stopped = atPrompt || byRule || personStopped || o === "KILLED" || o === "CANCELLED"
  const steps: Step[] = []

  steps.push({
    key: "prompt",
    title: "Prompt check",
    state: atPrompt ? "blocked" : "pass",
    detail: atPrompt
      ? sentence(d.layer1.reason || d.layer2.failureReason) || "The prompt failed a security check."
      : `Intent: ${humanize(d.layer1.intent) || "general"}. Rated ${riskLabel(d.riskLevel).toLowerCase()} risk.`,
    ms: d.latency.layer1 || undefined,
  })

  const planned = d.planner.steps.filter((s) => s.tool)
  steps.push({
    key: "plan",
    title: "Plan",
    state: atPrompt ? "skipped" : "pass",
    detail: atPrompt
      ? "Didn’t run. The prompt was stopped first."
      : planned.length
        ? `${planned.length === 1 ? "One step" : `${planned.length} steps`}: ${planned.map((s) => s.tool).join(", ")}.`
        : "Answered without planning a tool call.",
    ms: atPrompt ? undefined : d.latency.planner || undefined,
  })

  const validators = d.layer2.validators
  steps.push({
    key: "rules",
    title: "Rules",
    state: atPrompt ? "skipped" : byRule ? "blocked" : person ? "held" : "pass",
    detail: atPrompt
      ? "Didn’t run."
      : byRule
        ? `${d.layer2.failedValidator ? `${d.layer2.failedValidator} failed. ` : ""}${
            sentence(d.layer2.failureReason || d.layer2.violations[0]) || "A rule blocked this call."
          }`
        : person
          ? holdReason(d, approval)
          : validators.length
            ? `All ${validators.length} checks passed.`
            : "Every rule passed.",
    ms: atPrompt ? undefined : d.latency.layer2 || undefined,
  })

  if (person) {
    const status = approval?.status ?? (approvedRun ? "APPROVED" : o === "APPROVAL_DENIED" ? "DENIED" : o === "APPROVAL_EXPIRED" ? "EXPIRED" : "PENDING")
    const who = approval?.decided_by_email || approval?.decided_by || "a person"
    const when = approval?.decided_at ? ` at ${formatTimestamp(approval.decided_at).split(", ").pop()}` : ""
    steps.push({
      key: "person",
      title: "A person",
      state: status === "APPROVED" ? "approved" : status === "DENIED" ? "blocked" : status === "PENDING" ? "held" : "muted",
      detail:
        status === "APPROVED"
          ? `Approved by ${who}${when}.`
          : status === "DENIED"
            ? `Denied by ${who}${when}.${approval?.decision_reason ? ` "${approval.decision_reason}"` : ""}`
            : status === "EXPIRED"
              ? "Nobody decided before the hold expired."
              : status === "CANCELLED"
                ? "The hold was cancelled."
                : "Waiting for someone with approval rights to decide.",
    })
  }

  const calls = d.toolCalls
  const failedCall = calls.find((c) => /fail|error/i.test(c.status))
  steps.push({
    key: "tools",
    title: "Tools",
    state: stopped ? "skipped" : failedCall ? "failed" : "pass",
    detail: stopped
      ? o === "APPROVAL_REQUIRED"
        ? "Not run yet. The call runs once a person approves it."
        : "Didn’t run."
      : failedCall
        ? `${failedCall.tool} failed${failedCall.error ? `: ${failedCall.error}` : "."}`
        : calls.length
          ? `${calls.length === 1 ? "One call" : `${calls.length} calls`}: ${Array.from(new Set(calls.map((c) => c.tool))).join(", ")}.`
          : "No tools called.",
    ms: stopped ? undefined : d.latency.tools || undefined,
  })

  steps.push({
    key: "result",
    title: "Result",
    state:
      o === "SUCCESS"
        ? approvedRun
          ? "approved"
          : "pass"
        : o === "FAILED"
          ? "failed"
          : o === "APPROVAL_REQUIRED"
            ? "held"
            : o === "APPROVAL_EXPIRED" || o === "CANCELLED" || o === "PENDING"
              ? "muted"
              : "blocked",
    detail:
      o === "SUCCESS"
        ? "The agent got its answer."
        : o === "FAILED"
          ? sentence(d.errorMessage) || "The run failed with an error."
          : o === "APPROVAL_REQUIRED"
            ? "Paused. The agent waits for the decision."
            : o === "KILLED"
              ? "Stopped by the kill switch."
              : o === "CANCELLED"
                ? "Cancelled before it finished."
                : o === "PENDING"
                  ? "Still running."
                  : o === "APPROVAL_EXPIRED"
                    ? "Stopped. The hold expired."
                    : "Stopped before the tool ran. Your agent gets an error instead of a result.",
    ms: d.latency.total || d.durationMs || undefined,
  })

  return steps
}

const NODE: Record<State, string> = {
  pass: "bg-surface ring-1 ring-hairline-strong text-ink",
  approved: "bg-signal text-signal-ink",
  held: "bg-held text-ink ring-4 ring-held/25",
  blocked: "bg-blocked text-white",
  failed: "bg-surface ring-2 ring-blocked text-blocked",
  skipped: "border border-dashed border-hairline-strong bg-surface",
  muted: "bg-surface-2 ring-1 ring-hairline text-muted-ink",
}

function Node({ state }: { state: State }) {
  const icon =
    state === "pass" || state === "approved" ? (
      <CheckIcon className="size-3" strokeWidth={2.5} />
    ) : state === "held" ? (
      <PauseIcon className="size-3" strokeWidth={2.5} />
    ) : state === "blocked" ? (
      <XIcon className="size-3" strokeWidth={2.75} />
    ) : state === "failed" ? (
      <span className="text-[11px] leading-none font-bold">!</span>
    ) : state === "muted" ? (
      <MinusIcon className="size-3" strokeWidth={2.5} />
    ) : null
  return (
    <span aria-hidden="true" className={cn("relative z-10 grid size-5 shrink-0 place-items-center rounded-full", NODE[state])}>
      {icon}
    </span>
  )
}

const STATE_WORD: Record<State, string> = {
  pass: "passed",
  approved: "approved",
  held: "held",
  blocked: "stopped here",
  failed: "failed",
  skipped: "didn’t run",
  muted: "no decision",
}

export function DecisionTrail({ steps }: { steps: Step[] }) {
  return (
    <ol className="relative flex flex-col">
      {steps.map((s, i) => {
        const last = i === steps.length - 1
        return (
          <li key={s.key} className="relative grid grid-cols-[1.25rem_minmax(0,1fr)_auto] gap-x-4 pb-5 last:pb-0">
            {/* the line to the next step */}
            {!last ? (
              <span
                aria-hidden="true"
                className={cn(
                  "absolute top-5 bottom-0 left-[calc(0.625rem-0.5px)] w-px",
                  steps[i + 1].state === "skipped" ? "border-l border-dashed border-hairline-strong" : "bg-hairline-strong"
                )}
              />
            ) : null}
            <Node state={s.state} />
            <div className="flex min-w-0 flex-col gap-0.5 pt-px">
              <p className={cn("type-small font-medium", s.state === "skipped" ? "text-muted-ink" : "text-ink")}>
                {s.title}
                <span className="sr-only">, {STATE_WORD[s.state]}</span>
              </p>
              <p className={cn("type-small text-muted-ink", (s.state === "blocked" || s.state === "held") && "text-ink")}>
                {s.detail}
              </p>
            </div>
            <span className="pt-px text-right type-small text-muted-ink tabular-nums">
              {s.ms ? formatDuration(s.ms) : ""}
            </span>
          </li>
        )
      })}
    </ol>
  )
}
