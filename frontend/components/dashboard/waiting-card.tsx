"use client"

import Link from "next/link"
import { AnimatePresence, motion } from "motion/react"
import { ChevronRightIcon } from "lucide-react"

import { usePermissions } from "@/components/app/auth-provider"
import { ErrorState, RiskMeter } from "@/components/app/bits"
import { useLiveEvents } from "@/components/app/live-events-provider"
import { RollingNumber } from "@/components/motion/rolling-number"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { useNow } from "@/hooks/use-now"
import { APPROVAL_KIND_META, kindOf, secondsLeft } from "@/lib/approvals"
import { formatCountdown } from "@/lib/format"
import { useApprovals } from "@/lib/queries"
import type { Project } from "@/lib/types"
import { cn } from "@/lib/utils"

const SHOWN = 4

/** How much of a held call's time is left: the ring drains second by second and turns red in the last minute. */
function DrainRing({ share, urgent }: { share: number; urgent: boolean }) {
  const r = 5.25
  const c = 2 * Math.PI * r
  const tone = urgent ? "var(--blocked)" : "var(--held)"
  return (
    <svg width={14} height={14} viewBox="-7 -7 14 14" aria-hidden="true" className="shrink-0 -rotate-90">
      <circle r={r} fill="none" stroke="var(--hairline)" strokeWidth={1.75} />
      <circle
        r={r}
        fill="none"
        stroke={tone}
        strokeWidth={1.75}
        strokeLinecap="round"
        strokeDasharray={c}
        strokeDashoffset={c * (1 - share)}
        className="drain-arc"
      />
      <circle r={1.9} fill={tone} className="held-breathe-soft" />
    </svg>
  )
}

/**
 * The overview’s focal point: how many calls are held for a person, and the
 * ones that run out soonest. Quiet when nothing waits.
 */
export function WaitingCard({ projects, className }: { projects: Project[]; className?: string }) {
  const q = useApprovals({ status: "PENDING", limit: 20 })
  const { pendingCount } = useLiveEvents()
  const perms = usePermissions()
  const now = useNow()
  const names = new Map(projects.map((p) => [p.id, p.name]))
  const pending = Math.max(pendingCount, q.data?.meta.total ?? 0)
  // soonest to expire first: those are the ones that need a person now
  const rows = [...(q.data?.data ?? [])]
    .sort((a, b) => (Date.parse(a.expires_at) || Infinity) - (Date.parse(b.expires_at) || Infinity))
    .slice(0, SHOWN)

  return (
    <section
      aria-labelledby="waiting-title"
      className={cn(
        "card-live flex min-w-0 flex-col gap-5 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-6",
        pending > 0 && "ring-held/60",
        className
      )}
    >
      <div className="flex items-center justify-between gap-3">
        <h2 id="waiting-title" className="type-title text-ink">
          Waiting for you
        </h2>
        {pending > 0 ? (
          <span className="inline-flex items-center gap-1.5 rounded-full bg-held-tint px-2.5 py-0.5 type-small text-held-ink">
            <span aria-hidden="true" className="size-1.5 rounded-full bg-held" />
            Held
          </span>
        ) : null}
      </div>

      <div className="flex items-baseline gap-3">
        <span className="text-[3.5rem] leading-none font-semibold tracking-[-0.045em] text-ink tabular-nums">
          {q.isPending ? "–" : <RollingNumber value={pending} firstDuration={0.9} />}
        </span>
        <span className="type-body text-muted-ink">
          {pending === 1 ? "call is held for a person" : "calls are held for a person"}
        </span>
      </div>

      {q.isPending ? (
        <div className="flex flex-col gap-3">
          <Skeleton className="h-12 rounded-[10px]" />
          <Skeleton className="h-12 rounded-[10px]" />
        </div>
      ) : q.error ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} title="Couldn’t load held calls" />
      ) : rows.length === 0 ? (
        <p className="type-small text-muted-ink">
          Nothing is waiting. When a call needs a person, it lands here and you get a notification.
        </p>
      ) : (
        <ul className="-mx-2 flex flex-col">
          <AnimatePresence initial={false}>
          {rows.map((a) => {
            const left = now === null ? a.ttl_remaining_seconds : secondsLeft(a, now)
            const kind = APPROVAL_KIND_META[kindOf(a)]
            const total = (Date.parse(a.expires_at) - Date.parse(a.created_at)) / 1000
            const share = total > 0 ? Math.min(1, Math.max(0, left / total)) : 0
            return (
              <motion.li
                key={a.approval_id}
                layout="position"
                // a new held call drops in with a little bounce; a decided one slides away
                initial={{ opacity: 0, y: -16, scale: 0.97 }}
                animate={{ opacity: 1, y: 0, scale: 1 }}
                exit={{ opacity: 0, x: 28, transition: { duration: 0.22, ease: [0.4, 0, 1, 1] } }}
                transition={{ type: "spring", stiffness: 420, damping: 26, mass: 0.8 }}
              >
                <Link
                  href={`/dashboard/approvals?focus=${encodeURIComponent(a.approval_id)}`}
                  className="group grid grid-cols-[1fr_auto] items-center gap-x-3 gap-y-1 rounded-[10px] px-2 py-2.5 transition-colors hover:bg-surface-2"
                >
                  <span className="flex min-w-0 items-center gap-2">
                    <DrainRing share={share} urgent={left < 60} />
                    {a.tool_name ? (
                      <span className="truncate type-mono text-ink">{a.tool_name}</span>
                    ) : (
                      // a security override holds a whole prompt, not one tool call
                      <span className="truncate type-small font-medium text-ink">
                        {a.execution_summary || "Flagged prompt"}
                      </span>
                    )}
                  </span>
                  <span
                    className={cn("type-small tabular-nums", left < 60 ? "text-blocked-ink" : "text-muted-ink")}
                    title="Time left to decide"
                  >
                    {left > 0 ? `${formatCountdown(left)} left` : "Expired"}
                  </span>
                  <span className="flex min-w-0 items-center gap-2 pl-4 type-small text-muted-ink">
                    <span className="truncate">
                      {kind.label}
                      {names.get(a.project_id) ? `, ${names.get(a.project_id)}` : ""}
                    </span>
                  </span>
                  <span className="flex items-center gap-1">
                    <RiskMeter level={a.risk_level} showLabel={false} />
                    <ChevronRightIcon
                      aria-hidden="true"
                      className="size-4 text-muted-ink transition-transform group-hover:translate-x-0.5"
                    />
                  </span>
                </Link>
              </motion.li>
            )
          })}
          </AnimatePresence>
        </ul>
      )}

      <div className="mt-auto flex flex-col gap-2">
        <Button
          variant={pending > 0 ? "default" : "outline"}
          className="w-full"
          size="lg"
          nativeButton={false}
          render={<Link href="/dashboard/approvals" />}
        >
          {pending > 0 ? `Review ${pending === 1 ? "the held call" : `${pending} held calls`}` : "Open approvals"}
        </Button>
        {!perms.canDecideApprovals && pending > 0 ? (
          <p className="type-small text-muted-ink">
            Your role can see held calls. An admin or approver decides them.
          </p>
        ) : null}
      </div>
    </section>
  )
}
