"use client"

import Link from "next/link"
import { usePathname, useSearchParams } from "next/navigation"
import { AnimatePresence, motion } from "motion/react"
import { ChevronLeftIcon } from "lucide-react"
import { useCallback, useState } from "react"

import { ErrorState, RiskMeter, TimeAgo } from "@/components/app/bits"
import { FilterSelect, Pager, SearchField } from "@/components/app/filters"
import { useLiveEvents } from "@/components/app/live-events-provider"
import { PageHeader } from "@/components/app/page-header"
import { Segmented } from "@/components/app/segmented"
import { DecisionPanel } from "@/components/approvals/decision-panel"
import { StatusChip } from "@/components/status-chip"
import { Button } from "@/components/ui/button"
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Skeleton } from "@/components/ui/skeleton"
import { useMediaQuery } from "@/hooks/use-media-query"
import { useNow } from "@/hooks/use-now"
import { ApiError } from "@/lib/api"
import {
  APPROVAL_KIND_META,
  APPROVAL_STATUS_META,
  type ApprovalKind,
  type ApprovalQueueFilter,
  type ApprovalRecord,
  kindOf,
  secondsLeft,
} from "@/lib/approvals"
import { formatCountdown } from "@/lib/format"
import { RISK_LEVELS, riskLabel } from "@/lib/outcomes"
import { useApproval, useApprovals, useProjects } from "@/lib/queries"
import { cn } from "@/lib/utils"

const LIMIT = 30

type View = "waiting" | "history" | "all"
const VIEW_STATUS: Record<View, ApprovalQueueFilter> = { waiting: "PENDING", history: "HISTORY", all: "ALL" }

const KIND_OPTIONS = (Object.keys(APPROVAL_KIND_META) as ApprovalKind[]).map((k) => ({
  value: k,
  label: APPROVAL_KIND_META[k].label,
}))
const RISK_OPTIONS = RISK_LEVELS.slice()
  .reverse()
  .map((r) => ({ value: r as string, label: riskLabel(r) }))

/**
 * Rows that appeared when the same list refetched (a live update), as opposed
 * to a change of view, filter or page, so only calls that just arrived slide in.
 */
function useArrivals(key: string, rows: ApprovalRecord[] | undefined): ReadonlySet<string> {
  const [track, setTrack] = useState<{
    key: string
    rows?: ApprovalRecord[]
    seen: ReadonlySet<string>
    fresh: ReadonlySet<string>
  }>(() => ({ key, seen: new Set(), fresh: new Set() }))
  if (rows && rows !== track.rows) {
    const same = track.key === key && track.rows !== undefined
    const ids = rows.map((r) => r.approval_id)
    setTrack({
      key,
      rows,
      seen: new Set(same ? [...track.seen, ...ids] : ids),
      fresh: same ? new Set(ids.filter((id) => !track.seen.has(id))) : new Set(),
    })
  }
  return track.fresh
}

