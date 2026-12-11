"use client"

import { useEffect, useRef, useState } from "react"
import { useQueryClient } from "@tanstack/react-query"

import type { FeedStatus } from "@/components/app/live-events-provider"
import { ApiError, refreshAccessToken } from "@/lib/api"
import { fetchWsTicket, getWsBaseUrl } from "@/lib/approvals"
import { keys, mapExecution } from "@/lib/queries"
import type { ExecutionSummary } from "@/lib/types"

const LIVE_TYPES = new Set(["new_execution", "execution.parked", "execution.resumed", "execution.outcome"])
const FRESH_MS = 2400

/**
 * Subscribes to one project's feed. New runs refresh the request queries and
 * are reported as "fresh" for a moment so their rows can slide in.
 */
export function useLiveExecutions(
  projectId: string | undefined,
  onEvent?: (e: ExecutionSummary, type: string) => void
) {
  const queryClient = useQueryClient()
  const [status, setStatus] = useState<FeedStatus>("connecting")
  const [fresh, setFresh] = useState<ReadonlySet<string>>(() => new Set())
  const onEventRef = useRef(onEvent)
  useEffect(() => {
    onEventRef.current = onEvent
  }, [onEvent])

  useEffect(() => {
    if (!projectId) return
    let closed = false
    let retry = 0
    let authRetry = 0
    let ws: WebSocket | null = null
    let heartbeat: ReturnType<typeof setInterval> | null = null
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null
    const timers = new Set<ReturnType<typeof setTimeout>>()

    const markFresh = (id: string) => {
      setFresh((prev) => new Set(prev).add(id))
      const t = setTimeout(() => {
        timers.delete(t)
        setFresh((prev) => {
          const next = new Set(prev)
          next.delete(id)
          return next
        })
      }, FRESH_MS)
      timers.add(t)
    }

    const scheduleReconnect = () => {
      if (closed) return
      const delay = Math.min(1000 * 2 ** retry, 30_000)
      retry += 1
      reconnectTimer = setTimeout(() => void connect(), delay)
    }

    const connect = async () => {
      if (closed) return
      let ticket: string
      try {
        ticket = await fetchWsTicket("project", projectId)
      } catch (err) {
        if (closed) return
        if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
          setStatus("offline")
          return
        }
        setStatus("polling")
        scheduleReconnect()
        return
      }
      if (closed || !ticket) return
      try {
        ws = new WebSocket(
          `${getWsBaseUrl()}/api/ws/project/${encodeURIComponent(projectId)}?ticket=${encodeURIComponent(ticket)}`
        )
      } catch {
        setStatus("polling")
        scheduleReconnect()
        return
      }

      ws.onopen = () => {
        retry = 0
        authRetry = 0
        setStatus("live")
        heartbeat = setInterval(() => {
          if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ action: "ping" }))
        }, 25_000)
      }

      ws.onmessage = (msg) => {
        let payload: { type?: string; execution?: unknown }
        try {
          payload = JSON.parse(String(msg.data))
        } catch {
          return
        }
        if (!payload.type || !LIVE_TYPES.has(payload.type) || !payload.execution) return
        const exec = mapExecution(payload.execution, projectId)
        if (payload.type === "new_execution" && exec.id) markFresh(exec.id)
        void queryClient.invalidateQueries({ queryKey: ["executions"] })
        void queryClient.invalidateQueries({ queryKey: ["kpis"] })
        void queryClient.invalidateQueries({ queryKey: ["risk"] })
        if (exec.id) void queryClient.invalidateQueries({ queryKey: keys.execution(exec.id) })
        onEventRef.current?.(exec, payload.type)
      }

      ws.onclose = (ev) => {
        if (heartbeat) clearInterval(heartbeat)
        heartbeat = null
        ws = null
        if (closed) return
        if (ev.code === 4401) {
          if (authRetry < 2) {
            authRetry += 1
            setStatus("polling")
            void refreshAccessToken().then((ok) => {
              if (closed) return
              if (ok) {
                retry = 0
                void connect()
              } else setStatus("offline")
            })
            return
          }
          setStatus("offline")
          return
        }
        if (ev.code === 4403) {
          setStatus("offline")
          return
        }
        setStatus(retry >= 3 ? "polling" : "connecting")
        scheduleReconnect()
      }

      ws.onerror = () => ws?.close()
    }

    void connect()
    return () => {
      closed = true
      if (reconnectTimer) clearTimeout(reconnectTimer)
      if (heartbeat) clearInterval(heartbeat)
      timers.forEach(clearTimeout)
      if (ws) {
        ws.onclose = null
        ws.close()
      }
    }
  }, [projectId, queryClient])

  return { status: projectId ? status : ("offline" as FeedStatus), fresh }
}
