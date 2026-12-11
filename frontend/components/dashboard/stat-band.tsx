"use client"

import { useEffect, useMemo, useRef, useState } from "react"
import { animate, motion } from "motion/react"

import { RollingNumber } from "@/components/motion/rolling-number"
import { dayLabel } from "@/components/dashboard/activity-bars"
import { Skeleton } from "@/components/ui/skeleton"
import { formatCost, formatCount, formatClock, formatPercent, parseTime } from "@/lib/format"
import { outcomeMeta } from "@/lib/outcomes"
import type { ExecutionSummary, Kpis, SeriesPoint } from "@/lib/types"
import { cn } from "@/lib/utils"

const W = 112
const H = 32
/** Calm spring: a small overshoot that settles, used by every pointer follower. */
const FOLLOW = { type: "spring", stiffness: 520, damping: 34, mass: 0.6 } as const

/** Pointer x over an element, as an index into `count` evenly spaced slots. */
function useScrub(count: number) {
  const ref = useRef<HTMLDivElement>(null)
  const [index, setIndex] = useState<number | null>(null)
  const move = (clientX: number) => {
    const el = ref.current
    if (!el || count < 1) return
    const r = el.getBoundingClientRect()
    const t = Math.min(1, Math.max(0, (clientX - r.left - 2) / (r.width - 4)))
    setIndex(Math.round(t * (count - 1)))
  }
  return { ref, index, move, clear: () => setIndex(null) }
}

/* ------------------------------------------------------------------ */
/* Visuals                                                             */
/* ------------------------------------------------------------------ */

/**
 * Trend line for the tile. While the pointer is over the tile a dot and a
 * guide follow it along the line (transform only); `active` is the day under it.
 */
function Sparkline({ data, active }: { data: SeriesPoint[]; active: number | null }) {
  const dot = useRef<SVGGElement>(null)
  // each new day under the pointer lands with a small squash, like the bars do
  useEffect(() => {
    const el = dot.current
    if (!el || active === null || matchMedia("(prefers-reduced-motion: reduce)").matches) return
    const a = animate(el, { scaleX: [1.3, 0.9, 1], scaleY: [0.75, 1.12, 1] }, { duration: 0.45, ease: [0.22, 1, 0.36, 1] })
    return () => a.stop()
  }, [active])
  if (data.length < 2) return null
  const max = Math.max(1, ...data.map((d) => d.value))
  const pts = data.map((d, i) => [(i / (data.length - 1)) * (W - 4) + 2, H - 3 - (d.value / max) * (H - 6)] as const)
  const at = pts[active ?? pts.length - 1]
  const on = active !== null
  return (
    <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} aria-hidden="true" className="shrink-0 overflow-visible">
      <motion.polyline
        points={pts.map((p) => p.join(",")).join(" ")}
        fill="none"
        stroke={on ? "var(--ink)" : "var(--dot-neutral)"}
        strokeWidth={1.5}
        strokeLinejoin="round"
        strokeLinecap="round"
        initial={{ pathLength: 0 }}
        animate={{ pathLength: 1 }}
        transition={{ duration: 1.1, ease: [0.16, 1, 0.3, 1], delay: 0.2 }}
        style={{ transition: "stroke .25s" }}
      />
      <motion.g initial={false} animate={{ x: at[0], y: at[1] }} transition={FOLLOW}>
        <motion.line
          y1={-at[1]}
          y2={H - at[1]}
          stroke="var(--hairline-strong)"
          strokeWidth={1}
          initial={false}
          animate={{ opacity: on ? 1 : 0 }}
          transition={{ duration: 0.15 }}
        />
        <g ref={dot} style={{ transformBox: "fill-box", transformOrigin: "center" }}>
        <motion.circle
          initial={false}
          animate={{ r: on ? 4.5 : 3 }}
          transition={{ type: "spring", stiffness: 600, damping: 18 }}
          fill={on ? "var(--signal)" : "var(--ink)"}
          stroke="var(--ink)"
          strokeWidth={on ? 1.5 : 0}
        />
        </g>
      </motion.g>
    </svg>
  )
}

