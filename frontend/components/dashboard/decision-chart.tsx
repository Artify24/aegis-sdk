"use client"

import Link from "next/link"
import { useRouter } from "next/navigation"
import { useEffect, useMemo, useRef, useState } from "react"
import { motion } from "motion/react"

import { OutcomeChip, RiskMeter, TimeAgo } from "@/components/app/bits"
import { RollingNumber } from "@/components/motion/rolling-number"
import { StatusChip } from "@/components/status-chip"
import { Segmented } from "@/components/app/segmented"
import { useMinute } from "@/hooks/use-now"
import { formatTimestamp, parseTime } from "@/lib/format"
import { outcomeMeta, riskLabel } from "@/lib/outcomes"
import type { ExecutionSummary, Project } from "@/lib/types"
import { cn } from "@/lib/utils"

/**
 * The decision line, on real data. The summary API has a risk level, not a
 * score, so y is four bands (Low to Critical) and each request gets a stable
 * offset inside its band. Colour and size carry the outcome: allowed is a
 * small grey dot, held an amber ring, blocked the largest red dot.
 */

type Kind = "ran" | "approved" | "held" | "blocked" | "failed" | "quiet"

const BANDS = ["CRITICAL", "HIGH", "MEDIUM", "LOW"] as const

function kindOf(e: ExecutionSummary): Kind {
  if (e.outcome === "SUCCESS") return String(e.approvalStatus).toUpperCase() === "APPROVED" ? "approved" : "ran"
  if (e.outcome === "FAILED") return "failed"
  const side = outcomeMeta(e.outcome).side
  if (side === "held") return "held"
  if (side === "blocked") return "blocked"
  return "quiet"
}

