"use client"

import Link from "next/link"
import { useRef, useState } from "react"

import { usePermissions } from "@/components/app/auth-provider"
import { CopyButton, Field, RiskMeter, TimeAgo } from "@/components/app/bits"
import { Receipt } from "@/components/app/receipt"
import { CodeBlock } from "@/components/request/tool-calls"
import { StatusChip } from "@/components/status-chip"
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Spinner } from "@/components/ui/spinner"
import { Textarea } from "@/components/ui/textarea"
import { toast } from "@/components/ui/toast"
import { useNow } from "@/hooks/use-now"
import {
  APPROVAL_KIND_META,
  APPROVAL_STATUS_META,
  type ApprovalDecisionType,
  type ApprovalRecord,
  approvalErrorMessage,
  generateIdempotencyKey,
  kindOf,
  secondsLeft,
} from "@/lib/approvals"
import { formatCountdown, formatTimestamp, sentence } from "@/lib/format"
import { isHighRisk, riskLabel } from "@/lib/outcomes"
import { useApprovalActions } from "@/lib/queries"
import { cn } from "@/lib/utils"

const CONTROL = "border-hairline-strong bg-surface dark:bg-surface"

/**
 * One held call, everything needed to decide it, and the decision itself.
 * Approving a high-risk call asks once more; a security override also needs an
 * acknowledgement, because it lets a flagged prompt through. A reason is
 * optional, as it is on the server.
 */
