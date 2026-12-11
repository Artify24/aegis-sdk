"use client"

import { createContext, useContext, useEffect, useRef, useState } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { useRouter } from "next/navigation"

import { useAuth } from "@/components/app/auth-provider"
import { toast } from "@/components/ui/toast"
import { ApiError, refreshAccessToken } from "@/lib/api"
import { type ApprovalRecord, fetchWsTicket, getWsBaseUrl } from "@/lib/approvals"
import { keys, useApprovalCount } from "@/lib/queries"

/**
 * One WebSocket per workspace: approvals and parked runs arrive here and
 * refresh the cached queries. Ported from the old LiveEventsProvider.
 */

export type FeedStatus = "connecting" | "live" | "polling" | "offline"

interface LiveEventsValue {
  feedStatus: FeedStatus
  pendingCount: number
  lastEventAt: number | null
}

const LiveEventsContext = createContext<LiveEventsValue>({
  feedStatus: "offline",
  pendingCount: 0,
  lastEventAt: null,
})

const BASE_DELAY = 1000
const MAX_DELAY = 15_000
const HEARTBEAT = 25_000

export function LiveEventsProvider({ children }: { children: React.ReactNode }) {
  const { user, workspace } = useAuth()
  const workspaceId = workspace?.workspace_id ?? null
  const queryClient = useQueryClient()
  const router = useRouter()
  const routerRef = useRef(router)
  useEffect(() => {
    routerRef.current = router
  }, [router])

  const [socketStatus, setSocketStatus] = useState<FeedStatus>("connecting")
  const [lastEventAt, setLastEventAt] = useState<number | null>(null)
  const notified = useRef(new Set<string>())

  const feedStatus: FeedStatus = !user || !workspaceId ? "offline" : socketStatus
  const count = useApprovalCount(feedStatus === "live" ? 30_000 : 10_000)

  useEffect(() => {
    if (!user || !workspaceId) return

    let cancelled = false
    let attempt = 0
    let authRetry = 0
    let socket: WebSocket | null = null
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null
    let heartbeat: ReturnType<typeof setInterval> | null = null

    const refreshApprovals = () => {
      void queryClient.invalidateQueries({ queryKey: ["approvals"] })
      void queryClient.invalidateQueries({ queryKey: keys.approvalCount(workspaceId) })
    }
    const refreshExecution = (id?: string) => {
      void queryClient.invalidateQueries({ queryKey: ["executions"] })
      void queryClient.invalidateQueries({ queryKey: ["risk"] })
      void queryClient.invalidateQueries({ queryKey: ["kpis"] })
      void queryClient.invalidateQueries({ queryKey: ["charts"] })
      void queryClient.invalidateQueries({ queryKey: ["tool-mix"] })
      if (id) void queryClient.invalidateQueries({ queryKey: keys.execution(id) })
    }

    const teardown = () => {
      if (heartbeat) clearInterval(heartbeat)
      heartbeat = null
      if (socket) {
        socket.onclose = null
        socket.onerror = null
        socket.onmessage = null
        try {
          socket.close(1000, "cleanup")
        } catch {
          // already closed
        }
        socket = null
      }
    }

    const scheduleReconnect = () => {
      if (cancelled) return
      const delay = Math.min(BASE_DELAY * 2 ** attempt, MAX_DELAY)
      attempt += 1
      reconnectTimer = setTimeout(() => void connect(), delay)
    }

    const onMessage = (event: MessageEvent) => {
      let payload: {
        type?: string
        approval?: ApprovalRecord
        execution?: { execution_id?: string; summary?: string }
        pending?: number
        workspace_id?: string
      }
      try {
        payload = JSON.parse(String(event.data))
      } catch {
        return
      }
      if (payload.type === "pong") return
      setLastEventAt(Date.now())

      switch (payload.type) {
        case "approval.created": {
          refreshApprovals()
          const a = payload.approval
          if (!a) return
          if (a.execution_id) refreshExecution(a.execution_id)
          if (notified.current.has(a.approval_id)) return
          notified.current.add(a.approval_id)
          toast.add({
            type: "warning",
            priority: "high",
            title: `${a.tool_name || "A call"} is waiting for you`,
            description: a.reason || "Aegis held this call until a person decides.",
            actionProps: {
              children: "Review",
              onClick: () => routerRef.current.push(`/dashboard/approvals?focus=${encodeURIComponent(a.approval_id)}`),
            },
          })
          return
        }
        case "approval.updated":
        case "approval.expired": {
          refreshApprovals()
          if (payload.approval?.approval_id) {
            void queryClient.invalidateQueries({ queryKey: keys.approval(payload.approval.approval_id) })
          }
          if (payload.approval?.execution_id) refreshExecution(payload.approval.execution_id)
          return
        }
        case "approval.count": {
          if (typeof payload.pending === "number") {
            queryClient.setQueryData(keys.approvalCount(payload.workspace_id || workspaceId), {
              pending: payload.pending,
              workspace_id: payload.workspace_id || workspaceId,
            })
          }
          void queryClient.invalidateQueries({ queryKey: ["approvals"] })
          return
        }
        case "new_execution":
        case "execution.parked":
        case "execution.resumed":
        case "execution.outcome": {
          const exec = payload.execution
          refreshExecution(exec?.execution_id)
          if (payload.type !== "execution.outcome") refreshApprovals()
          const key = `${payload.type}:${exec?.execution_id ?? ""}`
          if (payload.type === "execution.resumed" && !notified.current.has(key)) {
            notified.current.add(key)
            toast.add({
              type: "success",
              title: "Held call resumed",
              description: exec?.summary || "The agent picked up where it stopped.",
            })
          }
          return
        }
      }
    }

    const connect = async () => {
      if (cancelled) return
      teardown()
      let ticket: string
      try {
        ticket = await fetchWsTicket("workspace", workspaceId)
      } catch (err) {
        if (cancelled) return
        if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
          setSocketStatus("offline")
          return
        }
        setSocketStatus("polling")
        scheduleReconnect()
        return
      }
      if (cancelled || !ticket) return

      const url = `${getWsBaseUrl()}/api/ws/workspace/${encodeURIComponent(workspaceId)}?ticket=${encodeURIComponent(ticket)}`
      let ws: WebSocket
      try {
        ws = new WebSocket(url)
      } catch {
        setSocketStatus("polling")
        scheduleReconnect()
        return
      }
      socket = ws

      ws.onopen = () => {
        if (cancelled) return
        attempt = 0
        authRetry = 0
        setSocketStatus("live")
        refreshApprovals()
        heartbeat = setInterval(() => {
          if (ws.readyState === WebSocket.OPEN) {
            try {
              ws.send(JSON.stringify({ action: "ping" }))
            } catch {
              // the close handler reconnects
            }
          }
        }, HEARTBEAT)
      }
      ws.onmessage = onMessage
      ws.onerror = () => {
        if (!cancelled) setSocketStatus("polling")
      }
      ws.onclose = (ev) => {
        if (heartbeat) clearInterval(heartbeat)
        heartbeat = null
        if (cancelled) return
        if (ev.code === 4401) {
          if (authRetry < 2) {
            authRetry += 1
            setSocketStatus("polling")
            void refreshAccessToken().then((fresh) => {
              if (cancelled) return
              if (fresh) {
                attempt = 0
                void connect()
              } else setSocketStatus("offline")
            })
            return
          }
          setSocketStatus("offline")
          return
        }
        if (ev.code === 4403) {
          setSocketStatus("offline")
          return
        }
        setSocketStatus("polling")
        scheduleReconnect()
      }
    }

    void connect()
    return () => {
      cancelled = true
      if (reconnectTimer) clearTimeout(reconnectTimer)
      teardown()
    }
  }, [user, workspaceId, queryClient])

  return (
    <LiveEventsContext.Provider
      value={{ feedStatus, pendingCount: count.data?.pending ?? 0, lastEventAt }}
    >
      {children}
    </LiveEventsContext.Provider>
  )
}

export function useLiveEvents() {
  return useContext(LiveEventsContext)
}
