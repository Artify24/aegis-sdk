"use client"

import { useEffect, useLayoutEffect, useRef } from "react"
import { animate, type AnimationPlaybackControls } from "motion/react"

const useIso = typeof window === "undefined" ? useEffect : useLayoutEffect

/** Ease-out with a long, soft tail: the number glides and settles, never overshoots. */
const SETTLE = [0.16, 1, 0.3, 1] as const

function formatter(decimals: number | undefined, compact: boolean) {
  return new Intl.NumberFormat("en-US", compact
    ? { notation: "compact", maximumFractionDigits: decimals ?? 1, minimumFractionDigits: 0 }
    : { maximumFractionDigits: decimals ?? 0, minimumFractionDigits: decimals ?? 0 })
}

/**
 * A number that counts smoothly to each new value, like a meter. The first
 * value counts up from zero; later changes (live data, pointing at a chart)
 * glide from wherever the number is right now, so a fast scrub never jumps.
 * The text is written straight to the DOM, so React does not re-render per frame.
 */
export function RollingNumber({
  value,
  decimals,
  suffix = "",
  prefix = "",
  className,
  compactFrom = 100_000,
  firstDuration = 1.1,
  duration = 0.5,
}: {
  value: number
  decimals?: number
  suffix?: string
  prefix?: string
  className?: string
  /** Values from here up show as 1.2K / 3.4M. */
  compactFrom?: number
  firstDuration?: number
  duration?: number
}) {
  const ref = useRef<HTMLSpanElement>(null)
  const shown = useRef(0)
  const first = useRef(true)
  const controls = useRef<AnimationPlaybackControls | null>(null)

  const compact = Math.abs(value) >= compactFrom
  const fmt = formatter(decimals, compact)
  const text = (n: number) => `${prefix}${fmt.format(n)}${suffix}`

  // Keep the latest formatter for the running animation without restarting it.
  const textRef = useRef(text)
  useIso(() => {
    textRef.current = text
  })

  useEffect(() => {
    const el = ref.current
    if (!el) return
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches
    const from = shown.current
    if (reduce || from === value) {
      shown.current = value
      el.textContent = textRef.current(value)
      first.current = false
      return
    }
    controls.current?.stop()
    controls.current = animate(from, value, {
      duration: first.current ? firstDuration : duration,
      ease: SETTLE,
      onUpdate: (n) => {
        shown.current = n
        el.textContent = textRef.current(n)
      },
      onComplete: () => {
        shown.current = value
        el.textContent = textRef.current(value)
      },
    })
    first.current = false
    return () => controls.current?.stop()
  }, [value, duration, firstDuration])

  return (
    <span className={className ? `tabular-nums ${className}` : "tabular-nums"}>
      <span ref={ref} aria-hidden="true">
        {text(0)}
      </span>
      <span className="sr-only">{text(value)}</span>
    </span>
  )
}
