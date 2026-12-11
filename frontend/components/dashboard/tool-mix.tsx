import { RollingNumber } from "@/components/motion/rolling-number"
import type { ToolUse } from "@/lib/types"

/**
 * Ranked horizontal bars, largest first, one hue. Value at the tip; the bar is
 * square at its baseline and rounded at the data end.
 */
export function ToolMix({ data, limit = 8 }: { data: ToolUse[]; limit?: number }) {
  const rows = data.slice(0, limit)
  const max = Math.max(1, ...rows.map((r) => r.count))
  if (rows.length === 0) {
    return <p className="type-small text-muted-ink">No tool calls yet. They show up after your agent runs a tool.</p>
  }
  // Names are mono, so the longest one sets the column in ch. Capped so the
  // bars keep at least half the row on a phone.
  const nameCh = Math.min(24, Math.max(8, ...rows.map((r) => r.tool.length)))
  return (
    <ol className="flex flex-col gap-3.5" aria-label="Tool calls by tool">
      {rows.map((r, i) => (
        <li
          key={r.tool}
          className="hrow grid items-center gap-4 type-mono"
          style={{ gridTemplateColumns: `minmax(0, min(${nameCh}ch, 45%)) 1fr` }}
        >
          <span className="hname truncate type-mono text-ink" title={r.tool}>
            {r.tool}
          </span>
          <span className="flex min-w-0 items-center gap-2.5">
            <span
              aria-hidden="true"
              className="bar-x hbar h-1.5 rounded-r-[3px] bg-ink"
              style={{ width: `calc((100% - 3.5rem) * ${r.count / max})`, minWidth: 3, "--i": i } as React.CSSProperties}
            />
            <span className="hval type-mono text-muted-ink tabular-nums">
              <RollingNumber value={r.count} firstDuration={0.9} />
            </span>
          </span>
        </li>
      ))}
    </ol>
  )
}
