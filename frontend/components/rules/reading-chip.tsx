import { StatusChip, type Tone } from "@/components/status-chip"
import type { RuleAction } from "@/lib/rule-reading"

const CHIP: Record<RuleAction, { tone: Tone; label: string }> = {
  block: { tone: "blocked", label: "Blocks" },
  hold: { tone: "held", label: "Needs a person" },
  unclear: { tone: "muted", label: "Unclear" },
}

/** How Aegis reads a rule. A rule that is off keeps its label but spends no colour. */
export function ReadingChip({
  action,
  off = false,
  title,
  className,
}: {
  action: RuleAction
  off?: boolean
  title?: string
  className?: string
}) {
  const chip = CHIP[action]
  return (
    <StatusChip tone={off ? "muted" : chip.tone} title={title} className={className}>
      <span className="sr-only">Reads as </span>
      {chip.label}
    </StatusChip>
  )
}
