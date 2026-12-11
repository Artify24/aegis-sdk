"use client"

import Link from "next/link"
import { ChevronLeftIcon } from "lucide-react"

import { usePermissions } from "@/components/app/auth-provider"
import { CopyButton, ErrorState, Fact, OutcomeChip, RiskMeter } from "@/components/app/bits"
import { Receipt } from "@/components/app/receipt"
import { buildTrail, DecisionTrail } from "@/components/request/decision-trail"
import { CodeBlock, pretty } from "@/components/request/tool-calls"
import { ToolCalls } from "@/components/request/tool-calls"
import { TimeWaterfall } from "@/components/request/time-waterfall"
import { StatusChip } from "@/components/status-chip"
import { Button } from "@/components/ui/button"
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Skeleton } from "@/components/ui/skeleton"
import { useNow } from "@/hooks/use-now"
import { ApiError } from "@/lib/api"
import { APPROVAL_KIND_META, APPROVAL_STATUS_META, kindOf, secondsLeft, type ApprovalRecord } from "@/lib/approvals"
import { formatCount, formatCountdown, formatDuration, formatTimestamp, sentence } from "@/lib/format"
import { riskLabel } from "@/lib/outcomes"
import { useApprovals, useExecution, useProjects } from "@/lib/queries"
import type { ExecutionDetail } from "@/lib/types"
import { cn } from "@/lib/utils"

function Card({
  title,
  description,
  aside,
  children,
  className,
}: {
  title: string
  description?: string
  aside?: React.ReactNode
  children: React.ReactNode
  className?: string
}) {
  return (
    <section aria-label={title} className={cn("card-live flex min-w-0 flex-col gap-5 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-6", className)}>
      <div className="flex items-start justify-between gap-4">
        <div className="flex min-w-0 flex-col gap-1">
          <h2 className="type-title text-ink">{title}</h2>
          {description ? <p className="type-small text-muted-ink">{description}</p> : null}
        </div>
        {aside}
      </div>
      {children}
    </section>
  )
}

/** One plain sentence: what happened and, when it stopped, why. */
function verdict(d: ExecutionDetail, approval?: ApprovalRecord) {
  const who = approval?.decided_by_email || "a person"
  switch (d.outcome) {
    case "SUCCESS":
      return String(d.approvalStatus).toUpperCase() === "APPROVED" ? `Ran after ${who} approved it.` : "Passed every check and ran."
    case "APPROVAL_REQUIRED":
      return `Held for a person. ${sentence(approval?.reason || d.layer2.failureReason) || "A rule asks for approval before this call runs."}`
    case "POLICY_VIOLATION":
      return `Blocked by a rule. ${sentence(d.layer2.failureReason || d.layer2.violations[0])}`.trim()
    case "SECURITY_BLOCK":
      return `Blocked by a security check. ${sentence(d.layer1.reason || d.layer2.failureReason)}`.trim()
    case "APPROVAL_DENIED":
      return `Denied by ${who}.${approval?.decision_reason ? ` "${approval.decision_reason}"` : ""}`
    case "APPROVAL_EXPIRED":
      return "Held for a person, but nobody decided before the hold expired."
    case "KILLED":
      return "Stopped by the kill switch."
    case "CANCELLED":
      return "Cancelled before it finished."
    case "FAILED":
      return `Failed with an error. ${sentence(d.errorMessage)}`.trim()
    default:
      return "Still running."
  }
}

const GOVERNANCE_LABELS: Record<string, string> = {
  request_validation: "Request check",
  least_privilege: "Least privilege",
  policy_compliance: "Rules followed",
  tool_authorization: "Tool access",
  runtime_integrity: "Runtime integrity",
}

function WaitingBanner({ approval }: { approval: ApprovalRecord }) {
  const now = useNow()
  const perms = usePermissions()
  const left = now === null ? approval.ttl_remaining_seconds : secondsLeft(approval, now)
  const kind = APPROVAL_KIND_META[kindOf(approval)]
  const canDecide = kind.adminOnly ? perms.canDecideSecurityOverride : perms.canDecideApprovals
  return (
    <div
      role="status"
      data-testid="parked-execution-banner"
      className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3 rounded-[16px] bg-held-tint px-5 py-4 ring-1 ring-held/40"
    >
      <div className="flex min-w-0 items-start gap-3">
        <span aria-hidden="true" className="mt-1.5 size-2 shrink-0 rounded-full bg-held ring-4 ring-held/25" />
        <p className="type-small text-ink">
          <span className="font-medium">{kind.label} waiting for a person.</span>{" "}
          <span className="text-held-ink">
            {left > 0 ? `${formatCountdown(left)} left to decide.` : "The hold has run out of time."}
          </span>
        </p>
      </div>
      {canDecide && left > 0 ? (
        <Button
          size="sm"
          nativeButton={false}
          render={<Link href={`/dashboard/approvals?focus=${encodeURIComponent(approval.approval_id)}`} />}
        >
          Review this call
        </Button>
      ) : (
        <p className="type-small text-muted-ink">
          {kind.adminOnly ? "Only an admin can decide a security override." : "An admin or approver decides held calls."}
        </p>
      )}
    </div>
  )
}

