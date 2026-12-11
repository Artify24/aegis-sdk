import Link from "next/link"

import { GitHubIcon, REPO_URL, Wordmark } from "@/components/brand"
import { Button } from "@/components/ui/button"

/** 44px tall on phones so footer links are easy to tap. */
const FOOT_LINK =
  "type-small text-body underline-offset-4 transition-colors hover:text-ink hover:underline max-md:flex max-md:min-h-11 max-md:items-center"

export function Closing() {
  return (
    <section
      id="closing"
      aria-labelledby="closing-title"
      className="flex items-center py-28 lg:min-h-[80svh] lg:py-24"
    >
      <div className="shell">
        <h2
          id="closing-title"
          className="max-w-[18ch] type-display-xl text-ink"
        >
          Put a person between your agent and anything it can’t undo
        </h2>
        <div className="mt-10 flex flex-wrap gap-3">
          <Button
            size="xl"
            variant="signal"
            nativeButton={false}
            render={<Link href="/register" />}
          >
            Get started
          </Button>
          <Button
            size="xl"
            variant="outline"
            nativeButton={false}
            render={<Link href="/login" />}
          >
            Sign in
          </Button>
        </div>
      </div>
    </section>
  )
}

const columns = [
  {
    title: "Product",
    links: [
      { href: "#decide", label: "How it decides" },
      { href: "#checks", label: "The five checks" },
      { href: "#rules", label: "Rules" },
      { href: "#receipts", label: "Receipts" },
      { href: "#pricing", label: "Pricing" },
    ],
  },
  {
    title: "Developers",
    links: [
      { href: "#quickstart", label: "Quickstart" },
      { href: REPO_URL, label: "Source on GitHub", external: true },
      {
        href: `${REPO_URL}/blob/main/CHANGELOG.md`,
        label: "Changelog",
        external: true,
      },
    ],
  },
  {
    title: "Account",
    links: [
      { href: "/login", label: "Sign in" },
    ],
  },
]

export function SiteFooter() {
  return (
    <footer className="border-t border-hairline">
      <div className="shell grid gap-12 py-14 md:grid-cols-12">
        <div className="flex flex-col gap-4 md:col-span-5">
          <Wordmark />
          <p className="max-w-[20rem] type-small text-muted-ink">
            Tool-call security for teams shipping AI agents.
          </p>
        </div>
        <nav
          aria-label="Footer"
          className="grid grid-cols-2 gap-8 sm:grid-cols-3 md:col-span-7"
        >
          {columns.map((col) => (
            <div key={col.title} className="flex flex-col gap-3">
              <p className="type-small font-medium text-ink">{col.title}</p>
              <ul className="flex flex-col gap-2">
                {col.links.map((link) => (
                  <li key={link.label}>
                    {"external" in link ? (
                      <a
                        href={link.href}
                        target="_blank"
                        rel="noreferrer"
                        className={FOOT_LINK}
                      >
                        {link.label}
                      </a>
                    ) : link.href.startsWith("#") ? (
                      <a
                        href={link.href}
                        className={FOOT_LINK}
                      >
                        {link.label}
                      </a>
                    ) : (
                      <Link
                        href={link.href}
                        className={FOOT_LINK}
                      >
                        {link.label}
                      </Link>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </nav>
      </div>
      <div className="shell">
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-hairline py-6">
          <p className="type-small text-muted-ink">
            © 2026 Artify24. MIT licensed.
          </p>
          <a
            href={REPO_URL}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-2 type-small text-muted-ink transition-colors hover:text-ink max-md:min-h-11"
          >
            <GitHubIcon /> Artify24/aegis-sdk
          </a>
        </div>
      </div>
    </footer>
  )
}
