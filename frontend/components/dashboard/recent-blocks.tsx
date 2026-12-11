"use client"

import { useState } from "react"
import Link from "next/link"
import { AnimatePresence, motion } from "motion/react"
import { ChevronRightIcon } from "lucide-react"

import { ErrorState, OutcomeChip, RiskMeter, TimeAgo } from "@/components/app/bits"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Skeleton } from "@/components/ui/skeleton"
import { useRiskFeed } from "@/lib/queries"
import type { ExecutionSummary } from "@/lib/types"
import { cn } from "@/lib/utils"

const EASE = [0.16, 1, 0.3, 1] as const

function Row({ e, onOpen }: { e: ExecutionSummary; onOpen?: () => void }) {
  return (
    // phones: chip and time on one line, the summary full width below;
    // md and up: one row of five columns
    <Link
      href={`/dashboard/requests/${encodeURIComponent(e.id)}`}
      onClick={onOpen}
      className="group grid grid-cols-[1fr_auto] items-center gap-x-4 gap-y-2 rounded-[10px] px-2 py-3 transition-colors hover:bg-surface-2 md:grid-cols-[7rem_1fr_6.5rem_6rem_1rem] md:gap-y-1"
    >
      <span className="col-start-1 row-start-1 flex">
        <OutcomeChip outcome={e.outcome} approvalStatus={e.approvalStatus} />
      </span>
      <span className="col-span-2 row-start-2 min-w-0 md:col-span-1 md:col-start-2 md:row-start-1">
        <span className="block truncate type-small text-ink">{e.summary || "Agent request"}</span>
        {e.toolsUsed.length ? (
          <span className="block truncate type-mono text-muted-ink">{e.toolsUsed.join(", ")}</span>
        ) : null}
      </span>
      <RiskMeter level={e.riskLevel} className="hidden md:col-start-3 md:row-start-1 md:inline-flex" />
      <TimeAgo value={e.createdAt} className="col-start-2 row-start-1 text-right md:col-start-4" />
      <ChevronRightIcon
        aria-hidden="true"
        className="hidden size-4 text-muted-ink transition-transform group-hover:translate-x-0.5 md:col-start-5 md:row-start-1 md:block"
      />
    </Link>
  )
}

/** Blocked and high-risk requests across the workspace, newest first. New ones slide in at the top. */
export function RecentBlocks({ className }: { className?: string }) {
  const q = useRiskFeed(undefined, 6)
  const [open, setOpen] = useState(false)
  const all = useRiskFeed(undefined, 25, { enabled: open })

  return (
    <section
      aria-labelledby="blocks-title"
      className={cn("card-live flex min-w-0 flex-col gap-4 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-6", className)}
    >
      <div className="flex items-start justify-between gap-4">
        <div className="flex flex-col gap-1">
          <h2 id="blocks-title" className="type-title text-ink">
            Blocked and high-risk requests
          </h2>
          <p className="type-small text-muted-ink">The latest requests Aegis stopped or rated high risk.</p>
        </div>
        {(q.data ?? []).length ? (
          <Button variant="outline" size="sm" onClick={() => setOpen(true)}>
            View all
          </Button>
        ) : null}
      </div>

      {q.isPending ? (
        <div className="flex flex-col gap-2">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-11 rounded-[10px]" />
          ))}
        </div>
      ) : q.error ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} title="Couldn’t load blocked requests" />
      ) : (q.data ?? []).length === 0 ? (
        <p className="type-small text-muted-ink">Nothing blocked and nothing high risk so far.</p>
      ) : (
        <ul className="-mx-2 flex flex-col">
          <AnimatePresence initial={false}>
            {(q.data ?? []).map((e) => (
              <motion.li
                key={e.id}
                layout="position"
                initial={{ opacity: 0, y: -10 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, transition: { duration: 0.15 } }}
                transition={{ duration: 0.5, ease: EASE }}
                className="border-b border-hairline last:border-b-0"
              >
                <Row e={e} />
              </motion.li>
            ))}
          </AnimatePresence>
        </ul>
      )}

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sm:max-w-3xl">
          <DialogHeader>
            <DialogTitle className="type-title">Blocked and high-risk requests</DialogTitle>
            <DialogDescription>The latest 25 across every project, newest first.</DialogDescription>
          </DialogHeader>
          {all.isPending ? (
            <div className="flex flex-col gap-2">
              {[0, 1, 2, 3, 4].map((i) => (
                <Skeleton key={i} className="h-11 rounded-[10px]" />
              ))}
            </div>
          ) : all.error ? (
            <ErrorState error={all.error} onRetry={() => void all.refetch()} title="Couldn’t load blocked requests" />
          ) : (
            <ul className="-mx-2 flex max-h-[65svh] flex-col overflow-y-auto">
              {(all.data ?? []).map((e, i) => (
                <motion.li
                  key={e.id}
                  initial={{ opacity: 0, y: 10 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ duration: 0.45, delay: 0.1 + Math.min(i, 12) * 0.03, ease: EASE }}
                  className="border-b border-hairline last:border-b-0"
                >
                  <Row e={e} onOpen={() => setOpen(false)} />
                </motion.li>
              ))}
            </ul>
          )}
        </DialogContent>
      </Dialog>
    </section>
  )
}
