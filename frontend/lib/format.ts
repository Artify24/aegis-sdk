/** Number, time and size formatting shared by every dashboard screen. */

const compact = new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 })
const whole = new Intl.NumberFormat("en")
const money = new Intl.NumberFormat("en", {
  style: "currency",
  currency: "USD",
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
})
const smallMoney = new Intl.NumberFormat("en", {
  style: "currency",
  currency: "USD",
  minimumFractionDigits: 2,
  maximumFractionDigits: 4,
})

export function formatCount(n: number | null | undefined): string {
  const v = Number(n ?? 0)
  return Math.abs(v) >= 10_000 ? compact.format(v) : whole.format(v)
}

export function formatTokens(n: number | null | undefined): string {
  return formatCount(n)
}

export function formatCost(n: number | null | undefined): string {
  const v = Number(n ?? 0)
  if (v > 0 && v < 0.01) return smallMoney.format(v)
  return money.format(v)
}

export function formatPercent(n: number | null | undefined, digits = 1): string {
  const v = Number(n ?? 0)
  return `${v.toFixed(Number.isInteger(v) ? 0 : digits)}%`
}

export function formatDuration(ms: number | null | undefined): string {
  const v = Math.max(0, Number(ms ?? 0))
  if (v > 0 && v < 1) return `${v.toFixed(1)} ms`
  if (v < 1000) return `${Math.round(v)} ms`
  if (v < 60_000) return `${(v / 1000).toFixed(v < 10_000 ? 1 : 0)} s`
  const m = Math.floor(v / 60_000)
  const s = Math.round((v % 60_000) / 1000)
  return s ? `${m}m ${s}s` : `${m}m`
}

/** Countdown for approvals: "4:32", "1h 05m". */
export function formatCountdown(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds))
  if (s >= 3600) {
    const h = Math.floor(s / 3600)
    const m = Math.floor((s % 3600) / 60)
    return `${h}h ${String(m).padStart(2, "0")}m`
  }
  const m = Math.floor(s / 60)
  return `${m}:${String(s % 60).padStart(2, "0")}`
}

function toDate(value: string | number | Date | null | undefined): Date | null {
  if (value === null || value === undefined || value === "") return null
  if (value instanceof Date) return Number.isNaN(value.getTime()) ? null : value
  // The backend stores naive UTC timestamps; treat a bare ISO string as UTC.
  const str = typeof value === "string" && /T\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(value) ? `${value}Z` : value
  const d = new Date(str)
  return Number.isNaN(d.getTime()) ? null : d
}

export function parseTime(value: string | number | Date | null | undefined): number {
  return toDate(value)?.getTime() ?? 0
}

export function timeAgo(value: string | number | Date | null | undefined, now = Date.now()): string {
  const d = toDate(value)
  if (!d) return "never"
  const diff = Math.round((now - d.getTime()) / 1000)
  if (diff < 0) return "just now"
  if (diff < 45) return "just now"
  if (diff < 3600) return `${Math.max(1, Math.round(diff / 60))}m ago`
  if (diff < 86_400) return `${Math.round(diff / 3600)}h ago`
  if (diff < 7 * 86_400) return `${Math.round(diff / 86_400)}d ago`
  return formatDate(d)
}

const dateFmt = new Intl.DateTimeFormat("en", { month: "short", day: "numeric" })
const dateYearFmt = new Intl.DateTimeFormat("en", { month: "short", day: "numeric", year: "numeric" })
const clockFmt = new Intl.DateTimeFormat("en", {
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
})

export function formatDate(value: string | number | Date | null | undefined): string {
  const d = toDate(value)
  if (!d) return "—"
  return d.getFullYear() === new Date().getFullYear() ? dateFmt.format(d) : dateYearFmt.format(d)
}

export function formatClock(value: string | number | Date | null | undefined): string {
  const d = toDate(value)
  return d ? clockFmt.format(d) : "—"
}

/** Full timestamp for tooltips and receipts: "Dec 8, 2026, 14:02:33". */
export function formatTimestamp(value: string | number | Date | null | undefined): string {
  const d = toDate(value)
  if (!d) return "—"
  return `${dateYearFmt.format(d)}, ${clockFmt.format(d)}`
}

/** Shorten an id or hash for tables: "exec_7f3a…91c2". */
export function shortId(id: string | null | undefined, head = 8, tail = 4): string {
  if (!id) return "—"
  if (id.length <= head + tail + 1) return id
  return `${id.slice(0, head)}…${id.slice(-tail)}`
}

/** Ends a reason from the API as a sentence, so it can sit inside UI copy. */
export function sentence(text: string | null | undefined): string {
  const t = (text ?? "").trim()
  if (!t) return ""
  return /[.!?…"')\]]$/.test(t) ? t : `${t}.`
}

export function plural(n: number, one: string, many = `${one}s`): string {
  return `${formatCount(n)} ${n === 1 ? one : many}`
}