export function ApprovalsScreen() {
  const params = useSearchParams()
  const pathname = usePathname()
  const { pendingCount } = useLiveEvents()
  const projects = useProjects()
  const list = projects.data ?? []
  const names = new Map(list.map((p) => [p.id, p.name]))

  const rawView = params.get("view")
  const view: View = rawView === "history" || rawView === "all" ? rawView : "waiting"
  const projectId = params.get("project")
  const rawKind = params.get("kind")
  const kind = KIND_OPTIONS.some((o) => o.value === rawKind) ? (rawKind as ApprovalKind) : null
  const risk = params.get("risk")
  const search = params.get("q") ?? ""
  const page = Math.max(1, Number(params.get("page")) || 1)
  const focusId = params.get("focus")
  const filtered = Boolean(projectId || kind || risk || search)
  // the list and the open call sit side by side from lg (64rem) up
  const wide = useMediaQuery("(min-width: 64rem)")

  // View, filters and the open call live in the URL, so a link from a toast or
  // a request opens the right call, and reload or back keeps the place.
  const navigate = useCallback(
    (patch: Record<string, string | null>, opts: { push?: boolean; keepPage?: boolean } = {}) => {
      const next = new URLSearchParams(window.location.search)
      for (const [k, v] of Object.entries(patch)) {
        if (v) next.set(k, v)
        else next.delete(k)
      }
      if (!opts.keepPage && !("page" in patch)) next.delete("page")
      const qs = next.toString()
      const url = qs ? `${pathname}?${qs}` : pathname
      if (opts.push) window.history.pushState(null, "", url)
      else window.history.replaceState(null, "", url)
    },
    [pathname]
  )
  // a new view or filter starts from its first call, not the one open before
  const setFilters = (patch: Record<string, string | null>) => navigate({ ...patch, focus: null })
  const clearFilters = () => setFilters({ project: null, kind: null, risk: null, q: null })
  const focus = (id: string | null) => {
    navigate({ focus: id }, { push: true, keepPage: true })
    // phones swap the list for the call, so start it from the top
    if (!wide) window.scrollTo({ top: 0 })
  }

  const query = {
    status: VIEW_STATUS[view],
    projectId: projectId ?? undefined,
    approvalKind: kind ?? undefined,
    riskLevel: risk ?? undefined,
    search,
    page,
    limit: LIMIT,
  }
  const q = useApprovals(query, { refetchInterval: 10_000 })
  const rows = q.data?.data ?? []
  const fresh = useArrivals(JSON.stringify(query), q.isPlaceholderData ? undefined : q.data?.data)

  // Wide screens always show a call: the one asked for, else the first in the
  // list. Phones show the list until a call is picked.
  const detail = useApproval(focusId ?? undefined)
  const fromList = focusId ? rows.find((r) => r.approval_id === focusId) : wide ? rows[0] : undefined
  const shown = focusId ? (detail.data ?? fromList) : fromList
  const focusMissing = Boolean(focusId) && detail.error instanceof ApiError && detail.error.status === 404
  const next = rows.find((r) => r.status === "PENDING" && r.approval_id !== shown?.approval_id)

  const loading = q.isPending
  const queueEmpty = !loading && !q.error && rows.length === 0

  return (
    <>
      <PageHeader
        title="Approvals"
        description="Calls Aegis held until a person decides. The agent waits for your answer, and every approval gets a signed receipt."
        className={cn(focusId && "hidden lg:flex")}
      />

      {focusId ? (
        <button
          type="button"
          onClick={() => focus(null)}
          className="mt-4 mb-4 inline-flex w-fit items-center gap-1 rounded-[8px] type-small text-muted-ink hover:text-ink lg:hidden"
        >
          <ChevronLeftIcon aria-hidden="true" className="size-4" />
          Back to the queue
        </button>
      ) : null}

      <div
        role="search"
        aria-label="Filter approvals"
        className={cn("mb-4 flex flex-wrap items-center gap-2", focusId && "hidden lg:flex")}
      >
        <Segmented
          label="Which calls"
          size="md"
          value={view}
          onValueChange={(v) => setFilters({ view: v === "waiting" ? null : v })}
          options={[
            {
              value: "waiting",
              label: (
                <>
                  Waiting
                  {pendingCount > 0 ? (
                    <span className="rounded-full bg-held-tint px-1.5 text-[0.75rem] leading-5 text-held-ink tabular-nums">
                      {pendingCount}
                    </span>
                  ) : null}
                </>
              ),
            },
            { value: "history", label: "History" },
            { value: "all", label: "All" },
          ]}
        />
        <SearchField
          value={search}
          onSearch={(v) => setFilters({ q: v.trim() || null })}
          label="Search approvals"
          placeholder="Search by tool, reason or ID"
          className="w-full sm:w-64"
        />
        <FilterSelect
          label="Kind"
          prefix="Kind"
          anyLabel="Any kind"
          value={kind}
          options={KIND_OPTIONS}
          onValueChange={(v) => setFilters({ kind: v })}
        />
        <FilterSelect
          label="Risk"
          prefix="Risk"
          anyLabel="Any risk"
          value={risk}
          options={RISK_OPTIONS}
          onValueChange={(v) => setFilters({ risk: v })}
        />
        {list.length > 1 ? (
          <FilterSelect
            label="Project"
            prefix="Project"
            anyLabel="All projects"
            value={projectId}
            options={list.map((p) => ({ value: p.id, label: p.name }))}
            onValueChange={(v) => setFilters({ project: v })}
          />
        ) : null}
        {filtered ? (
          <Button variant="ghost" size="sm" onClick={clearFilters} className="h-9">
            Clear filters
          </Button>
        ) : null}
      </div>

      {queueEmpty && !focusId ? (
        <QueueEmpty view={view} filtered={filtered} onClear={clearFilters} onView={(v) => setFilters({ view: v })} />
      ) : (
        <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-[minmax(0,22rem)_minmax(0,1fr)] lg:gap-6 xl:grid-cols-[minmax(0,24rem)_minmax(0,1fr)]">
          <section
            aria-label={view === "waiting" ? "Calls waiting for a person" : "Held calls"}
            className={cn(
              // sticks just below the 64px top bar, scrolling inside when the list is long
              "card-live min-w-0 flex-col rounded-[16px] bg-surface ring-1 ring-hairline lg:sticky lg:top-20 lg:flex lg:max-h-[calc(100dvh-6rem)]",
              focusId ? "hidden" : "flex"
            )}
          >
            {loading ? (
              <div className="flex flex-col gap-2 p-3">
                {Array.from({ length: 6 }, (_, i) => (
                  <Skeleton key={i} className="h-[60px] rounded-[10px]" />
                ))}
              </div>
            ) : q.error ? (
              <div className="p-4">
                <ErrorState error={q.error} onRetry={() => void q.refetch()} title="Couldn’t load held calls" />
              </div>
            ) : rows.length === 0 ? (
              <p className="px-5 py-6 type-small text-muted-ink">
                {filtered ? "No held calls match these filters." : "Nothing here right now."}
              </p>
            ) : (
              <ul
                className={cn(
                  "flex min-h-0 flex-col gap-0.5 overflow-y-auto p-2 transition-opacity duration-200",
                  q.isPlaceholderData && "opacity-60"
                )}
                aria-busy={q.isFetching}
              >
                <AnimatePresence initial={false}>
                {rows.map((a) => (
                  <QueueItem
                    key={a.approval_id}
                    a={a}
                    project={names.size > 1 ? names.get(a.project_id) : undefined}
                    selected={a.approval_id === shown?.approval_id}
                    fresh={fresh.has(a.approval_id)}
                    onSelect={() => focus(a.approval_id)}
                  />
                ))}
                </AnimatePresence>
              </ul>
            )}
            {q.data && q.data.meta.total > LIMIT ? (
              <Pager
                page={page}
                limit={LIMIT}
                total={q.data.meta.total}
                hasNext={q.data.meta.has_next}
                onPage={(p) => navigate({ page: p > 1 ? String(p) : null, focus: null })}
                noun={["call", "calls"]}
                className="border-t border-hairline px-4 py-3"
              />
            ) : null}
          </section>

          <div className={cn("min-w-0", focusId ? "block" : "hidden lg:block")}>
            {focusMissing ? (
              <Empty className="border border-hairline bg-surface">
                <EmptyHeader>
                  <EmptyTitle className="type-title">This call isn’t here</EmptyTitle>
                  <EmptyDescription>It may belong to another workspace, or the link is wrong.</EmptyDescription>
                </EmptyHeader>
                <EmptyContent>
                  <Button variant="outline" onClick={() => focus(null)}>
                    Show the queue
                  </Button>
                </EmptyContent>
              </Empty>
            ) : shown ? (
              <DecisionPanel
                key={shown.approval_id}
                approval={shown}
                projectName={names.get(shown.project_id)}
                onDecided={(record) => {
                  // keep the decided call open so its receipt stays in view
                  if (focusId !== record.approval_id) navigate({ focus: record.approval_id }, { keepPage: true })
                }}
                onNext={next ? () => focus(next.approval_id) : undefined}
              />
            ) : focusId && detail.error ? (
              <ErrorState error={detail.error} onRetry={() => void detail.refetch()} title="Couldn’t load this call" />
            ) : (
              <PanelSkeleton />
            )}
          </div>
        </div>
      )}
    </>
  )
}

