"use client"

import { useMemo, useState } from "react"
import { PlusIcon } from "lucide-react"

import { useAuth, usePermissions } from "@/components/app/auth-provider"
import { ErrorState } from "@/components/app/bits"
import { PageHeader } from "@/components/app/page-header"
import { CreateProjectDialog } from "@/components/projects/create-project-dialog"
import { ActivityBars, type DayOutcome } from "@/components/dashboard/activity-bars"
import { DecisionChart } from "@/components/dashboard/decision-chart"
import { InsightsCard } from "@/components/dashboard/insights-card"
import { RecentBlocks } from "@/components/dashboard/recent-blocks"
import { StatBand } from "@/components/dashboard/stat-band"
import { ToolMix } from "@/components/dashboard/tool-mix"
import { WaitingCard } from "@/components/dashboard/waiting-card"
import { RollingNumber } from "@/components/motion/rolling-number"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Skeleton } from "@/components/ui/skeleton"
import { parseTime } from "@/lib/format"
import { outcomeMeta } from "@/lib/outcomes"
import { useCharts, useKpis, useProjects, useRecentAcrossProjects, useToolMix } from "@/lib/queries"
import type { ExecutionSummary, SeriesPoint } from "@/lib/types"
import { cn } from "@/lib/utils"

function Panel({
  title,
  description,
  aside,
  children,
  className,
}: {
  title: string
  description?: string
  aside?: React.ReactNode
  children: React.ReactNode
  className?: string
}) {
  return (
    <section
      aria-label={title}
      className={cn("card-live flex min-w-0 flex-col gap-5 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-6", className)}
    >
      <div className="flex items-start justify-between gap-4">
        <div className="flex flex-col gap-1">
          <h2 className="type-title text-ink">{title}</h2>
          {description ? <p className="type-small text-muted-ink">{description}</p> : null}
        </div>
        {aside}
      </div>
      {children}
    </section>
  )
}

/** Stagger slot for a .rise card in the overview grid (globals.css). */
const rise = (i: number) => ({ style: { "--i": i } as React.CSSProperties })

/**
 * Held and blocked counts per day ("MM-DD"), from the recent requests loaded
 * for the decision chart. A day is only counted when every request on it is
 * loaded, so a partial count is never shown as the real one.
 */
function useDayOutcomes(rows: ExecutionSummary[], complete: boolean) {
  return useMemo(() => {
    const byDay = new Map<string, { held: number; blocked: number }>()
    let oldest = Infinity
    for (const e of rows) {
      const t = parseTime(e.createdAt)
      if (!t) continue
      oldest = Math.min(oldest, t)
      const d = new Date(t)
      const key = `${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`
      const c = byDay.get(key) ?? { held: 0, blocked: 0 }
      const side = outcomeMeta(e.outcome).side
      if (side === "held") c.held += 1
      if (side === "blocked") c.blocked += 1
      byDay.set(key, c)
    }
    return (p: SeriesPoint): DayOutcome | null => {
      const [m, day] = p.date.split("-").map(Number)
      if (!m || !day) return null
      const start = new Date(new Date().getFullYear(), m - 1, day).getTime()
      if (!complete && !(oldest < start)) return null
      return byDay.get(p.date) ?? { held: 0, blocked: 0 }
    }
  }, [rows, complete])
}

