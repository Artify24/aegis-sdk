"use client"

import { AlertCircleIcon, CheckIcon, CopyIcon } from "lucide-react"
import { useState } from "react"

import { StatusChip } from "@/components/status-chip"
import { Button } from "@/components/ui/button"
import { useNow } from "@/hooks/use-now"
import { errorMessage } from "@/lib/api"
import { formatTimestamp, parseTime, timeAgo } from "@/lib/format"
import { outcomeMeta, riskLabel } from "@/lib/outcomes"
import type { ExecutionOutcome } from "@/lib/types"
import { cn } from "@/lib/utils"

/** Outcome chip (DESIGN.md mapping). An approved run reads "Approved" in lime. */
export function OutcomeChip({
  outcome,
  approvalStatus,
  long = false,
  className,
}: {
  outcome: ExecutionOutcome
  approvalStatus?: string | null
  long?: boolean
  className?: string
}) {
  const meta = outcomeMeta(outcome)
  if (outcome === "SUCCESS" && String(approvalStatus).toUpperCase() === "APPROVED") {
    return (
      <StatusChip tone="signal" className={className} title="Ran after a person approved it">
        Approved
      </StatusChip>
    )
  }
  return (
    <StatusChip tone={meta.tone} className={className} title={meta.label}>
      {long ? meta.label : meta.chip}
    </StatusChip>
  )
}

const RISK_STEP: Record<string, number> = { LOW: 1, MEDIUM: 2, HIGH: 3, CRITICAL: 4 }

/** Risk level as four steps plus a word; ink only, since risk is not an outcome. */
export function RiskMeter({ level, className, showLabel = true }: { level?: string | null; className?: string; showLabel?: boolean }) {
  const step = RISK_STEP[String(level || "LOW").toUpperCase()] ?? 1
  const label = riskLabel(level)
  return (
    <span className={cn("inline-flex items-center gap-2 text-body", className)} title={`${label} risk`}>
      <span aria-hidden="true" className="flex h-3 items-end gap-[2px]">
        {[1, 2, 3, 4].map((i) => (
          <span
            key={i}
            className={cn("w-[3px] rounded-[1px]", i <= step ? "bg-ink" : "bg-hairline-strong")}
            style={{ height: `${4 + (i - 1) * 2.6}px` }}
          />
        ))}
      </span>
      {showLabel ? <span className="type-small">{label}</span> : <span className="sr-only">{label} risk</span>}
    </span>
  )
}

/** Relative time in mono with the full timestamp on hover; ticks once a second. */
export function TimeAgo({ value, className }: { value: string | null | undefined; className?: string }) {
  const now = useNow()
  const ms = parseTime(value)
  if (!ms) return <span className={cn("type-mono text-muted-ink", className)}>—</span>
  return (
    <time
      dateTime={new Date(ms).toISOString()}
      title={formatTimestamp(ms)}
      className={cn("type-mono whitespace-nowrap text-muted-ink", className)}
      suppressHydrationWarning
    >
      {now === null ? formatTimestamp(ms) : timeAgo(ms, now)}
    </time>
  )
}

/** Inline failure with a retry; used inside cards so the rest of the page still works. */
export function ErrorState({
  error,
  onRetry,
  title = "Couldn’t load this",
  className,
}: {
  error: unknown
  onRetry?: () => void
  title?: string
  className?: string
}) {
  return (
    <div role="alert" className={cn("flex flex-col items-start gap-3 rounded-[12px] bg-surface-2 p-4", className)}>
      <p className="flex items-start gap-2 type-small text-ink">
        <AlertCircleIcon className="mt-px size-4 shrink-0 text-blocked" aria-hidden="true" />
        <span>
          <span className="font-medium">{title}.</span>{" "}
          <span className="text-muted-ink">{errorMessage(error)}</span>
        </span>
      </p>
      {onRetry ? (
        <Button variant="outline" size="sm" onClick={onRetry}>
          Try again
        </Button>
      ) : null}
    </div>
  )
}

/** Copy a value; the icon confirms for two seconds. */
export function CopyButton({
  value,
  label = "Copy",
  className,
  variant = "ghost",
  size = "icon-sm",
  children,
  autoFocus,
}: {
  value: string
  label?: string
  className?: string
  variant?: "ghost" | "outline" | "default" | "secondary"
  size?: "icon-sm" | "icon" | "sm" | "default"
  children?: React.ReactNode
  /** Take focus on mount, e.g. when a dialog swaps to show a new key. */
  autoFocus?: boolean
}) {
  const [copied, setCopied] = useState(false)
  return (
    <Button
      type="button"
      variant={variant}
      size={size}
      className={className}
      autoFocus={autoFocus}
      aria-label={children ? undefined : copied ? "Copied" : label}
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(value)
          setCopied(true)
          window.setTimeout(() => setCopied(false), 2000)
        } catch {
          // clipboard blocked: leave the value selectable instead
        }
      }}
    >
      {copied ? <CheckIcon aria-hidden="true" data-icon={children ? "inline-start" : undefined} /> : <CopyIcon aria-hidden="true" data-icon={children ? "inline-start" : undefined} />}
      {children ? (copied ? "Copied" : children) : null}
    </Button>
  )
}

/** Label and value on one row, for the facts list in a detail page’s aside. */
export function Fact({ label, children, mono = false }: { label: string; children: React.ReactNode; mono?: boolean }) {
  return (
    <div className="grid grid-cols-[6.5rem_minmax(0,1fr)] items-baseline gap-3 py-2">
      <dt className="type-small text-muted-ink">{label}</dt>
      <dd className={cn("min-w-0 break-words text-ink", mono ? "type-mono" : "type-small")}>{children}</dd>
    </div>
  )
}

/** Label and value pair for receipts and detail panels. */
export function Field({
  label,
  children,
  mono = false,
  className,
}: {
  label: string
  children: React.ReactNode
  mono?: boolean
  className?: string
}) {
  return (
    <div className={cn("flex min-w-0 flex-col gap-1", className)}>
      <dt className="type-small text-muted-ink">{label}</dt>
      <dd className={cn("min-w-0 break-words text-ink", mono ? "type-mono" : "type-body")}>{children}</dd>
    </div>
  )
}