export function DecisionPanel({
  approval,
  projectName,
  onDecided,
  onNext,
}: {
  approval: ApprovalRecord
  projectName?: string
  /** Called with the saved record after an approve, deny or cancel. */
  onDecided?: (record: ApprovalRecord) => void
  /** Opens the next call still waiting, offered once this one is settled. */
  onNext?: () => void
}) {
  const perms = usePermissions()
  const now = useNow()
  const { decide, cancel } = useApprovalActions()
  const kind = kindOf(approval)
  const meta = APPROVAL_KIND_META[kind]
  const status = APPROVAL_STATUS_META[approval.status]
  const override = kind === "SECURITY_OVERRIDE"
  const left = now === null ? approval.ttl_remaining_seconds : secondsLeft(approval, now)
  const open = approval.status === "PENDING" && left > 0
  const canDecide = override ? perms.canDecideSecurityOverride : perms.canDecideApprovals
  const highRisk = isHighRisk(approval.risk_level)
  const subject = approval.tool_name || "Flagged prompt"
  const reason = sentence(approval.reason)
  // the reason is often the rule’s own name; list only rules that add something
  const plain = (s: string) => s.trim().replace(/[.!]+$/, "").toLowerCase()
  const rules = approval.policy_rules.filter((r) => plain(r) !== plain(approval.reason ?? ""))
  const reasonIsRule = rules.length < approval.policy_rules.length
  // a security override holds a prompt, which people wrote: show it as prose
  const rawPrompt =
    approval.tool_name && approval.tool_name !== "AEGIS_PROMPT_GATE"
      ? undefined
      : approval.args_preview?.prompt
  const prompt = typeof rawPrompt === "string" ? rawPrompt : null
  // the run’s summary is often the prompt itself; say it once
  const summary =
    approval.execution_summary && !(prompt !== null && plain(prompt) === plain(approval.execution_summary))
      ? approval.execution_summary
      : ""

  const [note, setNote] = useState("")
  const [ack, setAck] = useState(false)
  const [overrideReason, setOverrideReason] = useState("")
  const [confirming, setConfirming] = useState(false)
  const [cancelling, setCancelling] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // One key per approval and decision, reused on retry, so a double click or a
  // flaky network never records the decision twice.
  const idem = useRef<{ tag: string; key: string } | null>(null)
  const keyFor = (decision: ApprovalDecisionType) => {
    const tag = `${approval.approval_id}:${decision}`
    if (idem.current?.tag !== tag) idem.current = { tag, key: generateIdempotencyKey() }
    return idem.current.key
  }

  const busy = decide.isPending || cancel.isPending

  const submit = (decision: ApprovalDecisionType) => {
    setError(null)
    decide.mutate(
      {
        approvalId: approval.approval_id,
        decision,
        reason: note,
        overrideAcknowledged: override && decision === "APPROVE" ? ack : false,
        overrideReason: override && decision === "APPROVE" ? overrideReason : undefined,
        idempotencyKey: keyFor(decision),
      },
      {
        onSuccess: (record) => {
          idem.current = null
          setConfirming(false)
          onDecided?.(record)
          toast.add({
            type: "success",
            ...(override
              ? decision === "APPROVE"
                ? {
                    title: "Prompt let through",
                    description: "The agent gets the prompt as written. Your name and reason are on the receipt.",
                  }
                : { title: "Prompt kept blocked", description: "The agent gets an error instead of an answer." }
              : decision === "APPROVE"
                ? { title: `Approved ${subject}`, description: "The agent runs it now. The signed receipt is on this page." }
                : { title: `Denied ${subject}`, description: "The agent gets an error instead of a result." }),
          })
        },
        onError: (err) => {
          setConfirming(false)
          setError(approvalErrorMessage(err).message)
        },
      }
    )
  }

  const approve = () => {
    if (override && !ack) {
      setError("To override a security block, tick the box first.")
      return
    }
    if (highRisk || override) setConfirming(true)
    else submit("APPROVE")
  }

  return (
    <article
      aria-labelledby="decision-title"
      data-testid="decision-panel"
      data-approval-id={approval.approval_id}
      data-status={approval.status}
      className={cn(
        // its sections settle in one after another each time another call is picked
        "card-live panel-swap @container flex min-w-0 flex-col gap-6 rounded-[20px] bg-surface p-5 ring-1 ring-hairline sm:p-7",
        open && "ring-held/50"
      )}
    >
      <header className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="type-small text-muted-ink">
            {meta.label}
            {projectName ? `, ${projectName}` : ""}
          </p>
          <div className="flex items-center gap-3">
            {open ? (
              <span
                data-testid={`approval-countdown-${approval.approval_id}`}
                className={cn(
                  "type-small font-medium tabular-nums",
                  left < 60 ? "text-blocked-ink" : "text-held-ink"
                )}
              >
                {formatCountdown(left)} left
              </span>
            ) : null}
            <StatusChip
              data-testid={`approval-status-${approval.approval_id}`}
              tone={approval.status === "PENDING" && !open ? "muted" : status.tone}
            >
              {approval.status === "PENDING" && !open ? "Out of time" : status.chip}
            </StatusChip>
          </div>
        </div>
        <h2
          id="decision-title"
          className={cn(
            "text-[1.35rem] leading-tight break-words text-ink",
            approval.tool_name ? "type-mono" : "font-medium tracking-[-0.01em]"
          )}
        >
          {subject}
        </h2>
        {summary || open ? (
          <p className="max-w-[60ch] type-body text-muted-ink">
            {summary ? sentence(summary) : ""}
            {summary && open ? " " : ""}
            {open ? meta.ask : ""}
          </p>
        ) : null}
      </header>

      {/* amber only while someone is waiting; afterwards it is just the record */}
      <section
        aria-label="Why it was held"
        className={cn(
          "flex flex-col gap-2 rounded-[12px] p-4 ring-1",
          open ? "bg-held-tint/60 ring-held/30" : "bg-surface-2 ring-hairline"
        )}
      >
        <p className="type-small font-medium text-ink">Why Aegis held it</p>
        <p className="type-small text-ink">
          {reasonIsRule ? <span className="text-muted-ink">Your rule: </span> : null}
          {reason || "A rule asks for a person before this runs."}
        </p>
        {rules.length ? (
          <ul className="flex flex-col gap-1">
            {rules.map((r) => (
              <li key={r} className="flex items-start gap-2 type-small text-muted-ink">
                <span aria-hidden="true" className="mt-[0.55em] size-1 shrink-0 rounded-full bg-muted-ink" />
                Rule: {r}
              </li>
            ))}
          </ul>
        ) : null}
      </section>

      {prompt !== null ? (
        <CodeBlock label="The flagged prompt" value={prompt} prose />
      ) : (
        <CodeBlock
          label={
            open
              ? "What it will run with"
              : approval.status === "APPROVED"
                ? "Approved arguments"
                : "Requested arguments"
          }
          value={JSON.stringify(approval.args_preview ?? {}, null, 2)}
        />
      )}

      <dl className="grid grid-cols-2 gap-x-6 gap-y-4 @2xl:grid-cols-4">
        <Field label="Risk">
          <RiskMeter level={approval.risk_level} />
          {typeof approval.risk_score === "number" ? (
            <span className="ml-2 type-small text-muted-ink tabular-nums">score {approval.risk_score.toFixed(2)}</span>
          ) : null}
        </Field>
        <Field label="Asked">
          <TimeAgo value={approval.created_at} className="text-ink" />
        </Field>
        <Field label="Request">
          <Link
            href={`/dashboard/requests/${encodeURIComponent(approval.execution_id)}?project=${encodeURIComponent(approval.project_id)}`}
            className="font-medium underline decoration-hairline-strong underline-offset-4 hover:decoration-ink"
          >
            Open the request
          </Link>
        </Field>
        <Field label="Arguments hash" mono>
          <span className="flex min-w-0 items-center gap-1">
            <span className="truncate" title={approval.args_hash}>
              {approval.args_hash}
            </span>
            <CopyButton value={approval.args_hash} label="Copy arguments hash" className="-my-1 shrink-0" />
          </span>
        </Field>
      </dl>

      {open ? (
        canDecide ? (
          <form
            className="flex flex-col gap-4 border-t border-hairline pt-6"
            onSubmit={(e) => {
              e.preventDefault()
              approve()
            }}
          >
            {override ? (
              <div className="flex flex-col gap-3 rounded-[12px] bg-blocked-tint/50 p-4 ring-1 ring-blocked/25">
                <label className="flex items-start gap-3 type-small text-ink">
                  <Checkbox
                    checked={ack}
                    onCheckedChange={(v) => setAck(Boolean(v))}
                    data-testid={`card-override-ack-${approval.approval_id}`}
                    className="mt-0.5"
                  />
                  <span>
                    I understand this lets a prompt through that a security check stopped, and that my name goes on the
                    receipt.
                  </span>
                </label>
                <label className="flex flex-col gap-1.5">
                  <span className="type-small font-medium text-ink">Why it is safe to let through</span>
                  <Textarea
                    value={overrideReason}
                    onChange={(e) => setOverrideReason(e.target.value)}
                    rows={2}
                    maxLength={500}
                    className={CONTROL}
                    placeholder="For example: a security test we run every week"
                  />
                </label>
              </div>
            ) : null}

            <label className="flex flex-col gap-1.5">
              <span className="type-small font-medium text-ink">
                Note <span className="font-normal text-muted-ink">(optional, saved with the decision)</span>
              </span>
              <Textarea
                value={note}
                onChange={(e) => setNote(e.target.value)}
                rows={2}
                maxLength={500}
                className={CONTROL}
                placeholder={override ? "Anything the next reviewer should know" : "For example: checked the order with finance"}
              />
            </label>

            {error ? (
              <p role="alert" className="rounded-[10px] bg-blocked-tint px-3 py-2 type-small text-blocked-ink">
                {error}
              </p>
            ) : null}

            <div className="flex flex-wrap items-center gap-2">
              <Button
                type="submit"
                size="lg"
                disabled={busy}
                data-testid={`approve-btn-${approval.approval_id}`}
              >
                {decide.isPending && decide.variables?.decision === "APPROVE" ? <Spinner data-icon="inline-start" /> : null}
                {override ? "Override the block" : "Approve call"}
              </Button>
              <Button
                type="button"
                variant="outline"
                size="lg"
                disabled={busy}
                onClick={() => submit("DENY")}
                data-testid={`deny-btn-${approval.approval_id}`}
              >
                {decide.isPending && decide.variables?.decision === "DENY" ? <Spinner data-icon="inline-start" /> : null}
                {override ? "Keep it blocked" : "Deny call"}
              </Button>
              {perms.canEdit ? (
                <Button
                  type="button"
                  variant="ghost"
                  size="lg"
                  disabled={busy}
                  className="sm:ml-auto"
                  onClick={() => setCancelling(true)}
                >
                  Cancel the hold
                </Button>
              ) : null}
            </div>
          </form>
        ) : (
          // can’t decide, but anyone who can edit may cancel a hold (the server allows it)
          <div className="flex flex-col items-start gap-3 border-t border-hairline pt-5">
            <p
              data-testid={`admin-required-hint-${approval.approval_id}`}
              className="type-small text-muted-ink"
            >
              {override
                ? "Only an admin can decide a security override."
                : perms.canEdit
                  ? "An admin or approver decides held calls."
                  : "Your role can see held calls. An admin or approver decides them."}
              {perms.canEdit ? " If the agent run was abandoned, you can cancel the hold." : ""}
            </p>
            {error ? (
              <p role="alert" className="rounded-[10px] bg-blocked-tint px-3 py-2 type-small text-blocked-ink">
                {error}
              </p>
            ) : null}
            {perms.canEdit ? (
              <Button variant="outline" disabled={busy} onClick={() => setCancelling(true)}>
                Cancel the hold
              </Button>
            ) : null}
          </div>
        )
      ) : (
        <Outcome approval={approval} onNext={onNext} />
      )}

      <AlertDialog open={confirming} onOpenChange={(o) => !busy && setConfirming(o)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{override ? "Override this security block?" : `Approve ${subject}?`}</AlertDialogTitle>
            <AlertDialogDescription>
              {override
                ? "The prompt goes to your agent as written. The receipt records your name and your reason."
                : `This call is ${riskLabel(approval.risk_level).toLowerCase()} risk. It runs as soon as you approve, with the arguments shown.`}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={busy}>Keep reviewing</AlertDialogCancel>
            <Button onClick={() => submit("APPROVE")} disabled={busy}>
              {busy ? <Spinner data-icon="inline-start" /> : null}
              {override ? "Override the block" : "Approve call"}
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <AlertDialog open={cancelling} onOpenChange={(o) => !busy && setCancelling(o)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Cancel this hold?</AlertDialogTitle>
            <AlertDialogDescription>
              Nobody will be able to approve it, and the call never runs. Use this when the agent run was abandoned.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={busy}>Keep the hold</AlertDialogCancel>
            <Button
              variant="destructive"
              disabled={busy}
              onClick={() =>
                cancel.mutate(
                  { approvalId: approval.approval_id, reason: note },
                  {
                    onSuccess: (record) => {
                      setCancelling(false)
                      onDecided?.(record)
                      toast.add({ type: "success", title: "Hold cancelled", description: `${subject} will not run.` })
                    },
                    onError: (err) => {
                      setCancelling(false)
                      setError(approvalErrorMessage(err).message)
                    },
                  }
                )
              }
            >
              {cancel.isPending ? <Spinner data-icon="inline-start" /> : null}
              Cancel the hold
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </article>
  )
}

/** What was decided, by whom, and the signed receipt when it was approved. */
function Outcome({ approval, onNext }: { approval: ApprovalRecord; onNext?: () => void }) {
  const who = approval.decided_by_email || approval.decided_by || "a person"
  // the receipt below carries the exact time, so the sentence doesn’t repeat it
  const when = approval.decided_at && !approval.receipt ? formatTimestamp(approval.decided_at) : null
  return (
    <div className="flex flex-col gap-4 border-t border-hairline pt-6">
      <p className="type-body text-ink">
        {approval.status === "APPROVED"
          ? `Approved by ${who}${when ? ` on ${when}` : ""}.`
          : approval.status === "DENIED"
            ? `Denied by ${who}${when ? ` on ${when}` : ""}.`
            : approval.status === "EXPIRED"
              ? "Nobody decided before the hold expired. The call never ran."
              : approval.status === "CANCELLED"
                ? "The hold was cancelled. The call never ran."
                : "The hold ran out of time. Aegis closes it in a moment."}
      </p>
      {approval.decision_reason ? (
        <blockquote className="border-l-2 border-hairline-strong pl-3 type-small text-ink">{approval.decision_reason}</blockquote>
      ) : null}
      {approval.override_reason ? (
        <p className="type-small text-muted-ink">Override reason: {approval.override_reason}</p>
      ) : null}
      {approval.receipt ? <Receipt receipt={approval.receipt} className="ring-1 ring-hairline" /> : null}
      {onNext ? (
        <Button variant="outline" size="lg" className="w-fit" onClick={onNext}>
          Review the next held call
        </Button>
      ) : null}
    </div>
  )
}
