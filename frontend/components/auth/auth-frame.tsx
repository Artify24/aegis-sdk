import Link from "next/link"

import { REPO_URL, Wordmark } from "@/components/brand"
import { ThemeToggle } from "@/components/theme-toggle"

/** One centred column: the form is the only thing on the page, in either theme. */
export function AuthFrame({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex min-h-dvh flex-col bg-canvas px-5 py-5 sm:px-10">
      <header className="flex items-center justify-between">
        <Wordmark />
        <ThemeToggle />
      </header>
      <main id="main" className="mx-auto flex w-full max-w-[24rem] flex-1 flex-col justify-center py-12">
        {children}
      </main>
      <footer className="flex items-center justify-center gap-6 pb-2 type-small text-muted-ink">
        <Link href="/" className="inline-flex min-h-11 items-center transition-colors hover:text-ink">
          Aegis home
        </Link>
        <a
          href={REPO_URL}
          target="_blank"
          rel="noreferrer"
          className="inline-flex min-h-11 items-center transition-colors hover:text-ink"
        >
          Source on GitHub
        </a>
      </footer>
    </div>
  )
}
