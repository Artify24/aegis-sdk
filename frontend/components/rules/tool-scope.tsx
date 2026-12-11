"use client"

import { useId, useState } from "react"

import { ErrorState } from "@/components/app/bits"
import { CodePanel } from "@/components/projects/code-panel"
import { Skeleton } from "@/components/ui/skeleton"
import { Switch } from "@/components/ui/switch"
import { formatCount } from "@/lib/format"
import { useToolMix } from "@/lib/queries"
import { allowedToolsSnippet } from "@/lib/rule-reading"
import { cn } from "@/lib/utils"

/**
 * Narrow one run to the tools its task needs. The SDK enforces the list per
 * call to agent.run (allowed_tools), so this card writes the line to paste.
 */
export function ToolScopeCard({ className }: { className?: string }) {
  const id = useId()
  const mix = useToolMix()
  const tools = mix.data ?? []
  // Tools start on, so the code matches what the agents use today.
  const [off, setOff] = useState<ReadonlySet<string>>(() => new Set())
  const allowed = tools.filter((t) => !off.has(t.tool)).map((t) => t.tool)

  const setOn = (tool: string, on: boolean) =>
    setOff((prev) => {
      const next = new Set(prev)
      if (on) next.delete(tool)
      else next.add(tool)
      return next
    })

  return (
    <section
      aria-labelledby={`${id}-title`}
      className={cn("card-live flex min-w-0 flex-col gap-5 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-6", className)}
    >
      <div className="flex max-w-[62ch] flex-col gap-1">
        <h2 id={`${id}-title`} className="type-title text-ink">
          Limit a run to certain tools
        </h2>
        <p className="type-small text-muted-ink">
          Rules cover every run. To narrow one task further, pass the tools it needs to{" "}
          <code className="type-mono text-ink">agent.run</code>, and Aegis refuses a call to any other tool.
        </p>
      </div>

      {mix.isPending ? (
        <div className="grid gap-2 sm:grid-cols-2" aria-busy="true">
          {Array.from({ length: 4 }, (_, i) => (
            <Skeleton key={i} className="h-[3.75rem] rounded-[12px]" />
          ))}
        </div>
      ) : mix.error ? (
        <ErrorState error={mix.error} onRetry={() => void mix.refetch()} title="Couldn’t load your agents' tools" />
      ) : tools.length === 0 ? (
        <p className="rounded-[12px] bg-surface-2 p-4 type-small text-ink">
          Your agents haven’t called a tool yet. Their tools show up here after the first calls.
        </p>
      ) : (
        <fieldset className="min-w-0">
          <legend className="mb-3 type-small text-muted-ink">Tools your agents have called, most used first</legend>
          <ul className="grid gap-2 sm:grid-cols-2">
            {tools.map((t) => {
              const on = !off.has(t.tool)
              const switchId = `${id}-${t.tool}`
              return (
                <li key={t.tool} className="min-w-0">
                  <label
                    htmlFor={switchId}
                    className="flex cursor-pointer items-center justify-between gap-3 rounded-[12px] bg-surface-2 px-3 py-2.5 ring-1 ring-transparent transition-[box-shadow] duration-200 hover:ring-hairline-strong"
                  >
                    <span className="flex min-w-0 flex-col">
                      <span className={cn("truncate type-mono", on ? "text-ink" : "text-muted-ink")}>{t.tool}</span>
                      <span className="type-small text-muted-ink tabular-nums">
                        {formatCount(t.count)} {t.count === 1 ? "call" : "calls"}
                      </span>
                    </span>
                    <Switch id={switchId} checked={on} onCheckedChange={(next) => setOn(t.tool, next)} />
                  </label>
                </li>
              )
            })}
          </ul>
        </fieldset>
      )}

      {tools.length > 0 ? (
        <CodePanel title="Python" code={allowedToolsSnippet(allowed)} copyLabel="Copy code" />
      ) : null}
    </section>
  )
}
