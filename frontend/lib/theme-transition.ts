"use client"

import { useTheme } from "next-themes"
import { useCallback } from "react"
import { flushSync } from "react-dom"

type Point = { x: number; y: number }
let lastPoint: Point | null = null

if (typeof window !== "undefined") {
  window.addEventListener(
    "pointerdown",
    (e) => {
      lastPoint = { x: e.clientX, y: e.clientY }
    },
    { capture: true, passive: true }
  )
}

type ViewTransitionDocument = Document & {
  startViewTransition?: (update: () => void) => { ready: Promise<void> }
}

/**
 * Switch the theme with a circular reveal that grows from where the person
 * clicked. Browsers without view transitions, and people who asked for less
 * motion, get the plain switch.
 */
export function useThemeChange() {
  const { theme, resolvedTheme, setTheme } = useTheme()

  const change = useCallback(
    (next: string) => {
      const doc = document as ViewTransitionDocument
      const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches
      if (!doc.startViewTransition || reduced || next === theme) {
        setTheme(next)
        return
      }
      const from = lastPoint ?? { x: window.innerWidth - 40, y: 40 }
      const radius = Math.hypot(
        Math.max(from.x, window.innerWidth - from.x),
        Math.max(from.y, window.innerHeight - from.y)
      )
      const transition = doc.startViewTransition(() => {
        flushSync(() => setTheme(next))
      })
      void transition.ready.then(() => {
        document.documentElement.animate(
          { clipPath: [`circle(0px at ${from.x}px ${from.y}px)`, `circle(${radius}px at ${from.x}px ${from.y}px)`] },
          { duration: 650, easing: "cubic-bezier(0.22, 1, 0.36, 1)", pseudoElement: "::view-transition-new(root)" }
        )
      })
    },
    [theme, setTheme]
  )

  return { theme, resolvedTheme, change }
}
