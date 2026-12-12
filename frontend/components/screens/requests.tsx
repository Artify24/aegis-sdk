"use client"

import Link from "next/link"
import { usePathname, useSearchParams } from "next/navigation"
import { AnimatePresence, motion } from "motion/react"
import { ChevronRightIcon } from "lucide-react"
import { useCallback } from "react"

import { useAuth } from "@/components/app/auth-provider"
import { ErrorState, OutcomeChip, RiskMeter, TimeAgo } from "@/components/app/bits"
import { FilterSelect, Pager, SearchField } from "@/components/app/filters"
import { PageHeader } from "@/components/app/page-header"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Skeleton } from "@/components/ui/skeleton"
import { useLiveExecutions } from "@/hooks/use-live-executions"
import { formatDuration } from "@/lib/format"
import { OUTCOME_FILTERS, RISK_LEVELS, riskLabel } from "@/lib/outcomes"
import { useExecutions, useProjects } from "@/lib/queries"
import type { ExecutionOutcome, ExecutionSummary } from "@/lib/types"
import { cn } from "@/lib/utils"

const LIMIT = 25
const RISK_OPTIONS = RISK_LEVELS.slice()
  .reverse()
  .map((r) => ({ value: r as string, label: riskLabel(r) }))

/** md and up: one row, six columns. Shared by the header and every row. */
const COLS = "md:grid-cols-[6.75rem_minmax(0,1fr)_6.5rem_5rem_5.5rem_1rem] xl:grid-cols-[6.75rem_minmax(0,1fr)_6.5rem_10rem_5rem_5.5rem_1rem]"

export function RequestsScreen() {
  const params = useSearchParams()
  const pathname = usePathname()
  const { selectedProjectId, setSelectedProjectId } = useAuth()
  const projects = useProjects()
  const list = projects.data ?? []

  const known = (id: string | null) => (id && list.some((p) => p.id === id) ? id : null)
  const projectId = known(params.get("project")) ?? known(selectedProjectId) ?? list[0]?.id
  const project = list.find((p) => p.id === projectId)
  const outcome = params.get("outcome") as ExecutionOutcome | null
  const risk = params.get("risk")
  const search = params.get("q") ?? ""
  const page = Math.max(1, Number(params.get("page")) || 1)
  const filtered = Boolean(outcome || risk || search)

  // Filters live in the URL, so a filtered view can be shared or reloaded.
  // Native history keeps it to a client update with no server round trip.
  const setParams = useCallback(
    (patch: Record<string, string | null>) => {
      const next = new URLSearchParams(window.location.search)
      for (const [k, v] of Object.entries(patch)) {
        if (v) next.set(k, v)
        else next.delete(k)
      }
      if (!("page" in patch)) next.delete("page")
      const qs = next.toString()
      window.history.replaceState(null, "", qs ? `${pathname}?${qs}` : pathname)
    },
    [pathname]
  )

  const live = useLiveExecutions(projectId)
  const q = useExecutions(
    { projectId, outcome: outcome ?? undefined, risk: risk ?? undefined, search, page, limit: LIMIT },
    { refetchInterval: live.status === "live" ? false : 10_000 }
  )
  const rows = q.data?.data ?? []

  const clearFilters = () => setParams({ outcome: null, risk: null, q: null })

  return (
    <>
      <PageHeader
        title="Requests"
        description={
          project
            ? `Every request ${project.name} sent through Aegis, newest first. New ones appear as they arrive.`
            : "Every request your agents sent through Aegis, newest first."
        }
      />

      {projects.isSuccess && list.length === 0 ? (
        <Empty className="border border-hairline bg-surface">
          <EmptyHeader>
            <EmptyTitle className="type-title">No projects yet</EmptyTitle>
            <EmptyDescription>
              Requests belong to a project. Once your agent sends one with its API key, it shows up here.
            </EmptyDescription>
          </EmptyHeader>
        </Empty>
      ) : (
        <div className="flex flex-col gap-4">
          <div role="search" aria-label="Filter requests" className="flex flex-wrap items-center gap-2">
            {list.length > 1 ? (
              <FilterSelect
                label="Project"
                value={projectId ?? null}
                options={list.map((p) => ({ value: p.id, label: p.name }))}
                onValueChange={(id) => {
                  if (!id) return
                  setSelectedProjectId(id)
                  setParams({ project: id })
                }}
                className="w-full sm:w-auto sm:min-w-44"
              />
            ) : null}
            <SearchField
              value={search}
              onSearch={(v) => setParams({ q: v.trim() || null })}
              label="Search requests"
              placeholder="Search by request text or ID"
              className="w-full sm:w-72"
            />
            <FilterSelect
              label="Outcome"
              prefix="Outcome"
              anyLabel="Any outcome"
              value={outcome}
              options={OUTCOME_FILTERS}
              onValueChange={(v) => setParams({ outcome: v })}
            />
            <FilterSelect
              label="Risk"
              prefix="Risk"
              anyLabel="Any risk"
              value={risk}
              options={RISK_OPTIONS}
              onValueChange={(v) => setParams({ risk: v })}
            />
            {filtered ? (
              <Button variant="ghost" size="sm" onClick={clearFilters} className="h-9">
                Clear filters
              </Button>
            ) : null}
            {projectId && live.status !== "live" && live.status !== "connecting" ? (
              <p className="type-small text-muted-ink sm:ml-auto" role="status">
                Auto-refreshing every 4s.
              </p>
            ) : null}
          </div>

          <section
            aria-label={project ? `Requests from ${project.name}` : "Requests"}
            className="card-live flex min-w-0 flex-col rounded-[16px] bg-surface ring-1 ring-hairline"
          >
            <div
              aria-hidden="true"
              className={cn(
                "hidden items-center gap-x-4 rounded-t-[16px] border-b border-hairline bg-surface-2 px-5 py-2.5 type-small text-muted-ink md:grid",
                COLS
              )}
            >
              <span>Outcome</span>
              <span>Request</span>
              <span>Risk</span>
              <span className="hidden xl:block">Model</span>
              <span className="text-right">Run time</span>
              <span className="text-right">When</span>
              <span />
            </div>

            {projects.isPending || (q.isPending && Boolean(projectId)) ? (
              <div className="flex flex-col gap-2 p-5">
                {Array.from({ length: 8 }, (_, i) => (
                  <Skeleton key={i} className="h-11 rounded-[10px]" />
                ))}
              </div>
            ) : q.error || projects.error ? (
              <div className="p-5">
                <ErrorState
                  error={q.error ?? projects.error}
                  onRetry={() => void (projects.error ? projects.refetch() : q.refetch())}
                  title="Couldn’t load requests"
                />
              </div>
            ) : rows.length === 0 ? (
              <div className="flex flex-col items-start gap-3 px-5 py-10">
                {filtered ? (
                  <>
                    <p className="type-body text-ink">No requests match these filters.</p>
                    <Button variant="outline" size="sm" onClick={clearFilters}>
                      Clear filters
                    </Button>
                  </>
                ) : (
                  <>
                    <p className="type-body text-ink">No requests from {project?.name ?? "this project"} yet.</p>
                    <p className="max-w-[56ch] type-small text-muted-ink">
                      Point your agent at Aegis with this project’s API key. Each request shows up here the moment it
                      is checked.
                    </p>
                    {projectId ? (
                      <Button
                        variant="outline"
                        size="sm"
                        nativeButton={false}
                        render={<Link href={`/dashboard/projects/${encodeURIComponent(projectId)}#quickstart`} />}
                      >
                        Open the quickstart
                      </Button>
                    ) : null}
                  </>
                )}
              </div>
            ) : (
              <ul
                className={cn(
                  "flex flex-col divide-y divide-hairline px-2 py-1 transition-opacity duration-200",
                  q.isPlaceholderData && "opacity-60"
                )}
                aria-busy={q.isFetching}
              >
                <AnimatePresence initial={false} mode="popLayout">
                  {rows.map((e) => (
                    <RequestRow key={e.id} e={e} fresh={live.fresh.has(e.id)} />
                  ))}
                </AnimatePresence>
              </ul>
            )}

            {q.data && q.data.total > 0 ? (
              <Pager
                page={page}
                limit={LIMIT}
                total={q.data.total}
                hasNext={q.data.hasNext}
                onPage={(p) => {
                  setParams({ page: p > 1 ? String(p) : null })
                  document.getElementById("main")?.scrollIntoView({ block: "start" })
                }}
                noun={["request", "requests"]}
                className="border-t border-hairline px-5 py-3.5"
              />
            ) : null}
          </section>
        </div>
      )}
    </>
  )
}

