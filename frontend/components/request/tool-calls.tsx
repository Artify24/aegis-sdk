"use client"

import { ChevronDownIcon } from "lucide-react"
import { useId, useState } from "react"

import { CopyButton } from "@/components/app/bits"
import { StatusChip, type Tone } from "@/components/status-chip"
import { formatDuration, formatTimestamp } from "@/lib/format"
import type { ToolCallDetail } from "@/lib/types"
import { cn } from "@/lib/utils"

/** Arguments and results arrive as strings; show JSON indented when it is JSON. */
export function pretty(text: string) {
  const t = text.trim()
  if (!t || !/^[[{]/.test(t)) return t
  try {
    return JSON.stringify(JSON.parse(t), null, 2)
  } catch {
    return t
  }
}

function callTone(tc: ToolCallDetail): { tone: Tone; label: string } {
  const s = tc.status.toUpperCase()
  if (String(tc.approvalStatus).toUpperCase() === "APPROVED" && /SUCCESS|COMPLETE|OK/.test(s))
    return { tone: "signal", label: "Approved" }
  if (/SUCCESS|COMPLETE|OK/.test(s)) return { tone: "neutral", label: "Ran" }
  if (/PEND|PARK|APPROV|HELD|WAIT/.test(s)) return { tone: "held", label: "Held" }
  if (/BLOCK|DENI|REJECT/.test(s)) return { tone: "blocked", label: "Blocked" }
  if (/FAIL|ERROR/.test(s)) return { tone: "failed", label: "Failed" }
  return { tone: "muted", label: s.charAt(0) + s.slice(1).toLowerCase() }
}

/**
 * A labelled, copyable block. Code (arguments, results, errors) is mono;
 * `prose` is for what people wrote, such as a prompt or an answer.
 */
export function CodeBlock({
  label,
  value,
  tone,
  prose = false,
  empty = "Empty",
}: {
  label: string
  value: string
  tone?: "error"
  prose?: boolean
  empty?: string
}) {
  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      <div className="flex items-center justify-between gap-2">
        <p className="type-small text-muted-ink">{label}</p>
        {value ? <CopyButton value={value} label={`Copy ${label.toLowerCase()}`} className="-my-1" /> : null}
      </div>
      {value ? (
        <pre
          className={cn(
            "max-h-72 overflow-auto rounded-[10px] bg-surface-2 p-3 break-words whitespace-pre-wrap ring-1 ring-hairline",
            prose ? "font-sans type-body" : "type-mono",
            tone === "error" ? "text-blocked-ink" : "text-ink"
          )}
        >
          {value}
        </pre>
      ) : (
        <p className="rounded-[10px] border border-dashed border-hairline-strong p-3 type-small text-muted-ink">{empty}</p>
      )}
    </div>
  )
}

function CallRow({ tc, defaultOpen }: { tc: ToolCallDetail; defaultOpen: boolean }) {
  const [open, setOpen] = useState(defaultOpen)
  const panel = useId()
  const { tone, label } = callTone(tc)
  return (
    <li className="flex flex-col">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={panel}
        onClick={() => setOpen((v) => !v)}
        className="grid w-full grid-cols-[minmax(0,1fr)_auto_auto_1rem] items-center gap-3 rounded-[10px] px-3 py-3 text-left hover:bg-surface-2"
      >
        <span className="flex min-w-0 flex-col">
          <span className="truncate type-mono text-ink">{tc.tool}</span>
          {tc.startedAt ? (
            <span className="type-mono text-muted-ink">{formatTimestamp(tc.startedAt).split(", ").pop()}</span>
          ) : null}
        </span>
        <StatusChip tone={tone}>{label}</StatusChip>
        <span className="w-14 text-right type-small text-muted-ink tabular-nums">
          {tc.durationMs && tone !== "held" && tone !== "blocked" ? formatDuration(tc.durationMs) : ""}
        </span>
        <ChevronDownIcon
          aria-hidden="true"
          className={cn("size-4 text-muted-ink transition-transform duration-200", open && "rotate-180")}
        />
      </button>
      {open ? (
        <div id={panel} className="grid gap-4 px-3 pt-1 pb-4 lg:grid-cols-2">
          <CodeBlock label="Arguments" value={pretty(tc.input)} empty="No arguments." />
          {tc.error ? (
            <CodeBlock label="Error" value={tc.error} tone="error" />
          ) : (
            <CodeBlock
              label="Result"
              value={pretty(tc.output)}
              empty={
                tone === "held"
                  ? "No result yet. The call runs after a person approves it."
                  : tone === "blocked"
                    ? "No result. Aegis stopped the call before it ran."
                    : "The tool returned nothing."
              }
            />
          )}
          {tc.approvalId ? (
            <p className="type-small text-muted-ink lg:col-span-2">
              {String(tc.approvalStatus).toUpperCase() === "APPROVED"
                ? `Approved by ${tc.approvedBy || "a person"}${tc.approvedAt ? ` at ${formatTimestamp(tc.approvedAt)}` : ""}. The SDK checked the signed receipt before running it.`
                : `Approval ${String(tc.approvalStatus || "pending").toLowerCase()}.`}
            </p>
          ) : null}
        </div>
      ) : null}
    </li>
  )
}

/** Each tool call the agent made, newest last. The first one opens by itself. */
export function ToolCalls({ calls }: { calls: ToolCallDetail[] }) {
  if (calls.length === 0) {
    return <p className="type-small text-muted-ink">This request didn’t call any tools.</p>
  }
  return (
    <ul className="-mx-3 flex flex-col divide-y divide-hairline">
      {calls.map((tc, i) => (
        <CallRow key={tc.id || `${tc.tool}-${i}`} tc={tc} defaultOpen={i === 0} />
      ))}
    </ul>
  )
}
