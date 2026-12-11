"use client"

import { useLayoutEffect, useRef } from "react"
import Link from "next/link"
import { usePathname } from "next/navigation"
import { AnimatePresence, animate, motion } from "motion/react"

import { AegisMark } from "@/components/brand"
import { useLiveEvents } from "@/components/app/live-events-provider"
import { NAV_MAIN, NAV_SETTINGS, type NavItem, isActive } from "@/components/app/nav-items"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { cn } from "@/lib/utils"

/** The lime page pill: a calm spring with a little settle when it lands. */
const PILL = { type: "spring", stiffness: 420, damping: 30, mass: 0.8 } as const
/** The hover pill is lighter and quicker, so it keeps up with the pointer. */
const HOVER = { type: "spring", stiffness: 620, damping: 40, mass: 0.6 } as const

const reduced = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches

/** Offset of `link` inside `bar` along `axis`. */
function offsetIn(bar: HTMLElement, link: HTMLElement, axis: "x" | "y") {
  const br = bar.getBoundingClientRect()
  const lr = link.getBoundingClientRect()
  return axis === "y" ? lr.top - br.top : lr.left - br.left
}

/**
 * Two pills per bar. The lime one slides to the current page's icon; a soft
 * light one follows the pointer between icons. Both measure links inside the
 * (fixed) bar, so page scroll never moves them, and both animate transform only.
 */
function useRailPills(axis: "x" | "y", pathname: string) {
  const bar = useRef<HTMLElement>(null)
  const pill = useRef<HTMLSpanElement>(null)
  const hoverPill = useRef<HTMLSpanElement>(null)
  const placed = useRef(false)
  const hoverPlaced = useRef(false)

  useLayoutEffect(() => {
    const b = bar.current
    const p = pill.current
    if (!b || !p) return
    const link = b.querySelector<HTMLElement>('a[data-rail][aria-current="page"]')
    if (!link) {
      p.style.opacity = "0"
      placed.current = false
      return
    }
    p.style.opacity = "1"
    animate(p, { [axis]: offsetIn(b, link, axis) }, placed.current && !reduced() ? PILL : { duration: 0 })
    placed.current = true
  }, [axis, pathname])

  const over = (e: React.PointerEvent | React.FocusEvent) => {
    const b = bar.current
    const h = hoverPill.current
    const link = (e.target as HTMLElement).closest<HTMLElement>("a[data-rail]")
    if (!b || !h) return
    if (!link || link.getAttribute("aria-current") === "page") {
      h.style.opacity = "0"
      return
    }
    h.style.opacity = "1"
    animate(h, { [axis]: offsetIn(b, link, axis) }, hoverPlaced.current && !reduced() ? HOVER : { duration: 0 })
    hoverPlaced.current = true
  }
  const leave = () => {
    if (hoverPill.current) hoverPill.current.style.opacity = "0"
    // next time, appear where the pointer enters instead of sliding in from the last icon
    hoverPlaced.current = false
  }

  return { bar, pill, hoverPill, over, leave }
}

function heldLabel(item: NavItem, held: number) {
  if (!item.showsHeld || held === 0) return item.label
  return `${item.label}, ${held} waiting`
}

/**
 * The waiting dot breathes softly so it reads as live, not as a stuck badge.
 * It pops in when a call is held and shrinks away once nothing is waiting.
 */
function HeldDot({ show, className }: { show: boolean; className: string }) {
  return (
    <AnimatePresence initial={false}>
      {show ? (
        <motion.span
          key="held"
          aria-hidden="true"
          className={cn("absolute size-2.5", className)}
          initial={{ scale: 0, opacity: 0 }}
          animate={{ scale: 1, opacity: 1 }}
          exit={{ scale: 0, opacity: 0, transition: { duration: 0.28, ease: [0.4, 0, 1, 1] } }}
          transition={{ type: "spring", stiffness: 520, damping: 16 }}
        >
          <span className="held-breathe absolute inset-0 rounded-full bg-held" />
          <span className="absolute inset-0 rounded-full bg-held ring-2 ring-rail" />
        </motion.span>
      ) : null}
    </AnimatePresence>
  )
}

