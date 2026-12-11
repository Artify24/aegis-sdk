"use client"

import { useMemo, useState } from "react"
import Link from "next/link"
import { AnimatePresence, motion } from "motion/react"
import { ArrowUpRightIcon, ChevronLeftIcon, ChevronRightIcon, Maximize2Icon } from "lucide-react"

import { Segmented } from "@/components/app/segmented"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Skeleton } from "@/components/ui/skeleton"
import { useMinute } from "@/hooks/use-now"
import { formatCount, formatPercent } from "@/lib/format"
import { isHighRisk } from "@/lib/outcomes"
import { useApprovals, useCharts, useKpis, usePolicies, useRiskFeed, useToolMix } from "@/lib/queries"
import { cn } from "@/lib/utils"

type Kind = "needs-you" | "risk" | "activity"
type Part = string | { em: string }
interface Insight {
  id: string
  kind: Kind
  parts: Part[]
  href: string
  action: string
}

const KIND_LABEL: Record<Kind, string> = { "needs-you": "Needs you", risk: "Risk", activity: "Activity" }
const KIND_DOT: Record<Kind, string> = { "needs-you": "bg-held", risk: "bg-blocked", activity: "bg-ink" }

const FILTERS = [
  { value: "all", label: "All" },
  { value: "needs-you", label: "Needs you" },
  { value: "risk", label: "Risk" },
  { value: "activity", label: "Activity" },
] as const
type Filter = (typeof FILTERS)[number]["value"]

const plain = (parts: Part[]) => parts.map((p) => (typeof p === "string" ? p : p.em)).join("")

/** Every insight is read straight from the workspace's own numbers. Nothing is estimated. */
function useInsights() {
  const kpis = useKpis()
  const pending = useApprovals({ status: "PENDING", limit: 20 })
  const risk = useRiskFeed(undefined, 20)
  const tools = useToolMix()
  const charts = useCharts(14)
  const policies = usePolicies()
  // refreshed each minute, so "runs out in" stays current without re-rendering every second
  const now = useMinute()

  const loading = kpis.isPending || pending.isPending || risk.isPending || charts.isPending
  const list = useMemo(() => {
    const out: Insight[] = []

    const held = pending.data?.data ?? []
    const heldTotal = pending.data?.meta.total ?? held.length
    if (heldTotal > 0) {
      const high = held.filter((a) => isHighRisk(a.risk_level)).length
      const soonest = Math.min(...held.map((a) => Date.parse(a.expires_at)).filter((t) => !Number.isNaN(t)))
      const mins = now !== null && Number.isFinite(soonest) ? Math.max(0, Math.round((soonest - now) / 60_000)) : null
      out.push({
        id: "held",
        kind: "needs-you",
        parts: [
          { em: formatCount(heldTotal) },
          heldTotal === 1 ? " call is waiting for a person" : " calls are waiting for a person",
          ...(high > 0 ? [", ", { em: `${high} rated high risk` }] : []),
          ".",
          ...(mins !== null ? [" The first one runs out in ", { em: mins < 1 ? "under a minute" : `${mins} min` }, "."] : []),
        ],
        href: "/dashboard/approvals",
        action: heldTotal === 1 ? "Review the held call" : "Review held calls",
      })
    }

    const k = kpis.data
    if (k && k.totalExecutions > 0 && k.blockedExecutions > 0) {
      out.push({
        id: "blocked-share",
        kind: "risk",
        parts: [
          "Aegis blocked ",
          { em: formatCount(k.blockedExecutions) },
          " of ",
          formatCount(k.totalExecutions),
          " requests, ",
          { em: formatPercent((k.blockedExecutions / k.totalExecutions) * 100) },
          " of everything your agents sent.",
        ],
        href: "/dashboard/requests?outcome=SECURITY_BLOCK",
        action: "See blocked requests",
      })
    }

    const stopped = risk.data ?? []
    if (stopped.length >= 3) {
      const byTool = new Map<string, number>()
      for (const e of stopped) for (const t of new Set(e.toolsUsed)) byTool.set(t, (byTool.get(t) ?? 0) + 1)
      const [tool, n] = [...byTool.entries()].sort((a, b) => b[1] - a[1])[0] ?? []
      if (tool && n && n >= 2) {
        out.push({
          id: "risky-tool",
          kind: "risk",
          parts: [{ em: tool }, " is in ", { em: `${n} of the last ${stopped.length}` }, " blocked or high-risk requests."],
          href: `/dashboard/requests?q=${encodeURIComponent(tool)}`,
          action: `Open ${tool} requests`,
        })
      }
    }

    const rules = policies.data
    if (rules && !rules.some((r) => r.enabled)) {
      out.push({
        id: "no-rules",
        kind: "risk",
        parts: ["No workspace rule is on, so agents rely on the ", { em: "four built-in rules" }, " in the SDK."],
        href: "/dashboard/rules",
        action: "Open rules",
      })
    }

    const days = charts.data?.sessions ?? []
    if (days.length >= 4) {
      const today = days[days.length - 1].value
      const before = days.slice(0, -1)
      const avg = before.reduce((s, d) => s + d.value, 0) / before.length
      if (avg > 0) {
        const diff = ((today - avg) / avg) * 100
        out.push({
          id: "today-vs-avg",
          kind: "activity",
          parts:
            Math.abs(diff) < 10
              ? ["Today looks like a normal day: ", { em: formatCount(today) }, " requests against a daily average of ", formatCount(Math.round(avg)), "."]
              : [
                  "Today has ",
                  { em: formatCount(today) },
                  " requests, ",
                  { em: `${formatPercent(Math.abs(diff), 0)} ${diff > 0 ? "above" : "below"}` },
                  ` the ${before.length}-day daily average of ${formatCount(Math.round(avg))}.`,
                ],
          href: "/dashboard/requests",
          action: "Open requests",
        })
      }
    }

    const mix = tools.data ?? []
    const allCalls = mix.reduce((s, t) => s + t.count, 0)
    if (mix.length >= 2 && allCalls > 0) {
      out.push({
        id: "top-tool",
        kind: "activity",
        parts: [{ em: mix[0].tool }, " is the most used tool, with ", { em: formatPercent((mix[0].count / allCalls) * 100, 0) }, " of all tool calls."],
        href: `/dashboard/requests?q=${encodeURIComponent(mix[0].tool)}`,
        action: "See its requests",
      })
    }

    return out
  }, [kpis.data, pending.data, risk.data, tools.data, charts.data, policies.data, now])

  return { list, loading }
}

