"use client"

import { useSyncExternalStore } from "react"

/**
 * A shared clock for relative times and countdowns: one interval for the
 * whole page, ticking every second while anything is subscribed.
 */
let now = Date.now()
const listeners = new Set<() => void>()
let timer: ReturnType<typeof setInterval> | null = null

function subscribe(listener: () => void) {
  listeners.add(listener)
  if (!timer) {
    now = Date.now()
    timer = setInterval(() => {
      now = Date.now()
      listeners.forEach((l) => l())
    }, 1000)
  }
  return () => {
    listeners.delete(listener)
    if (listeners.size === 0 && timer) {
      clearInterval(timer)
      timer = null
    }
  }
}

/** Current time in ms; `null` during server render so markup never mismatches. */
export function useNow(): number | null {
  return useSyncExternalStore(
    subscribe,
    () => now,
    () => null
  )
}

/**
 * The current minute in ms. Shares the clock above but only re-renders when
 * the minute changes, for charts that need "now" without redrawing each second.
 */
export function useMinute(): number | null {
  return useSyncExternalStore(
    subscribe,
    () => now - (now % 60_000),
    () => null
  )
}
