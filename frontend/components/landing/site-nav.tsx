"use client"

import { useEffect, useState } from "react"
import Link from "next/link"
import { MenuIcon } from "lucide-react"

import { GitHubIcon, REPO_URL, Wordmark } from "@/components/brand"
import { ThemeToggle } from "@/components/theme-toggle"
import { Button } from "@/components/ui/button"
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from "@/components/ui/sheet"
import { scrollToHash } from "@/lib/lenis-store"
import { cn } from "@/lib/utils"

const links = [
  { href: "#decide", label: "How it decides" },
  { href: "#rules", label: "Rules" },
  { href: "#receipts", label: "Receipts" },
  { href: "#quickstart", label: "Quickstart" },
  { href: "#pricing", label: "Pricing" },
]

export function SiteNav() {
  const [scrolled, setScrolled] = useState(false)
  const [menuOpen, setMenuOpen] = useState(false)
  // True while a section marked data-nav-tone="dark" sits under the bar,
  // so the bar switches to dark tokens instead of greying over it.
  const [overDark, setOverDark] = useState(false)

  useEffect(() => {
    const darkBands = Array.from(
      document.querySelectorAll<HTMLElement>('[data-nav-tone="dark"]')
    )
    const onScroll = () => {
      setScrolled(window.scrollY > 8)
      const probe = 32 // middle of the 64px bar
      setOverDark(
        darkBands.some((el) => {
          const r = el.getBoundingClientRect()
          return r.top <= probe && r.bottom >= probe
        })
      )
    }
    onScroll()
    window.addEventListener("scroll", onScroll, { passive: true })
    window.addEventListener("resize", onScroll)
    return () => {
      window.removeEventListener("scroll", onScroll)
      window.removeEventListener("resize", onScroll)
    }
  }, [])

  return (
    <header
      className={cn(
        "fixed inset-x-0 top-0 z-40 text-foreground transition-[background-color,border-color,backdrop-filter] duration-300",
        "border-b border-transparent",
        overDark && "dark",
        scrolled && "border-hairline bg-canvas/80 backdrop-blur-md"
      )}
    >
      <nav aria-label="Main" className="shell flex h-16 items-center gap-6">
        <Wordmark />

        <ul className="ml-6 hidden items-center gap-1 lg:flex">
          {links.map((link) => (
            <li key={link.href}>
              <a
                href={link.href}
                className="rounded-full px-3 py-2 text-sm text-body transition-colors duration-200 hover:bg-wash hover:text-ink"
              >
                {link.label}
              </a>
            </li>
          ))}
        </ul>

        <div className="ml-auto flex items-center gap-1.5">
          <Button
            variant="ghost"
            size="icon"
            className="hidden text-muted-ink hover:text-ink sm:inline-flex"
            nativeButton={false}
            render={
              <a
                href={REPO_URL}
                target="_blank"
                rel="noreferrer"
                aria-label="Aegis on GitHub"
              />
            }
          >
            <GitHubIcon />
          </Button>
          <ThemeToggle />
          <Button
            variant="ghost"
            className="hidden sm:inline-flex"
            nativeButton={false}
            render={<Link href="/login" />}
          >
            Sign in
          </Button>
          <Button
            variant="signal"
            size="default"
            nativeButton={false}
            render={<Link href="/register" />}
            className="ml-1 max-sm:h-9 max-sm:px-3.5"
          >
            Get started
          </Button>

          <Sheet open={menuOpen} onOpenChange={setMenuOpen}>
            <SheetTrigger
              render={
                <Button
                  variant="ghost"
                  size="icon"
                  className="max-sm:size-11 lg:hidden"
                  aria-label="Open menu"
                />
              }
            >
              <MenuIcon />
            </SheetTrigger>
            <SheetContent side="right" className="bg-canvas">
              <SheetHeader>
                <SheetTitle className="sr-only">Menu</SheetTitle>
                <Wordmark onClick={() => setMenuOpen(false)} scrollDelay={280} />
              </SheetHeader>
              <ul className="flex flex-col gap-1 px-4">
                {links.map((link) => (
                  <li key={link.href}>
                    <a
                      href={link.href}
                      onClick={(e) => {
                        // Close first: the open sheet locks page scroll.
                        e.preventDefault()
                        setMenuOpen(false)
                        window.setTimeout(() => scrollToHash(link.href), 280)
                      }}
                      className="block rounded-xl px-3 py-3 text-base text-ink hover:bg-wash"
                    >
                      {link.label}
                    </a>
                  </li>
                ))}
                <li>
                  <a
                    href={REPO_URL}
                    target="_blank"
                    rel="noreferrer"
                    className="flex items-center gap-2 rounded-xl px-3 py-3 text-base text-ink hover:bg-wash"
                  >
                    <GitHubIcon /> GitHub
                  </a>
                </li>
              </ul>
              <div className="mt-auto flex flex-col gap-2 p-4">
                <Button
                  size="lg"
                  variant="signal"
                  nativeButton={false}
                  render={<Link href="/register" onClick={() => setMenuOpen(false)} />}
                >
                  Get started
                </Button>
                <Button
                  size="lg"
                  variant="outline"
                  nativeButton={false}
                  render={<Link href="/login" />}
                >
                  Sign in
                </Button>
              </div>
            </SheetContent>
          </Sheet>
        </div>
      </nav>
    </header>
  )
}