/** The insight's words fade up one after another, softly, once per insight. */
function Sentence({ parts, animate = true }: { parts: Part[]; animate?: boolean }) {
  let i = 0
  const words = parts.flatMap((p) => {
    const em = typeof p !== "string"
    const text = em ? p.em : p
    return text.split(/(\s+)/).filter(Boolean).map((w) => ({ w, em, i: /\s/.test(w) ? -1 : i++ }))
  })
  return (
    <p className="type-body-lg leading-[1.45] text-body">
      {words.map((t, k) =>
        t.i < 0 ? (
          t.w
        ) : (
          <motion.span
            key={k}
            className={cn("inline-block", t.em && "font-semibold text-ink")}
            initial={animate ? { opacity: 0, y: 6, filter: "blur(4px)" } : false}
            animate={{ opacity: 1, y: 0, filter: "blur(0px)" }}
            transition={{ duration: 0.45, delay: 0.06 + t.i * 0.022, ease: [0.16, 1, 0.3, 1] }}
          >
            {t.w}
          </motion.span>
        )
      )}
    </p>
  )
}

function KindChip({ kind }: { kind: Kind }) {
  return (
    <span className="inline-flex w-fit items-center gap-1.5 rounded-full bg-surface px-2.5 py-0.5 type-small text-ink ring-1 ring-hairline">
      <span aria-hidden="true" className={cn("size-1.5 rounded-full", KIND_DOT[kind])} />
      {KIND_LABEL[kind]}
    </span>
  )
}

/**
 * "What stands out": one plain-English finding at a time from the workspace's
 * approvals, requests, tools and rules, with the place to act on it. Step
 * through them, filter by kind, or open them all at once.
 */
