import { Badge } from "@/components/ui/badge"
import { cn } from "@/lib/utils"

export type Tone = "neutral" | "held" | "blocked" | "signal" | "muted" | "failed"

const dot: Record<Tone, string> = {
  neutral: "bg-dot",
  held: "bg-held ring-2 ring-held/30",
  blocked: "bg-blocked",
  signal: "bg-signal-ink",
  muted: "bg-dot opacity-60",
  failed: "bg-blocked",
}

const variant = {
  neutral: "neutral",
  held: "held",
  blocked: "blocked",
  signal: "signal",
  muted: "muted",
  failed: "neutral",
} as const

/**
 * Pill chip with a state dot (DESIGN.md, outcome mapping). Allowed calls are
 * neutral; colour is spent on held, blocked and signed only.
 */
export function StatusChip({
  tone,
  children,
  className,
  size = "md",
  title,
  ...rest
}: {
  tone: Tone
  children: React.ReactNode
  className?: string
  size?: "default" | "md"
  title?: string
} & React.HTMLAttributes<HTMLSpanElement>) {
  return (
    <Badge
      variant={variant[tone]}
      size={size}
      title={title}
      className={cn(
        "align-middle",
        tone === "failed" && "text-blocked-ink",
        className
      )}
      {...rest}
    >
      <span aria-hidden="true" className={cn("size-1.5 rounded-full", dot[tone])} />
      {children}
    </Badge>
  )
}
