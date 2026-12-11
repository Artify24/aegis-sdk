"use client"

import "lenis/dist/lenis.css"

import { useEffect } from "react"
import Lenis from "lenis"

import { gsap, ScrollTrigger, prefersReducedMotion } from "@/lib/gsap"
import { scrollToHash, setLenis } from "@/lib/lenis-store"

/** Lenis on the landing page only, driven by the GSAP ticker so ScrollTrigger stays in step. */
export function SmoothScroll() {
  useEffect(() => {
    if (prefersReducedMotion()) return

    const lenis = new Lenis({
      autoRaf: false,
      lerp: 0.1,
      smoothWheel: true,
      wheelMultiplier: 1,
      // Anchor links are handled below with a timed, eased glide. Lenis's own anchor
      // handling uses lerp, which leaps on long jumps (a big first step, then a crawl).
      anchors: false,
      stopInertiaOnNavigate: true,
    })
    lenis.on("scroll", ScrollTrigger.update)
    setLenis(lenis)

    const onClick = (e: MouseEvent) => {
      if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return
      const a = (e.target as Element | null)?.closest?.<HTMLAnchorElement>('a[href^="#"]')
      const hash = a?.getAttribute("href")
      if (!a || !hash || hash === "#" || !document.getElementById(hash.slice(1))) return
      e.preventDefault()
      scrollToHash(hash)
      history.replaceState(null, "", hash)
    }
    document.addEventListener("click", onClick)

    const tick = (time: number) => lenis.raf(time * 1000)
    gsap.ticker.add(tick)
    gsap.ticker.lagSmoothing(0)

    // Web fonts swap in after first paint and change section heights; re-measure the pins
    // then, or they start and end at the wrong scroll positions and jump.
    let cancelled = false
    const refresh = () => {
      if (!cancelled) ScrollTrigger.refresh()
    }
    void document.fonts?.ready.then(refresh)
    window.addEventListener("load", refresh)

    return () => {
      cancelled = true
      document.removeEventListener("click", onClick)
      window.removeEventListener("load", refresh)
      gsap.ticker.remove(tick)
      setLenis(null)
      lenis.destroy()
    }
  }, [])

  return null
}
