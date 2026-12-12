"use client"

import { useEffect, useRef } from "react"
import { API_BASE_URL } from "@/lib/api"

/**
 * Backend Health Tracker
 * 
 * Pings the backend every 10 minutes to prevent Render free tier
 * from spinning down the service after 15 minutes of inactivity.
 * 
 * Runs on the client side so it works as long as the browser tab is open.
 */
export function BackendHealthTracker() {
  const intervalRef = useRef<NodeJS.Timeout | null>(null)
  const isRunningRef = useRef(false)

  useEffect(() => {
    // Only run in browser, not during SSR
    if (typeof window === "undefined") return

    const PING_INTERVAL_MS = 10 * 60 * 1000 // 10 minutes
    const HEALTH_ENDPOINT = `${API_BASE_URL.replace(/\/api$/, "")}/healthz`

    const pingBackend = async () => {
      if (isRunningRef.current) return // Prevent overlapping requests
      isRunningRef.current = true

      try {
        const controller = new AbortController()
        const timeoutId = setTimeout(() => controller.abort(), 10000) // 10s timeout

        const response = await fetch(HEALTH_ENDPOINT, {
          method: "GET",
          credentials: "include", // Include cookies for auth if needed
          signal: controller.signal,
          // Prevent caching
          headers: {
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
          },
        })

        clearTimeout(timeoutId)

        if (response.ok) {
          const data = await response.json()
          console.log(`[Backend Health] ✅ Ping successful at ${new Date().toISOString()}`, data)
        } else {
          console.warn(`[Backend Health] ⚠️ Ping failed with status ${response.status} at ${new Date().toISOString()}`)
        }
      } catch (error) {
        if (error instanceof DOMException && error.name === "AbortError") {
          console.warn(`[Backend Health] ⚠️ Ping timed out at ${new Date().toISOString()}`)
        } else {
          console.error(`[Backend Health] ❌ Ping error at ${new Date().toISOString()}:`, error)
        }
      } finally {
        isRunningRef.current = false
      }
    }

    // Initial ping after 30 seconds (give time for app to fully load)
    const initialTimeout = setTimeout(() => {
      pingBackend()
    }, 30_000)

    // Set up recurring pings every 10 minutes
    intervalRef.current = setInterval(pingBackend, PING_INTERVAL_MS)

    // Cleanup on unmount
    return () => {
      clearTimeout(initialTimeout)
      if (intervalRef.current) {
        clearInterval(intervalRef.current)
      }
    }
  }, [])

  // This component renders nothing - it's purely for side effects
  return null
}