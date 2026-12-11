"use client"

import { useQueries } from "@tanstack/react-query"
import Link from "next/link"
import { useRouter } from "next/navigation"
import { ChevronRightIcon } from "lucide-react"
import { animate, motion } from "motion/react"
import { useEffect, useMemo, useRef, useState } from "react"

import { RollingNumber } from "@/components/motion/rolling-number"

import { ErrorState, TimeAgo } from "@/components/app/bits"
import { PageHeader } from "@/components/app/page-header"
import { Badge } from "@/components/ui/badge"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Skeleton } from "@/components/ui/skeleton"
import { formatCount } from "@/lib/format"
import { environmentLabel } from "@/lib/projects"
import { executionsQueryOptions, useApprovals, useProjects } from "@/lib/queries"
import type { Project } from "@/lib/types"
import { cn } from "@/lib/utils"

export function ProjectsScreen() {
  const projects = useProjects()
  const list = useMemo(() => projects.data ?? [], [projects.data])

  // The latest 100 requests per project: its total, its latest, and its last two weeks by day.
  const runs = useQueries({ queries: list.map((p) => executionsQueryOptions({ projectId: p.id, limit: 100 })) })
  const pending = useApprovals({ status: "PENDING", limit: 100 })
  const waiting = useMemo(() => {
    const byProject = new Map<string, number>()
    for (const a of pending.data?.data ?? []) byProject.set(a.project_id, (byProject.get(a.project_id) ?? 0) + 1)
    return byProject
  }, [pending.data])

  return (
    <>
      <PageHeader
        title="Projects"
        description="A project is one agent. Its API key tells Aegis which agent sent each request."
      />

      {projects.isPending ? (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3" aria-busy="true">
          {Array.from({ length: 3 }, (_, i) => (
            <Skeleton key={i} className="h-[13.5rem] rounded-[16px]" />
          ))}
        </div>
      ) : projects.error ? (
        <ErrorState error={projects.error} onRetry={() => void projects.refetch()} title="Couldn’t load projects" />
      ) : list.length === 0 ? (
        <Empty className="border border-hairline bg-surface">
          <EmptyHeader>
            <EmptyTitle className="type-title">No projects yet</EmptyTitle>
            <EmptyDescription>
              Each agent gets its own project and API key. Its requests then show up in Requests.
            </EmptyDescription>
          </EmptyHeader>
        </Empty>
      ) : (
        <ul className="stagger grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {list.map((p, i) => {
            const r = runs[i]
            return (
              <li key={p.id} className="rise min-w-0" style={{ "--i": i } as React.CSSProperties}>
                <ProjectCard
                  project={p}
                  total={r?.data?.total}
                  lastAt={r?.data?.data[0]?.createdAt}
                  loading={Boolean(r?.isPending)}
                  waiting={pending.data ? (waiting.get(p.id) ?? 0) : undefined}
                  days={r?.data ? byDay(r.data.data.map((e) => e.createdAt), r.data.data.length >= 100) : undefined}
                />
              </li>
            )
          })}
        </ul>
      )}
    </>
  )
}