function RequestRow({ e, fresh }: { e: ExecutionSummary; fresh: boolean }) {
  return (
    <motion.li
      layout="position"
      // a live arrival drops in from above and the rows below make room on a soft spring
      initial={{ opacity: 0, y: fresh ? -14 : 8, scale: fresh ? 0.98 : 1 }}
      animate={{ opacity: 1, y: 0, scale: 1 }}
      exit={{ opacity: 0, transition: { duration: 0.12 } }}
      transition={{ type: "spring", stiffness: 420, damping: 32, mass: 0.8 }}
      className={cn("rounded-[10px]", fresh && "row-fresh")}
    >
      {/* phones: chip, risk and time on one line, the request below;
          md and up: one row with a column each */}
      <Link
        href={`/dashboard/requests/${encodeURIComponent(e.id)}?project=${encodeURIComponent(e.projectId)}`}
        className={cn(
          "group grid grid-cols-[1fr_auto] items-center gap-x-4 gap-y-2 rounded-[10px] px-3 py-3 hover:bg-surface-2 md:gap-y-0",
          COLS
        )}
      >
        <span className="col-start-1 row-start-1 flex">
          <OutcomeChip outcome={e.outcome} approvalStatus={e.approvalStatus} />
        </span>
        <span className="col-span-2 row-start-2 min-w-0 md:col-span-1 md:col-start-2 md:row-start-1">
          <span className="block truncate type-small text-ink">{e.summary || "Agent request"}</span>
          {e.toolsUsed.length ? (
            <span className="block truncate type-mono text-muted-ink">{e.toolsUsed.join(", ")}</span>
          ) : (
            <span className="block truncate type-small text-muted-ink">No tools called</span>
          )}
        </span>
        <span className="col-start-2 row-start-1 flex items-center justify-end gap-3 md:hidden">
          <RiskMeter level={e.riskLevel} showLabel={false} />
          <TimeAgo value={e.createdAt} />
        </span>
        <RiskMeter level={e.riskLevel} className="hidden md:col-start-3 md:row-start-1 md:inline-flex" />
        <span className="hidden truncate type-small text-muted-ink xl:col-start-4 xl:row-start-1 xl:block">{e.model}</span>
        <span className="hidden text-right type-small text-muted-ink tabular-nums md:col-start-4 md:row-start-1 md:block xl:col-start-5">
          {e.durationMs ? formatDuration(e.durationMs) : ""}
        </span>
        <TimeAgo
          value={e.createdAt}
          className="hidden text-right md:col-start-5 md:row-start-1 md:block xl:col-start-6"
        />
        <ChevronRightIcon
          aria-hidden="true"
          className="hidden size-4 text-muted-ink transition-transform group-hover:translate-x-0.5 md:col-start-6 md:row-start-1 md:block xl:col-start-7"
        />
      </Link>
    </motion.li>
  )
}
