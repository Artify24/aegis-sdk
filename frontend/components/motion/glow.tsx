"use client"

import { useEffect } from "react"

const CARD = ".card-live"

/**
 * One soft lime light for every card on the site. Mounted once; any element
 * with `.card-live` lights up under the pointer, on every page, with nothing
 * to add per card. Each card gets its own light the first time it is pointed
 * at (appended last, behind the content through z-index), and only that
 * light's transform changes per frame, so it stays on the GPU. Size follows
 * the card. Off on touch screens and with reduced motion.
 */
export function GlowField() {
  useEffect(() => {
    if (!window.matchMedia("(hover: hover)").matches) return
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return

    let current: HTMLElement | null = null
    let spot: HTMLSpanElement | null = null
    let size = 380
    let raf = 0
    let x = 0
    let y = 0

    const lightOf = (card: HTMLElement) => {
      let el = card.querySelector<HTMLSpanElement>(":scope > .glow-spot")
      if (!el) {
        el = document.createElement("span")
        el.className = "glow-spot"
        el.setAttribute("aria-hidden", "true")
        card.appendChild(el)
      }
      // big cards get a wider light, small tiles a tighter one
      const r = card.getBoundingClientRect()
      const s = Math.round(Math.min(520, Math.max(260, Math.max(r.width, r.height) * 0.55)))
      el.style.width = `${s}px`
      el.style.height = `${s}px`
      size = s
      return el
    }

    const paint = () => {
      raf = 0
      if (spot) spot.style.transform = `translate3d(${x}px, ${y}px, 0)`
    }

    const place = (e: PointerEvent) => {
      if (!current) return
      const r = current.getBoundingClientRect()
      x = e.clientX - r.left - size / 2
      y = e.clientY - r.top - size / 2
      if (!raf) raf = requestAnimationFrame(paint)
    }

    const switchTo = (card: HTMLElement | null, e: PointerEvent) => {
      if (card === current) return
      if (spot) spot.style.opacity = "0"
      current = card
      spot = card ? lightOf(card) : null
      if (spot) {
        place(e)
        // jump the light to the pointer before fading it in, so it never slides across
        cancelAnimationFrame(raf)
        raf = 0
        spot.style.transform = `translate3d(${x}px, ${y}px, 0)`
        spot.style.opacity = "1"
      }
    }

    const move = (e: PointerEvent) => {
      if (e.pointerType === "touch") return
      const target = e.target instanceof Element ? e.target : null
      const card = target?.closest<HTMLElement>(CARD) ?? null
      switchTo(card, e)
      place(e)
    }
    const out = (e: PointerEvent) => {
      if (!e.relatedTarget) switchTo(null, e)
    }

    document.addEventListener("pointermove", move, { passive: true })
    document.addEventListener("pointerout", out, { passive: true })
    return () => {
      cancelAnimationFrame(raf)
      document.removeEventListener("pointermove", move)
      document.removeEventListener("pointerout", out)
    }
  }, [])

  return null
}
