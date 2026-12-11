"use client"

import { SearchIcon, XIcon } from "lucide-react"
import { useEffect, useRef, useState } from "react"

import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { formatCount } from "@/lib/format"
import { cn } from "@/lib/utils"

/** Controls sit on the canvas, so they take the surface with a hairline edge. */
const CONTROL = "h-9 border-hairline-strong bg-surface data-[size=default]:h-9 dark:bg-surface"

/**
 * A filter as a select. With `anyLabel`, an extra option clears it. Once a
 * value is chosen the trigger reads "Prefix: Value", so it still says what it
 * filters.
 */
export function FilterSelect<T extends string>({
  label,
  value,
  onValueChange,
  options,
  anyLabel,
  prefix,
  className,
}: {
  label: string
  value: T | null
  onValueChange: (value: T | null) => void
  options: ReadonlyArray<{ value: T; label: string }>
  anyLabel?: string
  prefix?: string
  className?: string
}) {
  const items: Array<{ value: T | null; label: string }> = [
    ...(anyLabel ? [{ value: null, label: anyLabel }] : []),
    ...options,
  ]
  const current = options.find((o) => o.value === value)
  return (
    <Select items={items} value={value} onValueChange={(v) => onValueChange((v as T | null) ?? null)}>
      <SelectTrigger aria-label={label} className={cn(CONTROL, "min-w-36", className)}>
        <SelectValue>
          {() =>
            current ? (
              <span className="truncate">
                {prefix ? <span className="text-muted-ink">{prefix}: </span> : null}
                {current.label}
              </span>
            ) : (
              <span className="truncate text-muted-ink">{anyLabel ?? label}</span>
            )
          }
        </SelectValue>
      </SelectTrigger>
      <SelectContent>
        {items.map((item) => (
          <SelectItem key={item.value ?? "__any"} value={item.value}>
            {item.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}

/**
 * Search box that waits for a pause in typing before it reports. Keeps its own
 * text so typing never lags behind a refetch, and picks up outside changes to
 * `value` (filters cleared, the back button) without undoing what was typed.
 */
export function SearchField({
  value,
  onSearch,
  label,
  placeholder,
  className,
  delay = 300,
}: {
  value: string
  onSearch: (value: string) => void
  label: string
  placeholder?: string
  className?: string
  delay?: number
}) {
  const [text, setText] = useState(value)
  const [seen, setSeen] = useState(value)
  const [sent, setSent] = useState<string | null>(null)
  if (value !== seen) {
    setSeen(value)
    // our own report coming back through the URL (maybe trimmed) is not an
    // outside change, so it must not overwrite what is being typed
    if (value.trim() !== (sent ?? "").trim()) setText(value)
  }

  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const onSearchRef = useRef(onSearch)
  useEffect(() => {
    onSearchRef.current = onSearch
  }, [onSearch])
  useEffect(() => () => clearTimeout(timer.current), [])

  const report = (next: string) => {
    setSent(next)
    onSearchRef.current(next)
  }
  const update = (next: string, now = false) => {
    setText(next)
    clearTimeout(timer.current)
    if (now) report(next)
    else timer.current = setTimeout(() => report(next), delay)
  }

  return (
    <div className={cn("relative min-w-0", className)}>
      <SearchIcon
        aria-hidden="true"
        className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-ink"
      />
      <Input
        type="search"
        value={text}
        aria-label={label}
        placeholder={placeholder}
        autoComplete="off"
        spellCheck={false}
        onChange={(e) => update(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter") update(text, true)
          if (e.key === "Escape" && text) {
            e.preventDefault()
            update("", true)
          }
        }}
        className={cn(CONTROL, "pr-9 pl-9 [&::-webkit-search-cancel-button]:hidden")}
      />
      {text ? (
        <button
          type="button"
          aria-label="Clear search"
          onClick={() => update("", true)}
          className="absolute top-1/2 right-1.5 grid size-6 -translate-y-1/2 place-items-center rounded-[6px] text-muted-ink hover:bg-surface-2 hover:text-ink"
        >
          <XIcon aria-hidden="true" className="size-3.5" />
        </button>
      ) : null}
    </div>
  )
}

/** "1–25 of 190 requests" with newer / older buttons. Lists are newest first. */
export function Pager({
  page,
  limit,
  total,
  hasNext,
  onPage,
  noun,
  className,
}: {
  page: number
  limit: number
  total: number
  hasNext: boolean
  onPage: (page: number) => void
  noun: [one: string, many: string]
  className?: string
}) {
  const from = total === 0 ? 0 : (page - 1) * limit + 1
  const to = Math.min(total, page * limit)
  return (
    <div className={cn("flex flex-wrap items-center justify-between gap-3", className)}>
      <p className="type-small text-muted-ink">
        <span className="text-ink tabular-nums">
          {formatCount(from)}–{formatCount(to)}
        </span>{" "}
        of <span className="tabular-nums">{formatCount(total)}</span> {total === 1 ? noun[0] : noun[1]}
      </p>
      {page > 1 || hasNext ? (
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" disabled={page <= 1} onClick={() => onPage(page - 1)}>
            Show newer
          </Button>
          <Button variant="outline" size="sm" disabled={!hasNext} onClick={() => onPage(page + 1)}>
            Show older
          </Button>
        </div>
      ) : null}
    </div>
  )
}