/** Stable 0..1 from an id, so dots don’t jump between renders. */
function hash01(id: string) {
  let h = 2166136261
  for (let i = 0; i < id.length; i++) {
    h ^= id.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  return ((h >>> 0) % 10_000) / 10_000
}

const DRAW_ORDER: Kind[] = ["ran", "quiet", "failed", "approved", "held", "blocked"]

/** Legend order and wording. Each entry's dot matches its mark in the chart. */
const LEGEND: { kind: Kind; label: string; tone: "neutral" | "signal" | "held" | "blocked" | "failed" | "muted"; always?: boolean }[] = [
  { kind: "ran", label: "Ran", tone: "neutral", always: true },
  { kind: "approved", label: "Approved", tone: "signal" },
  { kind: "held", label: "Held", tone: "held", always: true },
  { kind: "blocked", label: "Blocked", tone: "blocked", always: true },
  { kind: "failed", label: "Failed", tone: "failed" },
  { kind: "quiet", label: "No decision", tone: "muted" },
]

function niceTicks(t0: number, t1: number, width: number) {
  const span = t1 - t0
  const hour = 3_600_000
  const day = 24 * hour
  const target = Math.max(2, Math.min(6, Math.floor(width / 120)))
  const steps = span <= 36 * hour ? [1, 2, 3, 6, 12].map((h) => h * hour) : [1, 2, 3, 7, 14].map((d) => d * day)
  const step = steps.find((s) => span / s <= target) ?? steps[steps.length - 1]
  const ticks: number[] = []
  // align to local midnight / hour boundaries
  const first = new Date(t0)
  if (step >= day) first.setHours(0, 0, 0, 0)
  else first.setMinutes(0, 0, 0)
  for (let t = first.getTime(); t <= t1; t += step) if (t >= t0) ticks.push(t)
  const fmt =
    step >= day
      ? new Intl.DateTimeFormat("en", { month: "short", day: "numeric" })
      : new Intl.DateTimeFormat("en", { hour: "2-digit", minute: "2-digit", hour12: false })
  return ticks.map((t) => ({ t, label: fmt.format(t) }))
}

interface Point {
  e: ExecutionSummary
  kind: Kind
  x: number
  y: number
}

export function DecisionChart({
  rows,
  projects,
  className,
}: {
  rows: ExecutionSummary[]
  projects: Project[]
  className?: string
}) {
  const router = useRouter()
  const frame = useRef<HTMLDivElement>(null)
  const minute = useMinute()
  const [w, setW] = useState(0)
  const [view, setView] = useState<"chart" | "list">("chart")
  const [hover, setHover] = useState<Point | null>(null)
  // where the ring and card last were, so they glide from there instead of popping in
  const [last, setLast] = useState<Point | null>(null)
  const [hidden, setHidden] = useState<Set<Kind>>(() => new Set())
  const toggle = (k: Kind) =>
    setHidden((s) => {
      const next = new Set(s)
      if (next.has(k)) next.delete(k)
      else next.add(k)
      return next
    })

  useEffect(() => {
    const el = frame.current
    if (!el) return
    const ro = new ResizeObserver(([entry]) => setW(Math.round(entry.contentRect.width)))
    ro.observe(el)
    return () => ro.disconnect()
  }, [view])

  // Requests that arrive after the first paint drop in with a ripple, so live
  // traffic is visible. Derived while rendering (React's "previous props" pattern).
  // Compared by content, not identity: callers may pass a fresh array every render.
  const sig = useMemo(() => rows.map((r) => r.id).join(","), [rows])
  const [prevSig, setPrevSig] = useState(sig)
  const [fresh, setFresh] = useState<ReadonlySet<string>>(() => new Set())
  if (sig !== prevSig) {
    const before = new Set(prevSig ? prevSig.split(",") : [])
    const added = before.size ? rows.filter((r) => !before.has(r.id)).map((r) => r.id) : []
    setPrevSig(sig)
    // a handful is live traffic; a big batch is a reload, which the normal pop-in covers
    if (added.length && added.length <= 12) setFresh(new Set(added))
  }

  const projectName = useMemo(() => new Map(projects.map((p) => [p.id, p.name])), [projects])
  const narrow = w < 560
  const h = narrow ? 260 : 300
  // Wide charts label the line in a right gutter, clear of the newest dots.
  // Narrow ones can’t spare the width, so the label sits inside, at the left.
  const pad = { l: narrow ? 58 : 66, r: narrow ? 14 : 76, t: 14, b: 30 }

  const counts = useMemo(() => {
    const c: Record<Kind, number> = { ran: 0, approved: 0, held: 0, blocked: 0, failed: 0, quiet: 0 }
    for (const e of rows) c[kindOf(e)] += 1
    return c
  }, [rows])

  const { points, ticks, lineY, endsNow } = useMemo(() => {
    const plotH = h - pad.t - pad.b
    const bh = plotH / 4
    const times = rows.map((e) => parseTime(e.createdAt)).filter(Boolean)
    if (!w || times.length === 0) return { points: [] as Point[], ticks: [], lineY: pad.t + 2 * bh, endsNow: false }
    let t0 = Math.min(...times)
    let t1 = Math.max(...times)
    // under an hour of data: show the last hour so the dots don’t pile up
    if (t1 - t0 < 60 * 60_000) t0 = t1 - 60 * 60_000
    const span = t1 - t0
    t0 -= span * 0.03
    // End at now when the newest request is recent, so the right edge means
    // "now" and a quiet spell shows as empty space. Otherwise end at the data.
    const endsNow = minute !== null && minute + 60_000 - t1 <= span * 0.2
    t1 = endsNow ? Math.max(t1, (minute ?? 0) + 60_000) : t1 + span * 0.03
    const plotW = w - pad.l - pad.r
    const x = (t: number) => pad.l + ((t - t0) / (t1 - t0)) * plotW
    const pts: Point[] = rows.map((e) => {
      const found = BANDS.indexOf(String(e.riskLevel).toUpperCase() as (typeof BANDS)[number])
      const band = found === -1 ? 3 : found
      return {
        e,
        kind: kindOf(e),
        x: x(parseTime(e.createdAt)),
        y: pad.t + band * bh + bh * (0.2 + 0.6 * hash01(e.id)),
      }
    })
    pts.sort((a, b) => DRAW_ORDER.indexOf(a.kind) - DRAW_ORDER.indexOf(b.kind))
    const right = w - pad.r
    const tks = niceTicks(t0, t1, plotW)
      .map((tk) => ({ ...tk, x: x(tk.t) }))
      // keep clear of the "Now" label at the right edge
      .filter((tk) => !endsNow || tk.x < right - 64)
    return { points: pts, ticks: tks, lineY: pad.t + 2 * bh, endsNow }
  }, [rows, w, h, pad.l, pad.r, pad.t, pad.b, minute])

  const onMove = (ev: React.PointerEvent<SVGSVGElement>) => {
    const rect = ev.currentTarget.getBoundingClientRect()
    const px = ev.clientX - rect.left
    const py = ev.clientY - rect.top
    let best: Point | null = null
    // magnetic: the nearest dot within 36px answers, so the pointer never has to land on a 3px dot
    let bestD = 36 * 36
    for (const p of points) {
      if (hidden.has(p.kind)) continue
      const d = (p.x - px) ** 2 + (p.y - py) ** 2
      // exceptions win ties: they’re the dots people hover for
      const bias = p.kind === "ran" ? 1.15 : 1
      if (d * bias < bestD) {
        bestD = d * bias
        best = p
      }
    }
    if (best?.e.id !== hover?.e.id) setHover(best)
    if (best && best.e.id !== last?.e.id) setLast(best)
  }

  const plotH = h - pad.t - pad.b
  const summary =
    `${rows.length} recent requests by risk level. ${counts.ran + counts.approved} ran, ` +
    `${counts.held} held for a person, ${counts.blocked} blocked` +
    (counts.failed ? `, ${counts.failed} failed` : "") +
    "."

  return (
    <section
      aria-labelledby="decision-title"
      className={cn("card-live flex min-w-0 flex-col gap-5 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-6", className)}
    >
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
        <div className="flex min-w-0 flex-col gap-1">
          <h2 id="decision-title" className="type-title text-ink">
            Recent requests
          </h2>
          <p className="type-small text-muted-ink">
            Each dot is one request, placed by its risk level. Held and blocked requests carry colour.
          </p>
        </div>
        <Segmented
          value={view}
          onValueChange={setView}
          label="Show requests as"
          options={[
            { value: "chart", label: "Chart" },
            { value: "list", label: "List" },
          ]}
        />
      </div>

      <ul className="flex flex-wrap items-center gap-x-3 gap-y-2" aria-label="Totals. Press one to hide or show it in the chart">
        {LEGEND.filter((item) => item.always || counts[item.kind] > 0).map((item) => {
          const off = hidden.has(item.kind)
          return (
            <li key={item.kind}>
              <button
                type="button"
                aria-pressed={!off}
                onClick={() => toggle(item.kind)}
                disabled={view !== "chart"}
                className={cn(
                  "flex items-center gap-2 rounded-full py-0.5 pr-2 transition-[opacity,scale] duration-500 ease-(--spring-pop) active:scale-95 active:duration-100 disabled:cursor-default",
                  off && "opacity-40"
                )}
              >
                <StatusChip tone={item.tone}>{item.label}</StatusChip>
                <span className={cn("type-mono text-ink", off && "line-through decoration-hairline-strong")}>
                  <RollingNumber value={counts[item.kind]} />
                </span>
              </button>
            </li>
          )
        })}
      </ul>

      {view === "chart" ? (
        <div ref={frame} className="relative w-full" style={{ height: h }}>
          {w > 0 ? (
            <svg
              width={w}
              height={h}
              viewBox={`0 0 ${w} ${h}`}
              role="img"
              aria-label={summary}
              className="block cursor-crosshair touch-pan-y select-none"
              onPointerMove={onMove}
              onPointerLeave={() => setHover(null)}
              onClick={() => {
                if (hover) router.push(`/dashboard/requests/${encodeURIComponent(hover.e.id)}?project=${encodeURIComponent(hover.e.projectId)}`)
              }}
            >
              {/* risk bands */}
              {BANDS.map((b, i) => {
                const top = pad.t + (i * plotH) / 4
                return (
                  <g key={b}>
                    {i > 0 && i !== 2 ? (
                      <line x1={pad.l} x2={w - pad.r} y1={top} y2={top} stroke="var(--hairline)" strokeWidth={1} />
                    ) : null}
                    <text
                      x={pad.l - 12}
                      y={top + plotH / 8 + 4}
                      textAnchor="end"
                      className="fill-muted-ink text-[11px]"
                    >
                      {riskLabel(b)}
                    </text>
                  </g>
                )
              })}
              <line x1={pad.l} x2={w - pad.r} y1={pad.t + plotH} y2={pad.t + plotH} stroke="var(--hairline)" strokeWidth={1} />

              {/* time axis */}
              <g aria-hidden="true">
                {ticks.map((tk) => (
                  <text
                    key={tk.t}
                    x={tk.x}
                    y={h - 8}
                    textAnchor={tk.x > w - pad.r - 28 ? "end" : "middle"}
                    className="fill-muted-ink font-mono text-[10px]"
                  >
                    {tk.label}
                  </text>
                ))}
                {endsNow ? (
                  <text x={w - pad.r} y={h - 8} textAnchor="end" className="fill-muted-ink font-mono text-[10px]">
                    Now
                  </text>
                ) : null}
              </g>

              {/* the line between medium and high risk */}
              <line x1={pad.l} x2={w - pad.r} y1={lineY} y2={lineY} stroke="var(--ink)" strokeWidth={1.5} />

              {/* crosshair: two hairlines that glide with the pointer's dot */}
              {last ? (
                <g aria-hidden="true" pointerEvents="none">
                  <motion.line
                    x1={0}
                    x2={0}
                    y1={pad.t}
                    y2={pad.t + plotH}
                    stroke="var(--hairline-strong)"
                    strokeDasharray="3 3"
                    initial={false}
                    animate={{ x: last.x, opacity: hover ? 1 : 0 }}
                    transition={{ x: GLIDE, opacity: { duration: 0.2 } }}
                  />
                  <motion.line
                    x1={pad.l}
                    x2={w - pad.r}
                    y1={0}
                    y2={0}
                    stroke="var(--hairline-strong)"
                    strokeDasharray="3 3"
                    initial={false}
                    animate={{ y: last.y, opacity: hover ? 1 : 0 }}
                    transition={{ y: GLIDE, opacity: { duration: 0.2 } }}
                  />
                </g>
              ) : null}

              <g className="dc-dots" data-dim={hover ? "" : undefined}>
                {points.map((p) => (
                  <Dot
                    key={p.e.id}
                    p={p}
                    off={hidden.has(p.kind)}
                    fresh={fresh.has(p.e.id)}
                    delay={w ? Math.round(((p.x - pad.l) / Math.max(1, w - pad.l - pad.r)) * 650) : 0}
                  />
                ))}
              </g>

              {/* a soft ring spreads from each request that just arrived */}
              <g aria-hidden="true" pointerEvents="none">
                {points
                  .filter((p) => fresh.has(p.e.id) && !hidden.has(p.kind))
                  .map((p) => (
                    <circle
                      key={`ripple-${p.e.id}`}
                      className="dc-ripple"
                      cx={p.x}
                      cy={p.y}
                      r={DOT[p.kind].r + 2}
                      stroke={p.kind === "ran" || p.kind === "quiet" ? "var(--ink)" : p.kind === "held" ? "var(--held-ring)" : DOT[p.kind].fill}
                    />
                  ))}
              </g>

              {/* the dot under the pointer, drawn again on top and grown with a small bounce */}
              {hover ? (
                <g key={hover.e.id} className="dc-focus" pointerEvents="none">
                  <Dot p={hover} />
                </g>
              ) : null}
              {last ? (
                <motion.g
                  aria-hidden="true"
                  pointerEvents="none"
                  initial={false}
                  animate={{ x: last.x, y: last.y, opacity: hover ? 1 : 0, scale: hover ? 1 : 0.6 }}
                  transition={{ x: GLIDE, y: GLIDE, opacity: { duration: 0.2 }, scale: { type: "spring", stiffness: 500, damping: 18 } }}
                >
                  <circle r={11} fill="none" stroke="var(--ink)" strokeWidth={1.5} />
                </motion.g>
              ) : null}

              {narrow ? (
                <text
                  x={pad.l + 6}
                  y={lineY - 8}
                  stroke="var(--surface)"
                  strokeWidth={5}
                  strokeLinejoin="round"
                  paintOrder="stroke"
                  className="fill-ink text-[11px] font-medium"
                >
                  High risk
                </text>
              ) : (
                <text x={w - pad.r + 10} y={lineY + 4} className="fill-ink text-[11px] font-medium">
                  High risk
                </text>
              )}
            </svg>
          ) : null}

          {last ? <HoverCard p={last} w={w} shown={!!hover} project={projectName.get(last.e.projectId)} /> : null}

          {rows.length === 0 ? (
            <p className="absolute inset-0 grid place-items-center type-small text-muted-ink">
              No requests yet. Run your agent with the SDK and they appear here.
            </p>
          ) : null}
        </div>
      ) : (
        <RequestList rows={rows.slice(0, 40)} projectName={projectName} />
      )}

      <p className="type-small text-muted-ink">
        The latest {rows.length} requests across {projects.length === 1 ? "1 project" : `${Math.min(projects.length, 6)} projects`}.{" "}
        <Link href="/dashboard/requests" className="font-medium text-ink underline decoration-hairline-strong underline-offset-4 hover:decoration-ink">
          Open all requests
        </Link>
      </p>
    </section>
  )
}

const DOT: Record<Kind, { r: number; fill: string; stroke: string; sw: number }> = {
  ran: { r: 3, fill: "var(--dot-neutral)", stroke: "var(--surface)", sw: 1.5 },
  quiet: { r: 3, fill: "var(--surface)", stroke: "var(--dot-neutral)", sw: 1.5 },
  failed: { r: 3.5, fill: "var(--surface)", stroke: "var(--blocked)", sw: 1.5 },
  approved: { r: 4.5, fill: "var(--signal)", stroke: "var(--ink)", sw: 1.5 },
  held: { r: 4.5, fill: "var(--held)", stroke: "var(--held-ring)", sw: 1.75 },
  blocked: { r: 5, fill: "var(--blocked)", stroke: "var(--surface)", sw: 2 },
}

/** One request. Pops in on first paint (left to right, by `delay` ms); fades out when its kind is hidden. */
function Dot({ p, off, delay, fresh }: { p: Point; off?: boolean; delay?: number; fresh?: boolean }) {
  const d = DOT[p.kind]
  return (
    <circle
      cx={p.x}
      cy={p.y}
      r={d.r}
      fill={d.fill}
      stroke={d.stroke}
      strokeWidth={d.sw}
      className={cn("dc-dot", fresh && "dc-new", off && "dc-off")}
      style={delay !== undefined ? ({ "--d": `${delay}ms` } as React.CSSProperties) : undefined}
    />
  )
}

/** Quick but calm: the ring, crosshair and card glide between dots with a small settle. */
const GLIDE = { type: "spring", stiffness: 420, damping: 32, mass: 0.7 } as const

function HoverCard({ p, w, project, shown }: { p: Point; w: number; project?: string; shown: boolean }) {
  const left = p.x > w - 280 ? p.x - 268 : p.x + 18
  const top = Math.max(0, p.y - 40)
  return (
    <motion.div
      role="status"
      className="pointer-events-none absolute top-0 left-0 z-10 flex w-64 flex-col gap-2 rounded-[12px] bg-popover p-3 shadow-float ring-1 ring-hairline"
      initial={false}
      animate={{ x: left, y: top, opacity: shown ? 1 : 0, scale: shown ? 1 : 0.96 }}
      transition={{ x: GLIDE, y: GLIDE, opacity: { duration: 0.18 }, scale: { duration: 0.18 } }}
    >
      <div className="flex items-center justify-between gap-2">
        <OutcomeChip outcome={p.e.outcome} approvalStatus={p.e.approvalStatus} />
        <span className="type-mono text-muted-ink">{formatTimestamp(p.e.createdAt).split(", ").pop()}</span>
      </div>
      <p className="line-clamp-2 type-small text-ink">{p.e.summary || "Agent request"}</p>
      <div className="flex items-center justify-between gap-2">
        <RiskMeter level={p.e.riskLevel} />
        {project ? <span className="truncate type-small text-muted-ink">{project}</span> : null}
      </div>
    </motion.div>
  )
}

function RequestList({ rows, projectName }: { rows: ExecutionSummary[]; projectName: Map<string, string> }) {
  if (rows.length === 0) {
    return <p className="type-small text-muted-ink">No requests yet.</p>
  }
  return (
    <ul className="-mx-2 flex max-h-[300px] flex-col overflow-y-auto">
      {rows.map((e) => (
        <li key={e.id}>
          <Link
            href={`/dashboard/requests/${encodeURIComponent(e.id)}?project=${encodeURIComponent(e.projectId)}`}
            className="grid grid-cols-[5.5rem_1fr_auto] items-center gap-3 rounded-[8px] px-2 py-2 hover:bg-surface-2 sm:grid-cols-[5.5rem_1fr_6rem_5.5rem]"
          >
            <OutcomeChip outcome={e.outcome} approvalStatus={e.approvalStatus} />
            <span className="min-w-0">
              <span className="block truncate type-small text-ink">{e.summary || "Agent request"}</span>
              <span className="block truncate text-xs text-muted-ink">{projectName.get(e.projectId) ?? ""}</span>
            </span>
            <RiskMeter level={e.riskLevel} className="hidden sm:inline-flex" />
            <TimeAgo value={e.createdAt} className="text-right" />
          </Link>
        </li>
      ))}
    </ul>
  )
}