export function InsightsCard({ className }: { className?: string }) {
  const { list, loading } = useInsights()
  const [filter, setFilter] = useState<Filter>("all")
  const [index, setIndex] = useState(0)
  const [dir, setDir] = useState(1)
  const [open, setOpen] = useState(false)

  const shown = filter === "all" ? list : list.filter((x) => x.kind === filter)
  const at = shown.length ? Math.min(index, shown.length - 1) : 0
  const current = shown[at]
  const go = (step: number) => {
    if (shown.length < 2) return
    setDir(step)
    setIndex((at + step + shown.length) % shown.length)
  }

  return (
    <section
      aria-labelledby="insights-title"
      className={cn("card-live flex min-w-0 flex-col gap-5 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-6", className)}
    >
      <div className="flex items-start justify-between gap-4">
        <div className="flex flex-col gap-1">
          <h2 id="insights-title" className="type-title text-ink">
            What stands out
          </h2>
          <p className="type-small text-muted-ink">Read from your approvals, requests, tools and rules.</p>
        </div>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="Show every insight"
          disabled={!list.length}
          onClick={() => setOpen(true)}
        >
          <Maximize2Icon />
        </Button>
      </div>

      <Segmented
        label="Show insights about"
        value={filter}
        onValueChange={(v) => {
          setFilter(v)
          setIndex(0)
          setDir(1)
        }}
        options={FILTERS}
      />

      {loading ? (
        <Skeleton className="min-h-[9.5rem] flex-1 rounded-[14px]" />
      ) : !current ? (
        <div className="flex min-h-[9.5rem] flex-1 items-center rounded-[14px] bg-surface-2 px-5 py-4">
          <p className="type-small text-muted-ink">
            {list.length
              ? "Nothing of this kind right now."
              : "Nothing stands out yet. Findings show up here once your agents send requests."}
          </p>
        </div>
      ) : (
        <div className="relative flex min-h-[9.5rem] flex-1 flex-col [perspective:900px]" aria-live="polite">
          <AnimatePresence mode="popLayout" initial={false} custom={dir}>
            <motion.div
              key={`${filter}:${current.id}`}
              custom={dir}
              variants={{
                enter: (d: number) => ({ opacity: 0, y: d * 18, rotateX: d * -8, scale: 0.98 }),
                center: { opacity: 1, y: 0, rotateX: 0, scale: 1 },
                exit: (d: number) => ({ opacity: 0, y: d * -14, rotateX: d * 10, scale: 0.97, filter: "blur(6px)" }),
              }}
              initial="enter"
              animate="center"
              exit="exit"
              transition={{ duration: 0.5, ease: [0.16, 1, 0.3, 1] }}
              className="flex min-h-[9.5rem] flex-1 origin-bottom flex-col justify-between gap-4 rounded-[14px] bg-signal-wash px-5 py-5"
            >
              <div className="flex flex-col gap-2.5">
                <KindChip kind={current.kind} />
                <Sentence parts={current.parts} />
              </div>
              <Link
                href={current.href}
                className="group inline-flex w-fit items-center gap-1 type-small font-medium text-ink underline-offset-4 hover:underline"
              >
                {current.action}
                <ArrowUpRightIcon
                  aria-hidden="true"
                  className="size-3.5 transition-transform duration-200 group-hover:translate-x-0.5 group-hover:-translate-y-0.5"
                />
              </Link>
            </motion.div>
          </AnimatePresence>
        </div>
      )}

      <div className="flex items-center justify-between gap-3">
        <p className="type-small text-muted-ink tabular-nums">
          {shown.length ? `${at + 1} of ${shown.length}` : "0 of 0"}
        </p>
        <div className="flex items-center gap-1">
          <Button variant="outline" size="icon-sm" aria-label="Previous insight" disabled={shown.length < 2} onClick={() => go(-1)}>
            <ChevronLeftIcon />
          </Button>
          <Button variant="outline" size="icon-sm" aria-label="Next insight" disabled={shown.length < 2} onClick={() => go(1)}>
            <ChevronRightIcon />
          </Button>
        </div>
      </div>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sm:max-w-3xl">
          <DialogHeader>
            <DialogTitle className="type-title">What stands out</DialogTitle>
            <DialogDescription>Every finding at once, read from this workspace’s own numbers.</DialogDescription>
          </DialogHeader>
          <ul className="grid max-h-[70svh] gap-3 overflow-y-auto sm:grid-cols-2">
            {list.map((x, i) => (
              <motion.li
                key={x.id}
                initial={{ opacity: 0, y: 12 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ duration: 0.5, delay: 0.12 + i * 0.05, ease: [0.16, 1, 0.3, 1] }}
                className="flex flex-col justify-between gap-3 rounded-[14px] bg-surface-2 p-4 ring-1 ring-hairline"
              >
                <div className="flex flex-col gap-2">
                  <KindChip kind={x.kind} />
                  <p className="type-body text-body">
                    {x.parts.map((p, k) =>
                      typeof p === "string" ? (
                        p
                      ) : (
                        <span key={k} className="font-semibold text-ink">
                          {p.em}
                        </span>
                      )
                    )}
                  </p>
                </div>
                <Link
                  href={x.href}
                  onClick={() => setOpen(false)}
                  className="inline-flex w-fit items-center gap-1 type-small font-medium text-ink underline-offset-4 hover:underline"
                  aria-label={`${x.action}: ${plain(x.parts)}`}
                >
                  {x.action}
                  <ArrowUpRightIcon aria-hidden="true" className="size-3.5" />
                </Link>
              </motion.li>
            ))}
          </ul>
        </DialogContent>
      </Dialog>
    </section>
  )
}