/** Blocked requests per day. Days the loaded requests don't fully cover show a stub, not a guess. */
function BlockedBars({ days, active }: { days: { value: number | null }[]; active: number | null }) {
  const max = Math.max(1, ...days.map((d) => d.value ?? 0))
  const slot = W / days.length
  const bw = Math.max(3, slot - 2.5)
  return (
    <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} aria-hidden="true" className="shrink-0 overflow-visible">
      {days.map((d, i) => {
        const x = i * slot + (slot - bw) / 2
        if (d.value === null) {
          return <rect key={i} x={x} y={H - 2} width={bw} height={2} rx={1} fill="var(--hairline-strong)" />
        }
        const h = d.value === 0 ? 2 : Math.max(3, (d.value / max) * (H - 2))
        const lit = active === i
        const hop = active === null ? undefined : lit ? "on" : Math.abs(active - i) === 1 ? "near" : undefined
        return (
          <g key={i} className="hop" data-hop={hop}>
            <rect
              className="bar"
              style={{ "--i": i } as React.CSSProperties}
              x={x}
              y={H - h}
              width={bw}
              height={h}
              rx={1.5}
              fill={d.value === 0 ? "var(--hairline-strong)" : "var(--blocked)"}
              opacity={active === null || lit ? 1 : 0.35}
            />
          </g>
        )
      })}
    </svg>
  )
}

/** A thin ring that fills to the completed share; a dot rides its end. */
function CompletionRing({ rate, hot }: { rate: number; hot: boolean }) {
  const r = 13
  const share = Math.min(1, Math.max(0, rate / 100))
  const angle = share * Math.PI * 2 - Math.PI / 2
  return (
    // the whole ring springs up a size while the tile is pointed at, then settles back
    <motion.svg
      width={34}
      height={34}
      viewBox="-17 -17 34 34"
      aria-hidden="true"
      className="shrink-0 overflow-visible"
      initial={false}
      animate={{ scale: hot ? 1.14 : 1, rotate: hot ? 8 : 0 }}
      transition={{ type: "spring", stiffness: 520, damping: 12, mass: 0.7 }}
    >
      <circle r={r} fill="none" stroke="var(--hairline)" strokeWidth={4} />
      <motion.circle
        r={r}
        fill="none"
        stroke={hot ? "var(--signal)" : "var(--ink)"}
        strokeWidth={4}
        strokeLinecap="round"
        transform="rotate(-90)"
        initial={{ pathLength: 0 }}
        animate={{ pathLength: share }}
        transition={{ duration: 1.3, ease: [0.16, 1, 0.3, 1], delay: 0.25 }}
        style={{ transition: "stroke .3s" }}
      />
      <motion.circle
        cx={Math.cos(angle) * r}
        cy={Math.sin(angle) * r}
        fill="var(--surface)"
        stroke="var(--ink)"
        strokeWidth={1.5}
        initial={{ r: 0 }}
        animate={{ r: hot ? 3.6 : 2.6 }}
        transition={{ type: "spring", stiffness: 500, damping: 14, delay: hot ? 0 : 1.2 }}
      />
    </motion.svg>
  )
}

/** One dot per recent request, placed by run time; the lime tick is the average. */
function RunTimeStrip({
  runs,
  avg,
  max,
  active,
}: {
  runs: { ms: number }[]
  avg: number
  max: number
  active: number | null
}) {
  const x = (ms: number) => 3 + (Math.min(ms, max) / max) * (W - 6)
  // a fixed scatter so dots don't stack; the same request keeps the same height
  const y = (i: number) => 6 + ((i * 37) % 21)
  return (
    <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} aria-hidden="true" className="shrink-0 overflow-visible">
      <line x1={2} x2={W - 2} y1={H - 1} y2={H - 1} stroke="var(--hairline)" strokeWidth={1} />
      {runs.map((run, i) => (
        <motion.circle
          key={i}
          cx={x(run.ms)}
          cy={y(i)}
          fill={active === i ? "var(--signal)" : "var(--dot-neutral)"}
          stroke={active === i ? "var(--ink)" : "none"}
          strokeWidth={1.5}
          initial={{ r: 0, opacity: 0 }}
          animate={{
            // the pointed dot pops big, the ones beside it in time swell a little
            r: active === i ? 4.5 : active !== null && Math.abs(active - i) === 1 ? 2.6 : 1.8,
            opacity: active === null || Math.abs(active - i) <= 1 ? 1 : 0.4,
          }}
          transition={{ type: "spring", stiffness: 560, damping: 13, delay: active === null ? 0.2 + i * 0.012 : 0 }}
          // lime arrives fast; the dot just left fades back slowly, through olive
          style={{ transition: active === i ? "fill .16s ease-out" : "fill .9s cubic-bezier(.4,0,.2,1)" }}
        />
      ))}
      <motion.line
        x1={x(avg)}
        x2={x(avg)}
        y1={2}
        y2={H - 1}
        stroke="var(--signal-ink)"
        strokeWidth={2}
        strokeLinecap="round"
        initial={{ scaleY: 0 }}
        animate={{ scaleY: 1 }}
        style={{ transformOrigin: `${x(avg)}px ${H}px` }}
        transition={{ type: "spring", stiffness: 300, damping: 16, delay: 0.7 }}
      />
    </svg>
  )
}

