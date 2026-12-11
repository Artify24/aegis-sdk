"use client"

import { useEffect, useMemo, useRef, useState } from "react"
import { animate, motion } from "motion/react"

import { RollingNumber } from "@/components/motion/rolling-number"
import { formatCount } from "@/lib/format"
import type { SeriesPoint } from "@/lib/types"
import { cn } from "@/lib/utils"

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

/** "12-07" from the analytics API to "Dec 7". */
export function dayLabel(mmdd: string) {
  const [m, d] = mmdd.split("-").map(Number)
  if (!m || !d) return mmdd
  return `${MONTHS[m - 1]} ${d}`
}

function niceMax(v: number) {
  if (v <= 4) return 4
  const pow = 10 ** Math.floor(Math.log10(v))
  const n = v / pow
  const step = n <= 1 ? 1 : n <= 2 ? 2 : n <= 2.5 ? 2.5 : n <= 5 ? 5 : 10
  return step * pow
}

/** Column with a 4px rounded data end, square at the baseline. */
function columnPath(x: number, y: number, w: number, h: number) {
  const r = Math.min(4, w / 2, h)
  if (h <= 0) return `M${x},${y}H${x + w}`
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`
}

/** The tag rides from bar to bar on a calm spring: a little overshoot, then it settles. */
const RIDE = { type: "spring", stiffness: 380, damping: 26, mass: 0.7 } as const
const MIN_H = 176
const TAG_W = 64

export type DayOutcome = { blocked: number; held: number }

function Readout({
  label,
  value,
  note,
  tone,
}: {
  label: string
  value: number | null
  note?: React.ReactNode
  tone?: "blocked" | "held"
}) {
  return (
    <div className="flex min-w-0 flex-col gap-1 rounded-[12px] bg-surface-2 px-3.5 py-2.5">
      <p className="flex items-center gap-1.5 truncate type-small text-muted-ink">
        {tone ? (
          <span aria-hidden="true" className={cn("size-1.5 rounded-full", tone === "blocked" ? "bg-blocked" : "bg-held")} />
        ) : null}
        {label}
      </p>
      <p className="text-[1.375rem] leading-none font-medium tracking-[-0.03em] text-ink tabular-nums">
        {value === null ? <span className="text-muted-ink">–</span> : <RollingNumber value={value} duration={0.45} firstDuration={0.9} />}
      </p>
      {note ? <p className="truncate font-mono text-[11px] text-muted-ink">{note}</p> : null}
    </div>
  )
}

/**
 * Requests per day. Pointing at a day lights its bar lime; the bar you just
 * left fades back through olive, so a soft trail follows the pointer. A tag
 * rides above the lit bar and counts to its value, and the three boxes above
 * the chart switch to that day. Letting go settles back on today.
 */
export function ActivityBars({
  data,
  unit = "requests",
  detail,
}: {
  data: SeriesPoint[]
  unit?: string
  /** Blocked and held counts for a day, or null when that day isn't fully loaded. */
  detail?: (point: SeriesPoint) => DayOutcome | null
}) {
  const frame = useRef<HTMLDivElement>(null)
  const [size, setSize] = useState({ w: 0, h: MIN_H })
  const [active, setActive] = useState<number | null>(null)
  const tag = useRef<HTMLDivElement>(null)

  // the tag lands on each new day with a small squash, then settles
  useEffect(() => {
    const el = tag.current
    if (!el || active === null || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return
    animate(el, { scaleX: [1.12, 0.97, 1], scaleY: [0.86, 1.05, 1] }, { duration: 0.5, ease: [0.22, 1, 0.36, 1] })
  }, [active])

  // Fills whatever height its card has left (the svg is absolute, so it never
  // props the card open itself), never shorter than MIN_H.
  useEffect(() => {
    const el = frame.current
    if (!el) return
    const ro = new ResizeObserver(([entry]) =>
      setSize({
        w: Math.round(entry.contentRect.width),
        h: Math.max(MIN_H, Math.round(entry.contentRect.height)),
      })
    )
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  const { w, h } = size
  const pad = { l: 34, r: 6, t: 30, b: 26 }
  const max = useMemo(() => niceMax(Math.max(0, ...data.map((d) => d.value))), [data])
  const plotW = Math.max(0, w - pad.l - pad.r)
  const plotH = h - pad.t - pad.b
  const slot = data.length ? plotW / data.length : 0
  const barW = Math.max(4, Math.min(26, slot - 8))
  const y = (v: number) => pad.t + plotH - (v / max) * plotH
  const labelEvery = Math.max(1, Math.ceil(data.length / Math.max(1, Math.floor(plotW / 56))))
  const last = data.length - 1
  const focus = active ?? last
  const shown = data[focus]
  const prev = focus > 0 ? data[focus - 1] : undefined
  const outcome = shown && detail ? detail(shown) : null
  const change = shown && prev && prev.value > 0 ? ((shown.value - prev.value) / prev.value) * 100 : null
  const when = focus === last ? "Today" : shown ? dayLabel(shown.date) : ""

  const summary = data.length
    ? `Requests per day, ${dayLabel(data[0].date)} to ${dayLabel(data[last].date)}. Today: ${formatCount(data[last].value)}.`
    : "No data"

  const tagX = shown ? Math.min(Math.max(0, pad.l + focus * slot + slot / 2 - TAG_W / 2), Math.max(0, w - TAG_W)) : 0
  const tagY = shown ? Math.max(0, y(shown.value) - 30) : 0

  return (
    <div className="flex flex-1 flex-col gap-4">
      <div className="grid grid-cols-3 gap-2" aria-hidden="true">
        <Readout
          label={`${when} ${unit}`}
          value={shown ? shown.value : null}
          note={
            change === null ? (
              "no day before"
            ) : (
              <span className={change >= 0 ? "text-ink" : undefined}>
                {change >= 0 ? "↑" : "↓"} {Math.abs(change).toFixed(0)}% vs day before
              </span>
            )
          }
        />
        <Readout
          label="Blocked"
          tone="blocked"
          value={outcome ? outcome.blocked : null}
          note={outcome ? (shown && shown.value ? `${((outcome.blocked / shown.value) * 100).toFixed(0)}% of the day` : "none that day") : "day not fully loaded"}
        />
        <Readout
          label="Held"
          tone="held"
          value={outcome ? outcome.held : null}
          note={outcome ? "waited for a person" : "day not fully loaded"}
        />
      </div>

      <div ref={frame} className="relative min-h-[176px] w-full flex-1" onPointerLeave={() => setActive(null)}>
        {w > 0 ? (
          <svg
            width={w}
            height={h}
            viewBox={`0 0 ${w} ${h}`}
            role="img"
            aria-label={summary}
            className="absolute inset-x-0 top-0 block"
          >
            {[0, max / 2, max].map((v) => (
              <g key={v}>
                <line x1={pad.l} x2={w - pad.r} y1={y(v)} y2={y(v)} stroke="var(--hairline)" strokeWidth={1} />
                <text x={pad.l - 8} y={y(v) + 3.5} textAnchor="end" className="fill-muted-ink font-mono text-[10px]">
                  {formatCount(v)}
                </text>
              </g>
            ))}

            {data.map((d, i) => {
              const x = pad.l + i * slot + (slot - barW) / 2
              const top = y(d.value)
              const isToday = i === last
              const lit = focus === i
              // lit: quick to lime. Left behind: a slow fade back, passing through olive.
              const fill = lit ? "var(--signal)" : isToday ? "var(--ink)" : "var(--dot-neutral)"
              // only while pointing: the lit bar hops, its neighbours hop less
              const hop = active === null ? undefined : lit ? "on" : Math.abs(active - i) === 1 ? "near" : undefined
              return (
                <g key={d.date}>
                  <g className="hop" data-hop={hop}>
                  <path
                    d={columnPath(x, top, barW, pad.t + plotH - top)}
                    fill={fill}
                    stroke={lit && isToday ? "var(--ink)" : "none"}
                    strokeWidth={1.5}
                    className="bar"
                    style={
                      {
                        "--i": i,
                        transition: lit
                          ? "d .55s var(--ease-out-expo), fill .16s ease-out"
                          : "d .55s var(--ease-out-expo), fill .9s cubic-bezier(.4,0,.2,1)",
                      } as React.CSSProperties
                    }
                  />
                  </g>
                  {i % labelEvery === last % labelEvery || lit ? (
                    <text
                      x={x + barW / 2}
                      y={h - 8}
                      textAnchor={i === last ? "end" : "middle"}
                      className={lit ? "fill-ink font-mono text-[10px] font-medium" : "fill-muted-ink font-mono text-[10px]"}
                      dx={i === last ? barW / 2 : 0}
                    >
                      {i === last ? "Today" : dayLabel(d.date)}
                    </text>
                  ) : null}
                  {/* hit target: the whole slot, taller than the bar */}
                  <rect
                    x={pad.l + i * slot}
                    y={0}
                    width={slot}
                    height={pad.t + plotH}
                    fill="transparent"
                    tabIndex={0}
                    role="img"
                    aria-label={`${dayLabel(d.date)}: ${formatCount(d.value)} ${unit}`}
                    onPointerEnter={() => setActive(i)}
                    onFocus={() => setActive(i)}
                    onBlur={() => setActive(null)}
                    className="outline-none"
                  />
                </g>
              )
            })}
          </svg>
        ) : null}

        {/* The value tag: always mounted, it rides to each day instead of popping in. */}
        {shown ? (
          <motion.div
            aria-hidden="true"
            className="pointer-events-none absolute top-0 left-0 z-10"
            style={{ width: TAG_W }}
            initial={false}
            animate={{ x: tagX, y: tagY }}
            transition={RIDE}
          >
            <div
              ref={tag}
              className="flex h-6 origin-bottom items-center justify-center gap-1 rounded-full bg-surface px-2 font-mono text-[11px] text-ink shadow-float ring-1 ring-hairline"
            >
              <RollingNumber value={shown.value} duration={0.4} firstDuration={0.9} />
              {change !== null ? <span className="text-muted-ink">{change >= 0 ? "↑" : "↓"}</span> : null}
            </div>
          </motion.div>
        ) : null}
        <span role="status" className="sr-only">
          {active !== null && shown
            ? `${dayLabel(shown.date)}: ${formatCount(shown.value)} ${unit}${outcome ? `, ${outcome.blocked} blocked, ${outcome.held} held` : ""}`
            : ""}
        </span>
      </div>
    </div>
  )
}
