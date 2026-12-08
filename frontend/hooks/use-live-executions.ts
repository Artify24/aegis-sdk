"use client";

import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { refreshAccessToken } from "@/lib/api";
import { fetchWsTicket } from "@/lib/approvals";

export type LiveExecutionEvent = {
  execution_id: string;
  status: string;
  outcome?: string;
  block_kind?: string;
  approval_kind?: string;
  display_model?: string;
  resumed_from_parked_id?: string | null;
  risk_level: string;
  governance: number;
  duration_ms: number;
  tools_used: string[];
  created_at: string;
  summary: string;
  model: string;
  tokens_used: number;
};

export type FeedStatus = "connecting" | "live" | "polling" | "offline";

function wsBaseUrl(): string {
  const wsEnv = process.env.NEXT_PUBLIC_WS_URL;
  if (wsEnv) return wsEnv.replace(/\/$/, "");
  const base = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000/api";
  return base.replace(/^http/i, "ws").replace(/\/api\/?$/, "");
}

/**
 * Subscribes to the backend WebSocket feed for a project and refreshes
 * react-query caches whenever a new execution is ingested by the SDK.
 * Falls back to interval polling (via refetchInterval) on transient errors.
 */
export function useLiveExecutions(projectId: string | undefined, onEvent?: (e: LiveExecutionEvent) => void) {
  const queryClient = useQueryClient();
  const [status, setStatus] = useState<FeedStatus>("connecting");
  const [latest, setLatest] = useState<LiveExecutionEvent | null>(null);
  const onEventRef = useRef(onEvent);

  useEffect(() => {
    onEventRef.current = onEvent;
  }, [onEvent]);

  useEffect(() => {
    if (!projectId) return;
    let ws: WebSocket | null = null;
    let closed = false;
    let retry = 0;
    let authRetry = 0;
    let heartbeat: ReturnType<typeof setInterval> | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;

    const invalidate = () => {
      void queryClient.invalidateQueries({ queryKey: ["requests", projectId] });
      void queryClient.invalidateQueries({ queryKey: ["requests"] });
    };

    const seenFrames = new Set<string>();
    const handleEvent = (e: LiveExecutionEvent, eventType: string) => {
      setLatest(e);
      invalidate();
      void queryClient.invalidateQueries({ queryKey: ["request", e.execution_id] });
      onEventRef.current?.(e);
      const dedupeKey = `${eventType}:${e.execution_id}:${e.status}`;
      if (seenFrames.has(dedupeKey)) {
        return;
      }
      seenFrames.add(dedupeKey);
      if (eventType === "execution.resumed") {
        toast.success("Parked execution resumed", { description: e.summary });
      } else if (e.status === "PARKED" || eventType === "execution.parked") {
        toast.warning("Execution parked awaiting decision", { description: e.summary });
      } else if (e.status === "BLOCKED") {
        toast.warning("Request blocked by Aegis", { description: e.summary });
      } else if (e.status === "FAILED") {
        toast.error("Request failed", { description: e.summary });
      }
    };

    const scheduleReconnect = () => {
      if (closed) return;
      const delay = Math.min(1000 * 2 ** retry, 30000);
      retry += 1;
      reconnectTimer = setTimeout(() => {
        void connect();
      }, delay);
    };

    const connect = async () => {
      if (closed) return;
      let ticket: string;
      try {
        ticket = await fetchWsTicket("project", projectId);
      } catch (err: unknown) {
        if (closed) return;
        const errStatus = (err as { response?: { status?: number } })?.response?.status;
        if (errStatus === 401 || errStatus === 403) {
          setStatus("offline");
          return;
        }
        setStatus("polling");
        scheduleReconnect();
        return;
      }
      if (closed || !ticket) return;
      const url = `${wsBaseUrl()}/api/ws/project/${encodeURIComponent(projectId)}?ticket=${encodeURIComponent(ticket)}`;
      try {
        ws = new WebSocket(url);
      } catch {
        setStatus("polling");
        scheduleReconnect();
        return;
      }

      ws.onopen = () => {
        retry = 0;
        authRetry = 0;
        setStatus("live");
        heartbeat = setInterval(() => {
          if (ws?.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ action: "ping" }));
          }
        }, 25000);
      };

      ws.onmessage = (msg) => {
        try {
          const payload = JSON.parse(msg.data as string);
          if (
            (payload.type === "new_execution" ||
              payload.type === "execution.parked" ||
              payload.type === "execution.resumed" ||
              payload.type === "execution.outcome") &&
            payload.execution
          ) {
            handleEvent(payload.execution as LiveExecutionEvent, String(payload.type));
          }
        } catch {
          /* ignore malformed frames */
        }
      };

      ws.onclose = (ev) => {
        if (heartbeat) clearInterval(heartbeat);
        heartbeat = null;
        ws = null;
        if (closed) return;
        if (ev.code === 4401) {
          if (authRetry < 2) {
            authRetry += 1;
            setStatus("polling");
            void refreshAccessToken().then((fresh) => {
              if (closed) return;
              if (fresh) {
                retry = 0;
                void connect();
              } else {
                setStatus("offline");
                invalidate();
              }
            });
            return;
          }
          setStatus("offline");
          invalidate();
          return;
        }
        if (ev.code === 4403) {
          setStatus("offline");
          return;
        }
        setStatus(retry >= 3 ? "polling" : "connecting");
        scheduleReconnect();
      };

      ws.onerror = () => {
        ws?.close();
      };
    };

    void connect();

    return () => {
      closed = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      if (heartbeat) clearInterval(heartbeat);
      ws?.close();
    };
  }, [projectId, queryClient]);

  return { status, latest };
}