/* ------------------------------------------------------------------ */
/* Tile                                                                */
/* ------------------------------------------------------------------ */

function Tile({
  label,
  children,
  foot,
  marker,
  aside,
  ...rest
}: {
  label: string
  children: React.ReactNode
  foot?: React.ReactNode
  marker?: "blocked" | "held"
  aside?: React.ReactNode
} & React.HTMLAttributes<HTMLDivElement>) {
  return (
    <div {...rest} className={cn("card-live card-still flex min-w-0 flex-col gap-3 p-5 sm:p-6", rest.className)}>
      <p className="flex items-center gap-2 type-small text-muted-ink">
        {marker ? (
          <span
            aria-hidden="true"
            className={cn("size-1.5 rounded-full", marker === "blocked" ? "bg-blocked" : "bg-held")}
          />
        ) : null}
        <span className="truncate">{label}</span>
      </p>
      <div className="flex items-end justify-between gap-3">
        <p className="type-metric text-ink">{children}</p>
        {aside}
      </div>
      {foot ? <p className="truncate type-small text-muted-ink">{foot}</p> : null}
    </div>
  )
}

/** A unit after a metric, set smaller so the number leads. */
function Unit({ children }: { children: React.ReactNode }) {
  return <span className="ml-1.5 text-[0.42em] font-normal tracking-normal text-muted-ink">{children}</span>
}

function dayKey(t: number) {
  const d = new Date(t)
  return `${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`
}

const seconds = (ms: number) => Math.round(ms / 100) / 10

/**
 * Four headline numbers in one card, hairlines between them. Each has a small
 * picture built from real data that follows the pointer: the trend line, the
 * blocked bars per day, the completion ring and the run-time strip.
 */