export function OverviewScreen() {
  const { workspace } = useAuth()
  const perms = usePermissions()
  const [creating, setCreating] = useState(false)
  const projects = useProjects()
  const kpis = useKpis()
  const charts = useCharts(14)
  const toolMix = useToolMix()
  const recent = useRecentAcrossProjects(projects.data)

  const noProjects = projects.isSuccess && projects.data.length === 0
  const sessions = charts.data?.sessions ?? []
  const total14 = sessions.reduce((s, d) => s + d.value, 0)
  // every project fits in the six loaded and none hit the 100-row page, so each day is whole
  const complete = (projects.data?.length ?? 0) <= recent.projectCount && recent.rows.length < 100
  const dayDetail = useDayOutcomes(recent.rows, complete)

  return (
    <>
      <PageHeader
        title="Overview"
        description={`What the agents in ${workspace?.name ?? "this workspace"} did, and what is waiting for you.`}
        actions={
          perms.canEdit ? (
            <Button onClick={() => setCreating(true)}>
              <PlusIcon data-icon="inline-start" aria-hidden="true" />
              Create a project
            </Button>
          ) : null
        }
      />

      {noProjects ? (
        <Empty className="mb-6 border border-hairline bg-surface">
          <EmptyHeader>
            <EmptyTitle className="type-title">No projects yet</EmptyTitle>
            <EmptyDescription>
              A project gives your agent an API key. Every request it makes through the SDK shows up here.
            </EmptyDescription>
          </EmptyHeader>
        </Empty>
      ) : null}

      {perms.canEdit ? <CreateProjectDialog open={creating} onOpenChange={setCreating} /> : null}

      {/* Cards rise one after another (.rise); the grid itself stays put. */}
      <div className="stagger grid grid-cols-1 gap-4 lg:grid-cols-12">
        <div {...rise(0)} className="rise min-w-0 lg:col-span-8">
          {projects.isPending || recent.isPending ? (
            <Skeleton className="h-[468px] rounded-[16px]" />
          ) : projects.error || recent.error ? (
            <ErrorState
              error={projects.error ?? recent.error}
              onRetry={() => {
                void projects.refetch()
                recent.refetch()
              }}
              title="Couldn’t load recent requests"
            />
          ) : (
            <DecisionChart rows={recent.rows.slice(0, 240)} projects={projects.data ?? []} className="h-full" />
          )}
        </div>
        <div {...rise(1)} className="rise flex min-w-0 lg:col-span-4">
          <WaitingCard projects={projects.data ?? []} className="flex-1" />
        </div>

        <div {...rise(2)} className="rise lg:col-span-12">
          {kpis.error ? (
            <ErrorState error={kpis.error} onRetry={() => void kpis.refetch()} title="Couldn’t load totals" />
          ) : (
            <StatBand
              kpis={kpis.data}
              sessions={charts.data?.sessions}
              rows={recent.rows}
              complete={complete}
              loading={kpis.isPending}
            />
          )}
        </div>

        <div {...rise(3)} className="rise flex min-w-0 lg:col-span-7">
          <Panel
            title="Requests per day"
            description="Last 14 days, every project. Point at a day to read it."
            aside={
              charts.data ? (
                <p className="shrink-0 text-right type-small text-muted-ink" aria-hidden="true">
                  <span className="type-mono text-ink">
                    <RollingNumber value={total14} />
                  </span>{" "}
                  in 14 days
                </p>
              ) : null
            }
            className="flex-1"
          >
            {charts.isPending ? (
              <Skeleton className="h-[196px] rounded-[10px]" />
            ) : charts.error ? (
              <ErrorState error={charts.error} onRetry={() => void charts.refetch()} title="Couldn’t load activity" />
            ) : (
              <ActivityBars data={charts.data.sessions} detail={dayDetail} />
            )}
          </Panel>
        </div>

        <div {...rise(4)} className="rise flex min-w-0 lg:col-span-5">
          <Panel title="Most used tools" description="Tool calls by tool, all time." className="flex-1">
            {toolMix.isPending ? (
              <div className="flex flex-col gap-3">
                {[0, 1, 2, 3, 4].map((i) => (
                  <Skeleton key={i} className="h-4 rounded-full" />
                ))}
              </div>
            ) : toolMix.error ? (
              <ErrorState error={toolMix.error} onRetry={() => void toolMix.refetch()} title="Couldn’t load tools" />
            ) : (
              <ToolMix data={toolMix.data} />
            )}
          </Panel>
        </div>

        <div {...rise(5)} className="rise flex min-w-0 lg:col-span-7">
          <RecentBlocks className="flex-1" />
        </div>
        <div {...rise(6)} className="rise flex min-w-0 lg:col-span-5">
          <InsightsCard className="flex-1" />
        </div>
      </div>
    </>
  )
}