function ProjectCard({
  project,
  total,
  lastAt,
  loading,
  waiting,
  days,
}: {
  project: Project
  total?: number
  lastAt?: string
  loading: boolean
  waiting?: number
  days?: DayCount[]
}) {
  const href = `/dashboard/projects/${encodeURIComponent(project.id)}`
  return (
    // The name is the link; its ::after covers the card, so the whole card is
    // one target while a screen reader hears only the name.
    <article className="card-live group flex h-full flex-col gap-5 rounded-[16px] bg-surface p-5 ring-1 ring-hairline has-[a:focus-visible]:ring-2 has-[a:focus-visible]:ring-ink sm:p-6">
      <div className="flex flex-col gap-1.5">
        <div className="flex items-start justify-between gap-3">
          <h2 className="min-w-0 type-title text-ink">
            <Link
              href={href}
              className="block truncate outline-none after:absolute after:inset-0 after:rounded-[16px] after:content-['']"
            >
              {project.name}
            </Link>
          </h2>
          <Badge variant="muted" size="md" className="shrink-0">
            {environmentLabel(project.environment)}
          </Badge>
        </div>
        <p className={cn("line-clamp-2 type-small", project.description ? "text-body" : "text-muted-ink")}>
          {project.description || "No description yet."}
        </p>
      </div>

      <ActivityStrip days={days} name={project.name} href={href} />

      <dl className="mt-auto grid grid-cols-3 gap-3 border-t border-hairline pt-4">
        <div className="flex min-w-0 flex-col gap-1">
          <dt className="type-small text-muted-ink">Requests</dt>
          <dd className="text-[0.9375rem] font-medium text-ink tabular-nums">
            {loading ? <Skeleton className="mt-1 h-4 w-10 rounded-full" /> : formatCount(total ?? 0)}
          </dd>
        </div>
        <div className="flex min-w-0 flex-col gap-1">
          <dt className="type-small text-muted-ink">Latest</dt>
          <dd className="truncate leading-[1.4rem]">
            {loading ? (
              <Skeleton className="mt-1 h-4 w-14 rounded-full" />
            ) : lastAt ? (
              <TimeAgo value={lastAt} className="text-ink" />
            ) : (
              <span className="type-small text-muted-ink">None yet</span>
            )}
          </dd>
        </div>
        <div className="flex min-w-0 flex-col gap-1">
          <dt className="type-small text-muted-ink">Waiting</dt>
          <dd className="text-[0.9375rem] font-medium tabular-nums">
            {waiting === undefined ? (
              <Skeleton className="mt-1 h-4 w-6 rounded-full" />
            ) : waiting > 0 ? (
              // Above the card's link layer, so it opens this project’s queue.
              <Link
                href={`/dashboard/approvals?project=${encodeURIComponent(project.id)}`}
                className="relative z-10 rounded-[6px] text-held-ink underline decoration-held/50 underline-offset-4 hover:decoration-held-ink"
                aria-label={`${waiting} held ${waiting === 1 ? "call" : "calls"} waiting in ${project.name}`}
              >
                {waiting}
              </Link>
            ) : (
              <span className="text-muted-ink">0</span>
            )}
          </dd>
        </div>
      </dl>

      <div className="flex items-center justify-between gap-3 type-small text-muted-ink">
        <span className="truncate">{project.provider}</span>
        <ChevronRightIcon aria-hidden="true" className="size-4 shrink-0 transition-transform group-hover:translate-x-0.5" />
      </div>
    </article>
  )
}

interface DayCount {
  day: number
  /** null: older than the requests loaded, so unknown rather than zero. */
  count: number | null
}

const DAY = 86_400_000

/** Requests per day for the last 14 days, oldest first. When the page of requests is full, days before the oldest one are unknown. */
function byDay(times: string[], truncated: boolean): DayCount[] {
  const today = new Date()
  today.setHours(0, 0, 0, 0)
  const start = today.getTime() - 13 * DAY
  const parsed = times.map((t) => Date.parse(t)).filter((t) => !Number.isNaN(t))
  const oldest = parsed.length ? Math.min(...parsed) : start
  const counts: DayCount[] = Array.from({ length: 14 }, (_, i) => ({
    day: start + i * DAY,
    count: truncated && start + (i + 1) * DAY <= oldest ? null : 0,
  }))
  for (const at of parsed) {
    if (at < start) continue
    const c = counts[Math.min(13, Math.floor((at - start) / DAY))]
    c.count = (c.count ?? 0) + 1
  }
  return counts
}

const dayLabel = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" })

/** The tag rides from bar to bar on the same calm spring as the Requests per day chart. */
const RIDE = { type: "spring", stiffness: 380, damping: 26, mass: 0.7 } as const
const STRIP_H = 36
const LANE = 16

/**
 * Fourteen thin bars: how busy this agent was each day, from its latest 100
 * requests. Behaves like Requests per day on the overview: the bar under the
 * pointer turns lime and hops, the one just left fades back through olive, a
 * tag counts to the day's requests, and the caption names the day.
 */