export function StatBand({
  kpis,
  sessions,
  rows = [],
  complete = false,
  loading,
}: {
  kpis?: Kpis
  sessions?: SeriesPoint[]
  /** Recent requests, newest first, for the blocked bars and run-time strip. */
  rows?: ExecutionSummary[]
  /** True when `rows` holds every request in the window, so every day is whole. */
  complete?: boolean
  loading?: boolean
}) {
  const series = sessions && sessions.length > 1 ? sessions : undefined
  const { ref: trendRef, index: trendIndex, move: trendMove, clear: trendClear } = useScrub(series?.length ?? 0)

  // Blocked per day, on the same 14 days as the trend line.
  const blockedDays = useMemo(() => {
    if (!series) return []
    let oldest = Infinity
    const counts = new Map<string, number>()
    for (const e of rows) {
      const t = parseTime(e.createdAt)
      if (!t) continue
      oldest = Math.min(oldest, t)
      if (outcomeMeta(e.outcome).side === "blocked") counts.set(dayKey(t), (counts.get(dayKey(t)) ?? 0) + 1)
    }
    const year = new Date().getFullYear()
    return series.map((p) => {
      const [m, d] = p.date.split("-").map(Number)
      const start = m && d ? new Date(year, m - 1, d).getTime() : NaN
      const covered = complete || oldest < start
      return { date: p.date, value: covered ? (counts.get(p.date) ?? 0) : null }
    })
  }, [series, rows, complete])
  const { ref: blockedRef, index: blockedIndex, move: blockedMove, clear: blockedClear } = useScrub(blockedDays.length)
  const blockedDay = blockedIndex !== null ? blockedDays[blockedIndex] : undefined

  // Run time of the latest requests that report one.
  const runs = useMemo(
    () =>
      rows
        .filter((e) => e.durationMs > 0)
        .slice(0, 48)
        .map((e) => ({ ms: e.durationMs, at: e.createdAt, tool: e.toolsUsed[0] })),
    [rows]
  )
  const runMax = useMemo(() => {
    if (!runs.length) return 1
    const sorted = runs.map((r) => r.ms).sort((a, b) => a - b)
    return Math.max(1, sorted[Math.floor(sorted.length * 0.95)] ?? sorted[sorted.length - 1])
  }, [runs])
  const [runActive, setRunActive] = useState<number | null>(null)
  const runRef = useRef<HTMLDivElement>(null)
  const pickRun = (clientX: number) => {
    const el = runRef.current
    if (!el || !runs.length) return
    const r = el.getBoundingClientRect()
    const ms = ((clientX - r.left - 3) / (r.width - 6)) * runMax
    let best = 0
    runs.forEach((run, i) => {
      if (Math.abs(Math.min(run.ms, runMax) - ms) < Math.abs(Math.min(runs[best].ms, runMax) - ms)) best = i
    })
    setRunActive(best)
  }

  const [ringHot, setRingHot] = useState(false)

  if (loading || !kpis) {
    return (
      <div className="grid grid-cols-2 gap-px overflow-hidden rounded-[16px] bg-hairline ring-1 ring-hairline lg:grid-cols-4">
        {[0, 1, 2, 3].map((i) => (
          <div key={i} className="flex flex-col gap-3 bg-surface p-6">
            <Skeleton className="h-4 w-28" />
            <Skeleton className="h-10 w-24" />
            <Skeleton className="h-4 w-36" />
          </div>
        ))}
      </div>
    )
  }

  const blockedShare = kpis.totalExecutions ? (kpis.blockedExecutions / kpis.totalExecutions) * 100 : 0
  const day = trendIndex !== null && series ? series[trendIndex] : undefined
  const run = runActive !== null ? runs[runActive] : undefined
  const shownMs = run ? run.ms : kpis.avgLatency
  const inSeconds = shownMs >= 1000
  const hasBlockedBars = blockedDays.some((d) => d.value !== null)

  return (
    <section
      aria-label="Totals for this workspace"
      className="grid grid-cols-2 gap-px overflow-hidden rounded-[16px] bg-hairline ring-1 ring-hairline lg:grid-cols-4 [&>*]:bg-surface"
    >
      <Tile
        label={day ? `Requests on ${trendIndex === series!.length - 1 ? "today" : dayLabel(day.date)}` : "Requests checked"}
        onPointerMove={series ? (e) => trendMove(e.clientX) : undefined}
        onPointerLeave={trendClear}
        aside={
          series ? (
            <div ref={trendRef}>
              <Sparkline data={series} active={trendIndex} />
            </div>
          ) : null
        }
        foot={
          day
            ? "Move along the line to read each day"
            : `${formatCount(kpis.activeProjects)} active ${kpis.activeProjects === 1 ? "project" : "projects"}`
        }
      >
        <RollingNumber value={day ? day.value : kpis.totalExecutions} duration={0.45} />
      </Tile>

      <Tile
        label={
          blockedDay && blockedDay.value !== null
            ? `Blocked on ${blockedIndex === blockedDays.length - 1 ? "today" : dayLabel(blockedDay.date)}`
            : "Blocked"
        }
        marker="blocked"
        onPointerMove={hasBlockedBars ? (e) => blockedMove(e.clientX) : undefined}
        onPointerLeave={blockedClear}
        aside={
          hasBlockedBars ? (
            <div ref={blockedRef}>
              <BlockedBars days={blockedDays} active={blockedIndex} />
            </div>
          ) : null
        }
        foot={
          blockedDay
            ? blockedDay.value === null
              ? "Not every request that day is loaded"
              : "Move along the bars to read each day"
            : `${formatPercent(blockedShare)} of requests`
        }
      >
        <RollingNumber
          value={blockedDay && blockedDay.value !== null ? blockedDay.value : kpis.blockedExecutions}
          duration={0.45}
        />
      </Tile>

      <Tile
        label="Completed"
        foot="Ran with no block and no error"
        onPointerEnter={() => setRingHot(true)}
        onPointerLeave={() => setRingHot(false)}
        aside={<CompletionRing rate={kpis.successRate} hot={ringHot} />}
      >
        <RollingNumber
          value={kpis.successRate}
          decimals={Number.isInteger(kpis.successRate) ? 0 : 1}
          suffix="%"
        />
      </Tile>

      <Tile
        label={run ? `Run time${run.tool ? `, ${run.tool}` : ""}` : "Average run time"}
        onPointerMove={runs.length ? (e) => pickRun(e.clientX) : undefined}
        onPointerLeave={() => setRunActive(null)}
        aside={
          runs.length > 2 ? (
            <div ref={runRef}>
              <RunTimeStrip runs={runs} avg={kpis.avgLatency} max={runMax} active={runActive} />
            </div>
          ) : null
        }
        foot={
          run
            ? `Request at ${formatClock(run.at)}. The lime mark is the average`
            : `${formatCount(kpis.tokenUsage)} tokens, ${formatCost(kpis.totalCost)} model spend`
        }
      >
        {inSeconds ? (
          <RollingNumber value={seconds(shownMs)} decimals={1} duration={0.4} />
        ) : (
          <RollingNumber value={Math.round(shownMs)} duration={0.4} />
        )}
        <Unit>{inSeconds ? "s" : "ms"}</Unit>
      </Tile>
    </section>
  )
}
