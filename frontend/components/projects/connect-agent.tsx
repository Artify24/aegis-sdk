"use client"

import Link from "next/link"
import { useEffect, useRef } from "react"

import { CodePanel } from "@/components/projects/code-panel"
import { agentSnippet, envSnippet, INSTALL_COMMAND } from "@/lib/projects"
import type { Project } from "@/lib/types"
import { cn } from "@/lib/utils"

/**
 * The three steps from an empty project to a first request. A real sequence,
 * so the steps are numbered; the numbers are decoration over an <ol>.
 */
export function ConnectAgent({
  project,
  hasRequests,
  className,
}: {
  project: Project
  hasRequests: boolean
  className?: string
}) {
  const ref = useRef<HTMLElement>(null)
  // Links to #quickstart arrive before the project has loaded, so the
  // browser's own jump finds nothing. Scroll once this card exists.
  useEffect(() => {
    if (window.location.hash === "#quickstart") ref.current?.scrollIntoView({ block: "start" })
  }, [])

  const steps = [
    {
      title: "Install the SDK",
      note: "Python 3.10 or newer.",
      panel: <CodePanel title="Terminal" code={INSTALL_COMMAND} copyLabel="Copy the install command" prompt />,
    },
    {
      title: "Set the project key",
      note: "The key you copied when you made the project. Lost it? Rotate it under API keys.",
      panel: <CodePanel title="Terminal" code={envSnippet()} copyLabel="Copy the environment variables" prompt />,
    },
    {
      title: "Wrap your agent",
      note: "Swap in your own tools. Calls a rule holds wait in Approvals until a person decides.",
      panel: <CodePanel title="agent.py" mono code={agentSnippet(project)} copyLabel="Copy the agent code" />,
    },
  ]

  return (
    <section
      ref={ref}
      id="quickstart"
      aria-labelledby="quickstart-title"
      className={cn("card-live flex min-w-0 scroll-mt-20 flex-col gap-6 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-6", className)}
    >
      <div className="flex max-w-[60ch] flex-col gap-1">
        <h2 id="quickstart-title" className="type-title text-ink">
          Connect your agent
        </h2>
        <p className="type-small text-muted-ink">
          {hasRequests
            ? "The setup this project’s agent uses. Follow it again for each new machine."
            : "Three steps. The first request shows up in Requests as soon as your agent runs."}
        </p>
      </div>

      <ol className="flex flex-col gap-6">
        {steps.map((s, i) => (
          <li key={s.title} className="grid grid-cols-[1.75rem_minmax(0,1fr)] gap-x-3 gap-y-3">
            <span
              aria-hidden="true"
              className="flex size-7 items-center justify-center rounded-full type-small text-ink tabular-nums ring-1 ring-hairline-strong"
            >
              {i + 1}
            </span>
            <div className="flex min-w-0 flex-col gap-0.5 pt-[3px]">
              <h3 className="type-small font-medium text-ink">{s.title}</h3>
              <p className="type-small text-muted-ink">{s.note}</p>
            </div>
            <div className="col-span-2 min-w-0 sm:col-span-1 sm:col-start-2">{s.panel}</div>
          </li>
        ))}
      </ol>

      <p className="border-t border-hairline pt-4 type-small text-muted-ink">
        Run it, then{" "}
        <Link
          href={`/dashboard/requests?project=${encodeURIComponent(project.id)}`}
          className="font-medium text-ink underline decoration-hairline-strong underline-offset-4 hover:decoration-ink"
        >
          open Requests
        </Link>{" "}
        to see each request and what Aegis decided.
      </p>
    </section>
  )
}
