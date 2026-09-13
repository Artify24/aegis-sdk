"use client";

import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

export type LiveExecutionEvent = {
  execution_id: string;
  status: string;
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
  const base = process.env.NEXT_PUBLIC_API_URL || "https://aegis-sdk-backend.vercel.app/api";
  return base.replace(/^http/i, "ws").replace(/\/api\/?$/, "");
}

/**
 * Subscribes to the backend WebSocket feed for a project and refreshes
 * react-query caches whenever a new execution is ingested by the SDK.
 * Falls back to interval polling (via refetchInterval) when the socket
 * cannot connect — e.g. serverless deployments without WS support.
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
    let heartbeat: ReturnType<typeof setInterval> | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;

    const invalidate = () => {
      void queryClient.invalidateQueries({ queryKey: ["requests", projectId] });
      void queryClient.invalidateQueries({ queryKey: ["requests"] });
    };

    const handleEvent = (e: LiveExecutionEvent) => {
      setLatest(e);
      invalidate();
      onEventRef.current?.(e);
      if (e.status === "BLOCKED") {
        toast.warning("Request blocked by Aegis", { description: e.summary });
      } else if (e.status === "FAILED") {
        toast.error("Request failed", { description: e.summary });
      }
    };

    const connect = () => {
      if (closed) return;
      const token =
        typeof window !== "undefined" ? localStorage.getItem("aegis_access_token") : null;
      if (!token) {
        setStatus("offline");
        return;
      }
      const url = `${wsBaseUrl()}/api/ws/project/${projectId}?token=${encodeURIComponent(token)}`;
      try {
        ws = new WebSocket(url);
      } catch {
        setStatus("polling");
        scheduleReconnect();
        return;
      }

      ws.onopen = () => {
        retry = 0;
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
          if (payload.type === "new_execution" && payload.execution) {
            handleEvent(payload.execution as LiveExecutionEvent);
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
        // 4401 = auth rejected — token expired; stop instead of hot-looping.
        if (ev.code === 4401 || ev.code === 4403) {
          setStatus("polling");
          invalidate();
          return;
        }
        setStatus(retry >= 3 ? "polling" : "connecting");
        scheduleReconnect();
      };

      ws.onerror = () => {
        ws?.close();
      };
    };

    const scheduleReconnect = () => {
      if (closed) return;
      const delay = Math.min(1000 * 2 ** retry, 30000);
      retry += 1;
      reconnectTimer = setTimeout(connect, delay);
    };

    connect();

    return () => {
      closed = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      if (heartbeat) clearInterval(heartbeat);
      ws?.close();
    };
  }, [projectId, queryClient]);

  return { status, latest };
}
