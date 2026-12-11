"use client"

import { useRef, useState } from "react"
import { CheckIcon, CopyIcon } from "lucide-react"

import { GitHubIcon, REPO_URL } from "@/components/brand"
import { Button } from "@/components/ui/button"
import { gsap, useGSAP, prefersReducedMotion } from "@/lib/gsap"

const INSTALL = "pip install aegis-security-sdk"

const PYTHON = `from aegis import Aegis, OpenAIProvider

agent = (
    Aegis(name="billing-agent", mode="enforce")
    .with_provider(OpenAIProvider(model_id="gpt-4o-mini"))
    .with_tools([lookup_customer, refund_payment])
    .with_policy("Refunds over $500 need approval from finance")
    .with_hitl("dashboard")  # held calls go to your approvals queue
)

async with agent:
    result = await agent.run("Refund the duplicate charge on order 4471")`

const steps = [
  { title: "Install the SDK", body: "One pip command. Python 3.10 or later." },
  { title: "Write a rule", body: "In plain English, like the refund rule above." },
  { title: "Approve in the dashboard", body: "Risky calls wait for you there. One tap to approve or deny." },
]

const providers = [
  "OpenAI",
  "Anthropic",
  "Gemini",
  "Groq",
  "NVIDIA",
  "Ollama",
  "Hugging Face",
]

/** Minimal Python colouring: strings, comments and keywords. */
function highlight(code: string) {
  const pattern =
    /("(?:[^"\\]|\\.)*")|(#.*$)|\b(from|import|async|with|await|as)\b/gm
  const out: React.ReactNode[] = []
  let last = 0
  let m: RegExpExecArray | null
  let k = 0
  while ((m = pattern.exec(code))) {
    if (m.index > last) out.push(code.slice(last, m.index))
    if (m[1])
      out.push(
        <span key={k++} className="text-[#e9cf8f]">
          {m[1]}
        </span>
      )
    else if (m[2])
      out.push(
        <span key={k++} className="text-muted-ink">
          {m[2]}
        </span>
      )
    else
      out.push(
        <span key={k++} className="text-[#b9c4ad]">
          {m[3]}
        </span>
      )
    last = m.index + m[0].length
  }
  out.push(code.slice(last))
  return out
}

function CopyButton({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <Button
      variant="ghost"
      size="sm"
      className="text-muted-ink hover:text-ink max-sm:h-11"
      aria-label={copied ? "Copied" : label}
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text)
          setCopied(true)
          window.setTimeout(() => setCopied(false), 1600)
        } catch {
          setCopied(false)
        }
      }}
    >
      {copied ? (
        <CheckIcon data-icon="inline-start" />
      ) : (
        <CopyIcon data-icon="inline-start" />
      )}
      {copied ? "Copied" : "Copy"}
    </Button>
  )
}