function ActivityStrip({ days, name, href }: { days?: DayCount[]; name: string; href: string }) {
  const router = useRouter()
  const strip = useRef<HTMLDivElement>(null)
  const tag = useRef<HTMLDivElement>(null)
  const [active, setActive] = useState<number | null>(null)

  // the tag lands on each new day with a small squash, then settles
  useEffect(() => {
    const el = tag.current
    if (!el || active === null || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return
    animate(el, { scaleX: [1.12, 0.97, 1], scaleY: [0.86, 1.05, 1] }, { duration: 0.5, ease: [0.22, 1, 0.36, 1] })
  }, [active])

  if (!days) return <Skeleton className="h-[3.25rem] rounded-[8px]" />
  const max = Math.max(1, ...days.map((d) => d.count ?? 0))
  const total = days.reduce((n, d) => n + (d.count ?? 0), 0)
  const last = days.length - 1
  const heightOf = (d: DayCount) => (d.count === null || d.count === 0 ? 0 : Math.max(0.12, d.count / max))

  const move = (clientX: number) => {
    const el = strip.current
    if (!el) return
    const r = el.getBoundingClientRect()
    const t = Math.min(0.9999, Math.max(0, (clientX - r.left) / r.width))
    const i = Math.floor(t * days.length)
    if (i !== active) setActive(i)
  }

  const shown = active === null ? null : days[active]
  const known = shown !== null && shown.count !== null
  // the tag sits just above the lit bar's top
  const tagY = shown ? LANE + STRIP_H * (1 - heightOf(shown)) - 24 : 0
  const caption = !shown
    ? "14 days ago"
    : shown.count === null
      ? `${dayLabel.format(shown.day)}: older than the latest 100`
      : `${active === last ? "Today" : dayLabel.format(shown.day)}: ${shown.count} ${shown.count === 1 ? "request" : "requests"}`

  return (
    <figure className="flex flex-col gap-1.5">
      {/* above the card's link layer, so the bars answer the pointer; a click still opens the project */}
      <div
        className="relative z-10 cursor-pointer"
        style={{ paddingTop: LANE }}
        onPointerMove={(e) => move(e.clientX)}
        onPointerLeave={() => setActive(null)}
        onClick={() => router.push(href)}
      >
        <div
          ref={strip}
          role="img"
          aria-label={`${name}: ${total} of its latest 100 requests came in the last 14 days.`}
          className="flex items-end gap-[3px]"
          style={{ height: STRIP_H }}
        >
          {days.map((d, i) => {
            const lit = active === i
            const hop = active === null ? undefined : lit ? "on" : Math.abs(active - i) === 1 ? "near" : undefined
            return (
              <span
                key={d.day}
                data-hop={d.count ? hop : undefined}
                className={cn(
                  "hop flex-1 rounded-t-[3px] rounded-b-[1px]",
                  d.count === null
                    ? "border-b border-dashed border-hairline-strong"
                    : d.count === 0
                      ? "bg-hairline"
                      : lit
                        ? "bg-signal"
                        : i === last
                          ? "bg-ink"
                          : "bg-[color-mix(in_oklch,var(--ink),transparent_72%)]"
                )}
                style={{
                  height: d.count ? `${heightOf(d) * 100}%` : 2,
                  // lit: quick to lime. Left behind: a slow fade back, passing through olive.
                  transition: lit
                    ? "height .5s var(--ease-out-expo), background-color .16s ease-out"
                    : "height .5s var(--ease-out-expo), background-color .9s cubic-bezier(.4,0,.2,1)",
                }}
              />
            )
          })}
        </div>

        {/* the value tag: always mounted, it rides to each day instead of popping in */}
        <motion.div
          aria-hidden="true"
          className="pointer-events-none absolute top-0 left-0 w-full"
          initial={false}
          animate={{
            x: `${active === null ? (last + 0.5) / days.length * 100 : ((active + 0.5) / days.length) * 100}%`,
            y: tagY,
            opacity: known ? 1 : 0,
          }}
          transition={{ x: RIDE, y: RIDE, opacity: { duration: 0.18 } }}
        >
          <div className="w-fit -translate-x-1/2">
            <div
              ref={tag}
              className="flex h-5 min-w-8 origin-bottom items-center justify-center rounded-full bg-surface px-2 font-mono text-[10.5px] text-ink shadow-float ring-1 ring-hairline"
            >
              <RollingNumber value={shown?.count ?? 0} duration={0.35} firstDuration={0.6} />
            </div>
          </div>
        </motion.div>
      </div>
      <figcaption className="flex justify-between gap-3 type-small text-muted-ink">
        <span key={caption} className={cn("truncate", shown && "caption-in text-ink")}>
          {caption}
        </span>
        <span className={cn("shrink-0 transition-opacity duration-200", active === last && "opacity-0")}>Today</span>
      </figcaption>
    </figure>
  )
}