function QueueItem({
  a,
  project,
  selected,
  fresh,
  onSelect,
}: {
  a: ApprovalRecord
  project?: string
  selected: boolean
  fresh: boolean
  onSelect: () => void
}) {
  const now = useNow()
  const kind = APPROVAL_KIND_META[kindOf(a)]
  const pending = a.status === "PENDING"
  const left = now === null ? a.ttl_remaining_seconds : secondsLeft(a, now)
  const status = APPROVAL_STATUS_META[a.status]
  return (
    // decided calls slide out and the rest close the gap; new ones drop in at the top
    <motion.li
      layout="position"
      initial={{ opacity: 0, y: -14, scale: 0.98 }}
      animate={{ opacity: 1, y: 0, scale: 1 }}
      exit={{ opacity: 0, x: -24, transition: { duration: 0.2, ease: [0.4, 0, 1, 1] } }}
      transition={{ type: "spring", stiffness: 420, damping: 32, mass: 0.8 }}
      className={cn("rounded-[10px]", fresh && "row-fresh")}
    >
      <button
        type="button"
        onClick={onSelect}
        aria-current={selected ? "true" : undefined}
        className={cn(
          "relative isolate grid w-full grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1 rounded-[10px] px-3 py-2.5 text-left transition-[background-color,scale] duration-[450ms] ease-(--spring-pop) active:scale-[0.985] active:duration-100 motion-reduce:transition-colors",
          !selected && "hover:bg-surface-2"
        )}
      >
        {/* the selection glides from call to call instead of jumping */}
        {selected ? (
          <motion.span
            layoutId="queue-selection"
            aria-hidden="true"
            className="absolute inset-0 -z-10 rounded-[10px] bg-wash"
            transition={{ type: "spring", stiffness: 460, damping: 34, mass: 0.7 }}
          />
        ) : null}
        {a.tool_name ? (
          <span className="truncate type-mono text-ink">{a.tool_name}</span>
        ) : (
          // a security override holds a whole prompt, not one tool call
          <span className="truncate type-small font-medium text-ink">{a.execution_summary || "Flagged prompt"}</span>
        )}
        {pending && left > 0 ? (
          <span
            className={cn("type-small tabular-nums", left < 60 ? "text-blocked-ink" : "text-held-ink")}
            title="Time left to decide"
          >
            {formatCountdown(left)} left
          </span>
        ) : (
          <StatusChip tone={pending ? "muted" : status.tone}>{pending ? "Out of time" : status.chip}</StatusChip>
        )}
        <span className="truncate type-small text-muted-ink">
          {kind.label}
          {project ? `, ${project}` : ""}
        </span>
        <span className="flex items-center justify-end gap-3">
          {/* the list is ordered by when each call was asked, so that’s the time shown */}
          {pending ? null : <TimeAgo value={a.created_at} />}
          <RiskMeter level={a.risk_level} showLabel={false} />
        </span>
      </button>
    </motion.li>
  )
}

