import type Lenis from "lenis"

let instance: Lenis | null = null
const waiting = new Set<(lenis: Lenis) => (() => void) | void>()
const cleanups = new Map<(lenis: Lenis) => (() => void) | void, () => void>()

/** Height of the fixed site bar, kept clear when jumping to a section. */
export const NAV_OFFSET = 64

export function setLenis(lenis: Lenis | null) {
  instance = lenis
  if (lenis) {
    for (const fn of waiting) {
      const off = fn(lenis)
      if (off) cleanups.set(fn, off)
    }
  } else {
    for (const off of cleanups.values()) off()
    cleanups.clear()
  }
}

/**
 * Run `fn` once Lenis is running (now, if it already is). `fn` may return a cleanup.
 * Returns an unsubscribe that also runs that cleanup.
 */
export function whenLenis(fn: (lenis: Lenis) => (() => void) | void): () => void {
  waiting.add(fn)
  if (instance) {
    const off = fn(instance)
    if (off) cleanups.set(fn, off)
  }
  return () => {
    waiting.delete(fn)
    cleanups.get(fn)?.()
    cleanups.delete(fn)
  }
}

/** Slow start, long soft landing: a jump across the page reads as one glide, not a lurch. */
const glide = (t: number) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2)

/**
 * Scroll the page, through Lenis when it is running so the two never fight.
 * The time grows with the distance (0.8s for a short hop, 1.6s across the
 * whole page), so near and far jumps both feel calm.
 */
export function scrollToY(y: number, opts: { duration?: number } = {}) {
  if (instance) {
    const distance = Math.abs(y - instance.scroll)
    const duration = opts.duration ?? Math.min(1.9, Math.max(0.8, 0.6 + distance / 4500))
    instance.scrollTo(y, { duration, easing: glide, lock: true, force: true })
    return
  }
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches
  window.scrollTo({ top: y, behavior: reduce ? "auto" : "smooth" })
}

/** Scroll to an in-page anchor such as "#rules" and move focus there. */
export function scrollToHash(hash: string) {
  const el = document.getElementById(hash.replace(/^#/, ""))
  if (!el) return
  scrollToY(el.getBoundingClientRect().top + window.scrollY - NAV_OFFSET)
  if (!el.hasAttribute("tabindex")) el.setAttribute("tabindex", "-1")
  el.focus({ preventScroll: true })
}
