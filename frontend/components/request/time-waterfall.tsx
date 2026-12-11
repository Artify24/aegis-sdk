import { formatDuration, parseTime } from "@/lib/format"
import type { ExecutionDetail } from "@/lib/types"
import { cn } from "@/lib/utils"

interface Span {
  key: string
  label: string
  mono?: boolean
  start: number
  ms: number
}

/**
 * Where the run time went, as a trace: one row per stage, each bar placed at
 * the moment it started. One series in ink, values labelled on every row, so
 * it needs no legend and no hover.
 */
function spansOf(d: ExecutionDetail): { spans: Span[]; total: number } {
  const t0 = parseTime(d.createdAt)
  const spans: Span[] = []
  let at = 0
  const push = (key: string, label: string, ms: number) => {
    if (ms > 0) {
      spans.push({ key, label, start: at, ms })
      at += ms
    }
  }
  push("prompt", "Prompt check", d.latency.layer1)
  push("plan", "Planning", d.latency.planner)
  push("rules", "Rules", d.latency.layer2)
  d.toolCalls.forEach((tc, i) => {
    // a held or blocked call never ran, so it took no time
    if (!tc.durationMs || !/SUCCESS|COMPLETE|OK|FAIL|ERROR/i.test(tc.status)) return
    const started = tc.startedAt && t0 ? parseTime(tc.startedAt) - t0 : NaN
    const start = Number.isFinite(started) && started >= 0 ? started : at
    spans.push({ key: `tool-${i}`, label: tc.tool, mono: true, start, ms: tc.durationMs })
    at = Math.max(at, start + tc.durationMs)
  })
  const total = Math.max(d.latency.total || d.durationMs || 0, at, 1)
  if (spans.length > 0 && total - at >= 0.5) {
    spans.push({ key: "overhead", label: "Runtime / SDK", start: at, ms: total - at })
  }
  return { spans, total }
}

export function TimeWaterfall({ detail, className }: { detail: ExecutionDetail; className?: string }) {
  const { spans, total } = spansOf(detail)
  if (spans.length === 0) {
    return <p className="type-small text-muted-ink">No timing was recorded for this request.</p>
  }
  const pct = (v: number) => `${Math.min(100, Math.max(0, (v / total) * 100))}%`
  return (
    <div className={cn("flex flex-col gap-2.5", className)}>
      <ol className="flex flex-col gap-2.5" aria-label="Time spent by stage">
        {spans.map((s) => (
          <li key={s.key} className="grid grid-cols-[minmax(0,8.5rem)_minmax(0,1fr)_4.25rem] items-center gap-3">
            <span className={cn("truncate text-ink", s.mono ? "type-mono" : "type-small")}>{s.label}</span>
            <span aria-hidden="true" className="relative h-2 rounded-[2px] bg-surface-2">
              <span
                className="absolute inset-y-0 rounded-[2px] bg-ink"
                style={{ left: pct(s.start), width: `max(2px, ${pct(s.ms)})` }}
              />
            </span>
            <span className="text-right type-small text-muted-ink tabular-nums">{formatDuration(s.ms)}</span>
          </li>
        ))}
      </ol>
      <div className="grid grid-cols-[minmax(0,8.5rem)_minmax(0,1fr)_4.25rem] items-center gap-3 border-t border-hairline pt-2.5">
        <span className="type-small font-medium text-ink">Total</span>
        <span aria-hidden="true" className="h-2 rounded-[2px] bg-hairline" />
        <span className="text-right type-small font-medium text-ink tabular-nums">{formatDuration(total)}</span>
      </div>
    </div>
  )
}