function QueueEmpty({
  view,
  filtered,
  onClear,
  onView,
}: {
  view: View
  filtered: boolean
  onClear: () => void
  onView: (v: View) => void
}) {
  if (filtered) {
    return (
      <div className="card-live flex flex-col items-start gap-3 rounded-[16px] bg-surface px-6 py-10 ring-1 ring-hairline">
        <p className="type-body text-ink">No held calls match these filters.</p>
        <Button variant="outline" size="sm" onClick={onClear}>
          Clear filters
        </Button>
      </div>
    )
  }
  if (view === "waiting") {
    return (
      <div className="card-live flex flex-col items-start gap-3 rounded-[16px] bg-surface px-6 py-10 ring-1 ring-hairline">
        <p className="type-title text-ink">Nothing is waiting for a person</p>
        <p className="max-w-[60ch] type-body text-muted-ink">
          When a rule holds a call, it lands here and you get a notification. Your agent waits until someone decides.
        </p>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" size="sm" onClick={() => onView("history")}>
            Show past decisions
          </Button>
          <Button variant="ghost" size="sm" nativeButton={false} render={<Link href="/dashboard/rules" />}>
            Review your rules
          </Button>
        </div>
      </div>
    )
  }
  return (
    <div className="card-live flex flex-col items-start gap-3 rounded-[16px] bg-surface px-6 py-10 ring-1 ring-hairline">
      <p className="type-title text-ink">No decisions yet</p>
      <p className="max-w-[60ch] type-body text-muted-ink">
        Every approval, denial and expired hold is kept here with its receipt.
      </p>
    </div>
  )
}

function PanelSkeleton() {
  return (
    <div aria-hidden="true" className="flex flex-col gap-5 rounded-[20px] bg-surface p-7 ring-1 ring-hairline">
      <Skeleton className="h-4 w-40 rounded-full" />
      <Skeleton className="h-7 w-64 rounded-[8px]" />
      <Skeleton className="h-16 rounded-[12px]" />
      <Skeleton className="h-40 rounded-[10px]" />
      <Skeleton className="h-10 w-72 rounded-[10px]" />
    </div>
  )
}