function RailLink({ item, active, held }: { item: NavItem; active: boolean; held: number }) {
  const Icon = item.icon
  const label = heldLabel(item, held)
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <Link
            href={item.href}
            data-rail=""
            aria-label={label}
            aria-current={active ? "page" : undefined}
            className={cn(
              "rail-link group/rail relative grid size-11 place-items-center rounded-full transition-colors duration-300",
              active ? "text-signal-ink" : "text-rail-icon hover:text-rail-icon-hover"
            )}
          />
        }
      >
        <Icon className="rail-icon size-[1.15rem]" strokeWidth={1.75} aria-hidden="true" />
        {item.showsHeld ? <HeldDot show={held > 0} className="top-2 right-2" /> : null}
      </TooltipTrigger>
      <TooltipContent side="right" sideOffset={12}>
        {label}
      </TooltipContent>
    </Tooltip>
  )
}

/** Desktop navigation: a 64px pill floating on the canvas that is only as tall as its icons (DESIGN.md, Layout). */
export function IconRail() {
  const pathname = usePathname()
  const { pendingCount } = useLiveEvents()
  const { bar, pill, hoverPill, over, leave } = useRailPills("y", pathname)

  return (
    <nav
      ref={bar}
      aria-label="Dashboard"
      onPointerOver={over}
      onPointerLeave={leave}
      onFocus={over}
      onBlur={leave}
      className="fixed top-4 left-4 z-40 hidden w-16 flex-col items-center rounded-full bg-rail py-3 [--focus-ring:var(--signal)] lg:flex"
    >
      {/* drawn first, so every link paints over them */}
      <span
        ref={hoverPill}
        aria-hidden="true"
        className="pointer-events-none absolute top-0 left-2.5 size-11 rounded-full bg-rail-hover opacity-0 transition-opacity duration-200 will-change-transform"
      />
      <span
        ref={pill}
        aria-hidden="true"
        className="pointer-events-none absolute top-0 left-2.5 size-11 rounded-full bg-signal opacity-0 will-change-transform"
      />
      <Link href="/" aria-label="Aegis home" className="rail-link grid size-11 place-items-center rounded-full">
        <AegisMark onRail className="rail-icon size-7" />
      </Link>

      <ul className="mt-5 flex flex-col items-center gap-1.5">
        {NAV_MAIN.map((item) => (
          <li key={item.href}>
            <RailLink item={item} active={isActive(pathname, item.href)} held={pendingCount} />
          </li>
        ))}
      </ul>

      <div className="mt-3 flex flex-col items-center gap-3">
        <span aria-hidden="true" className="h-px w-6 bg-rail-hover" />
        <RailLink item={NAV_SETTINGS} active={isActive(pathname, NAV_SETTINGS.href)} held={0} />
      </div>
    </nav>
  )
}

/** Phone and tablet navigation: the same pill, docked at the bottom. */
export function MobileDock() {
  const pathname = usePathname()
  const { pendingCount } = useLiveEvents()
  const { bar, pill } = useRailPills("x", pathname)

  return (
    <nav
      aria-label="Dashboard"
      className="fixed inset-x-0 bottom-[max(0.75rem,env(safe-area-inset-bottom))] z-40 flex justify-center px-4 [--focus-ring:var(--signal)] lg:hidden"
    >
      <ul ref={bar as React.RefObject<HTMLUListElement>} className="relative flex items-center gap-1 rounded-full bg-rail p-1.5 shadow-lg">
        <span
          ref={pill}
          aria-hidden="true"
          className="pointer-events-none absolute top-1.5 left-0 size-12 rounded-full bg-signal opacity-0 will-change-transform"
        />
        {NAV_MAIN.map((item) => {
          const active = isActive(pathname, item.href)
          const Icon = item.icon
          return (
            <li key={item.href}>
              <Link
                href={item.href}
                data-rail=""
                aria-label={heldLabel(item, pendingCount)}
                aria-current={active ? "page" : undefined}
                className={cn(
                  "rail-link relative grid size-12 place-items-center rounded-full transition-[color] duration-300",
                  active ? "text-signal-ink" : "text-rail-icon hover:text-rail-icon-hover"
                )}
              >
                <Icon className="rail-icon size-5" strokeWidth={1.75} aria-hidden="true" />
                {item.showsHeld ? <HeldDot show={pendingCount > 0} className="top-2.5 right-2.5" /> : null}
              </Link>
            </li>
          )
        })}
      </ul>
    </nav>
  )
}
