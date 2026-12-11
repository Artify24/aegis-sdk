import { CopyButton } from "@/components/app/bits"
import { cn } from "@/lib/utils"

/** Comments recede; strings and code stay in ink. Strings are matched first so a # inside one stays code. */
function tint(code: string) {
  const pattern = /("(?:[^"\\]|\\.)*")|(#.*$)/gm
  const out: React.ReactNode[] = []
  let last = 0
  let k = 0
  let m: RegExpExecArray | null
  while ((m = pattern.exec(code))) {
    if (m.index > last) out.push(code.slice(last, m.index))
    out.push(
      m[2] ? (
        <span key={k++} className="text-muted-ink">
          {m[2]}
        </span>
      ) : (
        m[1]
      )
    )
    last = m.index + m[0].length
  }
  out.push(code.slice(last))
  return out
}

/** A titled, copyable block of code or shell commands. */
export function CodePanel({
  title,
  code,
  copyLabel,
  mono = false,
  prompt = false,
  className,
}: {
  title: string
  code: string
  copyLabel: string
  /** Set the title in mono, for file names. */
  mono?: boolean
  /** Prefix each line with a shell prompt (not copied). */
  prompt?: boolean
  className?: string
}) {
  return (
    <div className={cn("min-w-0 rounded-[12px] bg-surface-2 ring-1 ring-hairline", className)}>
      <div className="flex items-center justify-between gap-2 border-b border-hairline py-1 pr-1.5 pl-4">
        <span className={cn("text-muted-ink", mono ? "type-mono" : "type-small")}>{title}</span>
        <CopyButton value={code} label={copyLabel} />
      </div>
      <pre className="overflow-x-auto px-4 py-3 type-mono leading-[1.75] text-ink">
        {prompt
          ? code.split("\n").map((line, i) => (
              <span key={i} className="block">
                {line.startsWith("#") ? (
                  <span className="text-muted-ink">{line}</span>
                ) : (
                  <>
                    <span aria-hidden="true" className="text-muted-ink select-none">
                      ${" "}
                    </span>
                    {line}
                  </>
                )}
              </span>
            ))
          : tint(code)}
      </pre>
    </div>
  )
}
