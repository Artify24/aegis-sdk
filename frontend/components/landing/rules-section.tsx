"use client"

import { useId, useState } from "react"

import { StatusChip } from "@/components/landing/status-chip"
import { Switch } from "@/components/ui/switch"

const rules: { text: string; tone: "held" | "blocked"; effect: string }[] = [
  {
    text: "Refunds over $500 need approval from finance.",
    tone: "held",
    effect: "Needs a person",
  },
  {
    text: "Never send customer data to an address outside acme.example.",
    tone: "blocked",
    effect: "Blocks",
  },
  {
    text: "Changes to the production database need approval.",
    tone: "held",
    effect: "Needs a person",
  },
  {
    text: "Block any request to read another user’s personal data.",
    tone: "blocked",
    effect: "Blocks",
  },
]

const tools = ["lookup_customer", "refund_payment", "send_email", "export_csv"]

export function RulesSection() {
  const [enabled, setEnabled] = useState<Record<string, boolean>>({
    lookup_customer: true,
    refund_payment: true,
    send_email: false,
    export_csv: false,
  })
  const id = useId()
  const allowed = tools.filter((t) => enabled[t])

  return (
    <section
      id="rules"
      aria-labelledby="rules-title"
      className="flex min-h-[100svh] scroll-mt-16 items-center py-24"
    >
      <div className="shell grid gap-12 lg:grid-cols-12 lg:gap-6">
        <div className="flex flex-col gap-6 lg:col-span-5">
          <h2
            id="rules-title"
            className="max-w-[12ch] type-display-lg text-ink"
          >
            Write the rules in plain English
          </h2>
          <p className="max-w-[30rem] type-body-lg text-body">
            Each rule is one line of code. Aegis checks the request against your
            rules before the model plans, and checks the answer again before it
            goes out. You can also limit a single run to the tools it needs.
          </p>
          <pre className="max-w-[30rem] rounded-xl bg-surface px-4 py-3 type-mono break-words whitespace-pre-wrap text-ink ring-1 ring-hairline">
            <span className="text-muted-ink">agent</span>.with_policy(
            <span className="text-held-ink">
              &quot;Refunds over $500 need approval from finance&quot;
            </span>
            )
          </pre>
        </div>

        <div className="lg:col-span-6 lg:col-start-7">
          <div className="card-live rounded-[20px] bg-surface ring-1 ring-hairline">
            <div className="flex items-center justify-between gap-4 px-5 pt-5 sm:px-6">
              <span className="type-small font-medium text-ink">Rules</span>
              <span className="type-mono text-muted-ink">billing-agent</span>
            </div>
            <ul className="mt-3 flex flex-col px-2 sm:px-3">
              {rules.map((rule) => (
                <li
                  key={rule.text}
                  className="flex flex-col gap-2 rounded-xl px-3 py-3 transition-colors duration-200 hover:bg-surface-2 sm:flex-row sm:items-center sm:justify-between sm:gap-6"
                >
                  <span className="type-body text-ink">{rule.text}</span>
                  <StatusChip
                    tone={rule.tone}
                    size="default"
                    className="shrink-0"
                  >
                    {rule.effect}
                  </StatusChip>
                </li>
              ))}
            </ul>

            <div className="mt-3 border-t border-hairline px-5 pt-5 pb-6 sm:px-6">
              <p className="type-small font-medium text-ink">
                Tools for this run
              </p>
              <ul className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-2">
                {tools.map((tool) => {
                  const switchId = `${id}-${tool}`
                  return (
                    <li key={tool}>
                      <label
                        htmlFor={switchId}
                        className="flex cursor-pointer items-center justify-between gap-3 rounded-xl bg-surface-2 px-3 py-2.5 ring-1 ring-transparent transition-[box-shadow] duration-200 hover:ring-hairline-strong"
                      >
                        <span
                          className={
                            enabled[tool]
                              ? "type-mono text-ink"
                              : "type-mono text-muted-ink"
                          }
                        >
                          {tool}
                        </span>
                        <Switch
                          id={switchId}
                          checked={enabled[tool]}
                          onCheckedChange={(checked) =>
                            setEnabled((prev) => ({ ...prev, [tool]: checked }))
                          }
                        />
                      </label>
                    </li>
                  )
                })}
              </ul>
              <pre
                aria-live="polite"
                className="mt-4 overflow-x-auto rounded-xl bg-surface-2 px-4 py-3 type-mono whitespace-pre-wrap text-ink"
              >
                <span className="text-muted-ink">await</span> agent.run(prompt,
                allowed_tools=[
                {allowed.map((t, i) => (
                  <span key={t}>
                    <span className="text-held-ink">&quot;{t}&quot;</span>
                    {i < allowed.length - 1 ? ", " : ""}
                  </span>
                ))}
                ])
              </pre>
            </div>
          </div>
        </div>
      </div>
    </section>
  )
}
