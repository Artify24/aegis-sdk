import Link from "next/link"
import { CheckIcon } from "lucide-react"

import { Spinner } from "@/components/ui/spinner"

export const CONTROL = "h-10 border-hairline-strong bg-surface dark:bg-surface"

export function AuthHeading({ title, children }: { title: string; children?: React.ReactNode }) {
  return (
    <div className="mb-7 flex flex-col gap-2">
      <h1 className="type-display-md text-ink">{title}</h1>
      {children ? <p className="type-body text-muted-ink">{children}</p> : null}
    </div>
  )
}

export function FormError({ children }: { children: React.ReactNode }) {
  return (
    <p role="alert" className="rounded-[10px] bg-blocked-tint px-3 py-2 type-small text-blocked-ink">
      {children}
    </p>
  )
}

export function AuthLink({ href, children }: { href: string; children: React.ReactNode }) {
  return (
    <Link href={href} className="text-ink underline underline-offset-4 hover:no-underline">
      {children}
    </Link>
  )
}

/** A spinner while the request runs; a tick that pops in once it worked. */
export function Pending({ on, done }: { on: boolean; done?: boolean }) {
  if (done) return <CheckIcon data-icon="inline-start" aria-hidden="true" className="pop-in" />
  return on ? <Spinner data-icon="inline-start" /> : null
}

/** Let the tick be seen before the page changes (skipped with reduced motion). */
export function settle(ms = 480) {
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return Promise.resolve()
  return new Promise<void>((resolve) => window.setTimeout(resolve, ms))
}
