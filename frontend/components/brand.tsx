"use client"

import Link from "next/link"
import { usePathname } from "next/navigation"

import { scrollToY } from "@/lib/lenis-store"
import { cn } from "@/lib/utils"

/** The mark: one call (the dot) held on the decision line. `onRail` inverts it for the icon rail. */
export function AegisMark({ className, onRail = false }: { className?: string; onRail?: boolean }) {
  const tile = onRail ? "var(--rail-mark)" : "var(--ink)"
  const line = onRail ? "var(--rail-mark-line)" : "var(--canvas)"
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" className={cn("size-6", className)}>
      <rect width="24" height="24" rx="7" fill={tile} />
      <path d="M4.5 13.5h15" stroke={line} strokeWidth="1.75" strokeLinecap="round" />
      <circle cx="12" cy="13.5" r="3.4" fill="var(--signal)" stroke={tile} strokeWidth="1.5" />
    </svg>
  )
}

/**
 * The logo, linking home. Already on the home page, it glides back to the top of the hero
 * instead (a link to the current page would otherwise do nothing).
 */
export function Wordmark({
  className,
  href = "/",
  onClick,
  scrollDelay = 0,
}: {
  className?: string
  href?: string
  /** Runs first, e.g. to close a menu sheet. */
  onClick?: () => void
  /** Wait this long before scrolling, e.g. while a sheet releases its scroll lock. */
  scrollDelay?: number
}) {
  const pathname = usePathname()
  return (
    <Link
      href={href}
      aria-label="Aegis home"
      onClick={(e) => {
        onClick?.()
        if (href !== "/" || pathname !== "/") return
        e.preventDefault()
        // Drop any #section from the address so a reload also starts at the top.
        window.history.replaceState(window.history.state, "", "/")
        if (scrollDelay) window.setTimeout(() => scrollToY(0), scrollDelay)
        else scrollToY(0)
      }}
      className={cn(
        "inline-flex items-center gap-2 rounded-full font-display text-[1.0625rem] font-semibold tracking-[-0.03em] text-ink",
        className
      )}
    >
      <AegisMark />
      Aegis
    </Link>
  )
}

export function GitHubIcon({ className, ...props }: React.SVGProps<SVGSVGElement>) {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" className={cn("size-4", className)} fill="currentColor" {...props}>
      <path d="M12 .297c-6.63 0-12 5.373-12 12 0 5.303 3.438 9.8 8.205 11.385.6.113.82-.258.82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1.61C4.422 18.07 3.633 17.7 3.633 17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495.998.108-.776.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.267 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-2.805 5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 22.092 24 17.592 24 12.297c0-6.627-5.373-12-12-12" />
    </svg>
  )
}

export const REPO_URL = "https://github.com/Artify24/aegis-sdk"