function ApprovalNote({ a }: { a: ApprovalRecord }) {
  const meta = APPROVAL_STATUS_META[a.status]
  return (
    <section aria-label="Approval" className="card-live flex flex-col gap-3 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-6">
      <div className="flex items-center justify-between gap-3">
        <h2 className="type-title text-ink">Approval</h2>
        <StatusChip tone={meta.tone}>{meta.chip}</StatusChip>
      </div>
      <p className="type-small text-muted-ink">
        {a.status === "DENIED"
          ? `Denied by ${a.decided_by_email || "a person"}${a.decided_at ? ` on ${formatTimestamp(a.decided_at)}` : ""}.`
          : a.status === "EXPIRED"
            ? "Nobody decided before the hold expired. The call never ran."
            : a.status === "CANCELLED"
              ? "The hold was cancelled before anyone decided."
              : a.reason}
      </p>
      {a.decision_reason ? (
        <blockquote className="border-l-2 border-hairline-strong pl-3 type-small text-ink">{a.decision_reason}</blockquote>
      ) : null}
    </section>
  )
}

export function RequestDetailScreen({ id, projectId }: { id: string; projectId?: string }) {
  const q = useExecution(id, projectId)
  const approvals = useApprovals({ executionId: id, status: "ALL", limit: 20 })
  const projects = useProjects()

  if (q.isPending) {
    return (
      <div className="flex flex-col gap-4 pt-6" aria-busy="true">
        <Skeleton className="h-4 w-24 rounded-full" />
        <Skeleton className="h-9 w-2/3 rounded-[10px]" />
        <Skeleton className="h-5 w-1/2 rounded-full" />
        <div className="mt-6 grid gap-4 lg:grid-cols-12">
          <Skeleton className="h-[420px] rounded-[16px] lg:col-span-8" />
          <Skeleton className="h-[420px] rounded-[16px] lg:col-span-4" />
        </div>
      </div>
    )
  }

  if (q.error) {
    const missing = q.error instanceof ApiError && q.error.status === 404
    return (
      <div className="pt-6">
        <BackLink />
        {missing ? (
          <Empty className="mt-6 border border-hairline bg-surface">
            <EmptyHeader>
              <EmptyTitle className="type-title">This request isn’t here</EmptyTitle>
              <EmptyDescription>It may belong to another workspace, or the link is wrong.</EmptyDescription>
            </EmptyHeader>
            <EmptyContent>
              <Button variant="outline" nativeButton={false} render={<Link href="/dashboard/requests" />}>
                Open all requests
              </Button>
            </EmptyContent>
          </Empty>
        ) : (
          <ErrorState className="mt-6" error={q.error} onRetry={() => void q.refetch()} title="Couldn’t load this request" />
        )}
      </div>
    )
  }

  const d = q.data
  const list = [...(approvals.data?.data ?? [])].sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))
  const pending = list.find((a) => a.status === "PENDING")
  const latest = list[0]
  const receipts = list.filter((a) => a.status === "APPROVED" && a.receipt)
  const notes = list.filter((a) => a.status !== "PENDING" && !(a.status === "APPROVED" && a.receipt))
  const project = (projects.data ?? []).find((p) => p.id === d.projectId)
  const title = (d.prompt || d.summary || "Agent request").split("\n")[0]
  const breakdown = Object.entries(d.governanceBreakdown)

  return (
    <>
      <header className="flex flex-col gap-4 pt-4 pb-6 sm:pt-6 sm:pb-8">
        <BackLink />
        <div className="flex flex-wrap items-center gap-3">
          <OutcomeChip outcome={d.outcome} approvalStatus={d.approvalStatus} long />
          <RiskMeter level={d.riskLevel} />
        </div>
        <h1 className="line-clamp-3 max-w-[48ch] type-display-md text-ink">{title}</h1>
        <p className="max-w-[72ch] type-body text-muted-ink">{verdict(d, latest)}</p>
      </header>

      {pending ? (
        <div className="mb-4">
          <WaitingBanner approval={pending} />
        </div>
      ) : null}

      <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-12">
        <div className="flex min-w-0 flex-col gap-4 lg:col-span-8">
          <Card title="How Aegis decided" description="Each check this request went through, in order.">
            <DecisionTrail steps={buildTrail(d, latest)} />
          </Card>

          <Card title="Prompt and answer">
            <div className="grid gap-4">
              <CodeBlock label="Prompt" value={d.prompt || d.summary} prose />
              {d.errorMessage ? (
                <CodeBlock label={d.errorType ? `Error, ${d.errorType}` : "Error"} value={d.errorMessage} tone="error" />
              ) : d.response ? (
                <CodeBlock label="Answer" value={pretty(d.response)} prose={!/^[[{]/.test(d.response.trim())} />
              ) : (
                <p className="type-small text-muted-ink">
                  {d.outcome === "APPROVAL_REQUIRED" ? "No answer yet. The run continues after the decision." : "No answer was returned."}
                </p>
              )}
            </div>
          </Card>

          <Card
            title="Tool calls"
            description={
              d.toolCalls.length
                ? "What the agent asked each tool to do, and what came back."
                : undefined
            }
          >
            <ToolCalls calls={d.toolCalls} />
          </Card>

          <Card title="Where the time went" description="Each stage, placed where it started in the run.">
            <TimeWaterfall detail={d} />
          </Card>
        </div>

        <aside className="flex min-w-0 flex-col gap-4 lg:col-span-4" aria-label="Request facts">
          {receipts.map((a) => (
            <Receipt key={a.approval_id} receipt={a.receipt!} />
          ))}
          {notes.map((a) => (
            <ApprovalNote key={a.approval_id} a={a} />
          ))}

          <section aria-label="Details" className="card-live flex flex-col gap-2 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-6">
            <h2 className="type-title text-ink">Details</h2>
            <dl className="flex flex-col divide-y divide-hairline">
              <Fact label="Request ID" mono>
                <span className="flex items-center gap-1">
                  <span className="truncate">{d.id}</span>
                  <CopyButton value={d.id} label="Copy request ID" className="-my-1 shrink-0" />
                </span>
              </Fact>
              <Fact label="Project">
                {project ? (
                  <Link
                    href={`/dashboard/projects/${encodeURIComponent(project.id)}`}
                    className="font-medium underline decoration-hairline-strong underline-offset-4 hover:decoration-ink"
                  >
                    {project.name}
                  </Link>
                ) : (
                  <span className="type-mono">{d.projectId || "Unknown"}</span>
                )}
              </Fact>
              <Fact label="Started" mono>
                {formatTimestamp(d.createdAt)}
              </Fact>
              <Fact label="Run time">{formatDuration(d.durationMs || d.latency.total)}</Fact>
              <Fact label="Model">
                {d.planner.model}
                {d.planner.provider && d.planner.provider !== "unknown" ? (
                  <span className="text-muted-ink">, {d.planner.provider}</span>
                ) : null}
              </Fact>
              <Fact label="Tokens">
                {d.tokens
                  ? `${formatCount(d.tokensPrompt)} in, ${formatCount(d.tokensCompletion)} out`
                  : "None used"}
              </Fact>
              <Fact label="Risk">
                {riskLabel(d.riskLevel)}
                {d.layer1.riskScore !== null ? <span className="text-muted-ink">, score {d.layer1.riskScore.toFixed(2)}</span> : null}
              </Fact>
              <Fact label="Framework">{d.framework}</Fact>
              <Fact label="Prompt check" mono>
                {d.layer1.guardModel}
              </Fact>
            </dl>
          </section>

          {breakdown.length ? (
            <section aria-label="Governance score" className="card-live flex flex-col gap-4 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-6">
              <div className="flex items-baseline justify-between gap-3">
                <h2 className="type-title text-ink">Governance score</h2>
                <p className="type-small text-muted-ink">
                  <span className="type-title text-ink tabular-nums">{d.governance}</span> of 100
                </p>
              </div>
              <ul className="flex flex-col gap-2.5">
                {breakdown.map(([k, v], i) => (
                  <li key={k} className="hrow grid grid-cols-[minmax(0,8rem)_1fr_2rem] items-center gap-3">
                    <span className="hname truncate type-small text-ink">{GOVERNANCE_LABELS[k] ?? k.replace(/_/g, " ")}</span>
                    <span aria-hidden="true" className="h-1.5 rounded-[2px] bg-surface-2">
                      <span
                        className="bar-x hbar block h-full rounded-r-[2px] bg-ink"
                        style={{ width: `${Math.min(100, (v / 20) * 100)}%`, "--i": i } as React.CSSProperties}
                      />
                    </span>
                    <span className="hval text-right type-small text-muted-ink tabular-nums">{v}</span>
                  </li>
                ))}
              </ul>
              {d.governanceWarnings.length ? (
                <ul className="flex flex-col gap-1 border-t border-hairline pt-3">
                  {d.governanceWarnings.map((w) => (
                    <li key={w} className="type-small text-ink">
                      {w}
                    </li>
                  ))}
                </ul>
              ) : null}
            </section>
          ) : null}
        </aside>
      </div>
    </>
  )
}

function BackLink() {
  return (
    <Link
      href="/dashboard/requests"
      className="inline-flex w-fit items-center gap-1 rounded-[8px] type-small text-muted-ink hover:text-ink"
    >
      <ChevronLeftIcon aria-hidden="true" className="size-4" />
      Requests
    </Link>
  )
}