export function QuickstartSection() {
  const stepsRef = useRef<HTMLDivElement>(null)

  // The steps draw in once as they come into view: the line runs across (down on
  // a phone) and each number pops as the line reaches it.
  useGSAP(
    () => {
      if (prefersReducedMotion()) return
      const q = gsap.utils.selector(stepsRef)
      const mm = gsap.matchMedia()
      mm.add({ wide: "(min-width: 640px)", narrow: "(max-width: 639.98px)" }, (ctx) => {
        const wide = ctx.conditions?.wide
        const tl = gsap.timeline({
          scrollTrigger: { trigger: stepsRef.current, start: "top 82%", once: true },
        })
        tl.from(q(".qs-line"), wide ? { scaleX: 0, duration: 1.1, ease: "power2.inOut" } : { scaleY: 0, duration: 1.1, ease: "power2.inOut" }, 0)
          .from(q(".qs-num"), { scale: 0, duration: 0.7, ease: "back.out(2.4)", stagger: 0.36 }, 0.05)
          .from(q(".qs-text"), { y: 12, autoAlpha: 0, duration: 0.7, ease: "expo.out", stagger: 0.36, clearProps: "transform,opacity,visibility" }, 0.15)
      })
      return () => mm.revert()
    },
    { scope: stepsRef }
  )

  return (
    <section
      id="quickstart"
      aria-labelledby="quickstart-title"
      data-nav-tone="dark"
      className="dark flex min-h-[100svh] scroll-mt-16 items-center bg-canvas py-24 text-foreground"
    >
      <div className="shell grid gap-12 lg:grid-cols-12 lg:gap-6">
        <div className="flex flex-col gap-6 lg:col-span-4">
          <h2
            id="quickstart-title"
            className="max-w-[13ch] type-display-lg text-ink"
          >
            Install the SDK and add your first rule
          </h2>
          <p className="max-w-[30rem] type-body-lg text-body">
            Python 3.10 or later. Bring a planner model from any of these
            providers.
          </p>
          <ul
            className="flex max-w-[30rem] flex-wrap gap-2"
            aria-label="Supported model providers"
          >
            {providers.map((p) => (
              <li
                key={p}
                className="rounded-full px-3 py-1.5 type-small text-body ring-1 ring-hairline-strong"
              >
                {p}
              </li>
            ))}
          </ul>
          <div className="mt-2 flex flex-wrap gap-3">
            <Button
              size="xl"
              variant="secondary"
              nativeButton={false}
              render={<a href={REPO_URL} target="_blank" rel="noreferrer" />}
            >
              <GitHubIcon data-icon="inline-start" />
              Read the SDK source
            </Button>
          </div>
        </div>

        <div className="flex min-w-0 flex-col gap-3 lg:col-span-8 lg:col-start-5 xl:col-span-7 xl:col-start-6">
          <div className="rounded-2xl bg-surface ring-1 ring-hairline">
            <div className="flex items-center justify-between border-b border-hairline py-1.5 pr-2 pl-5">
              <span className="type-small text-muted-ink">Terminal</span>
              <CopyButton text={INSTALL} label="Copy install command" />
            </div>
            <pre className="overflow-x-auto px-5 py-4 type-mono text-ink lg:max-xl:text-[0.72rem]">
              <span className="text-muted-ink">$ </span>
              {INSTALL}
            </pre>
          </div>
          <div className="rounded-2xl bg-surface ring-1 ring-hairline">
            <div className="flex items-center justify-between border-b border-hairline py-1.5 pr-2 pl-5">
              <span className="type-mono text-muted-ink">agent.py</span>
              <CopyButton text={PYTHON} label="Copy Python example" />
            </div>
            <pre className="overflow-x-auto px-5 py-4 type-mono leading-[1.75] text-ink lg:max-xl:text-[0.72rem]">
              {highlight(PYTHON)}
            </pre>
          </div>
        </div>

        <div ref={stepsRef} className="flex flex-col gap-7 border-t border-hairline pt-10 lg:col-span-12">
          <h3 className="type-title text-ink">Three steps to your first approval</h3>
          <ol className="qs-steps relative grid gap-7 sm:grid-cols-3 sm:gap-6">
            <span
              aria-hidden="true"
              className="qs-line absolute top-[1.125rem] bottom-[1.125rem] left-[1.0625rem] w-px origin-top bg-hairline-strong sm:top-[1.0625rem] sm:right-[calc(33.333%-1.625rem)] sm:bottom-auto sm:h-px sm:w-auto sm:origin-left"
            />
            {/* Lime progress: fills up to the step under the pointer (CSS, .qs-fill). */}
            <span
              aria-hidden="true"
              className="qs-fill absolute top-[1.125rem] bottom-[1.125rem] left-[1rem] w-0.5 bg-signal sm:top-[1rem] sm:right-[calc(33.333%-1.625rem)] sm:left-[1.0625rem] sm:bottom-auto sm:h-0.5 sm:w-auto"
            />
            {steps.map((s, i) => (
              <li key={s.title} className="qs-step relative flex gap-4 sm:flex-col sm:gap-4">
                <span className="qs-num relative z-10 w-fit shrink-0">
                  <span
                    className={`qs-badge flex size-9 items-center justify-center rounded-full type-small font-medium tabular-nums ring-1 ${
                      i === steps.length - 1
                        ? "bg-signal text-signal-ink ring-signal"
                        : "bg-surface text-ink ring-hairline-strong"
                    }`}
                  >
                    {i + 1}
                  </span>
                </span>
                <span className="qs-text flex flex-col gap-1 pt-1.5 sm:pt-0">
                  <span className="qs-title type-title text-ink">{s.title}</span>
                  <span className="type-body text-body">{s.body}</span>
                </span>
              </li>
            ))}
          </ol>
        </div>
      </div>
    </section>
  )
}
