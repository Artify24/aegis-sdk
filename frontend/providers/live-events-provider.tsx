"use client";

import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
} from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { useAuth } from "@/contexts/auth-context";
import { refreshAccessToken } from "@/lib/api";
import {
  ApprovalRecord,
  FeedStatus,
  fetchApprovalCount,
  fetchWsTicket,
  getWsBaseUrl,
} from "@/lib/approvals";

interface LiveEventsContextType {
  feedStatus: FeedStatus;
  pendingCount: number;
  lastEventAt: string | null;
  refreshApprovals: () => void;
}

const LiveEventsContext = createContext<LiveEventsContextType | undefined>(
  undefined
);

const MAX_RECONNECT_DELAY_MS = 15000;
const BASE_RECONNECT_DELAY_MS = 1000;
const HEARTBEAT_INTERVAL_MS = 25000;

export function LiveEventsProvider({
  children,
}: {
  children: React.ReactNode;
}) {
  const { user, activeWorkspace } = useAuth();
  const queryClient = useQueryClient();
  const router = useRouter();
  const workspaceId = activeWorkspace?.workspace_id || null;

  const [socketStatus, setSocketStatus] = useState<FeedStatus>("connecting");
  const [lastEventAt, setLastEventAt] = useState<string | null>(null);

  const attemptRef = useRef(0);
  const wsRef = useRef<WebSocket | null>(null);
  const notifiedIdsRef = useRef<Set<string>>(new Set());

  const feedStatus: FeedStatus =
    !user || !workspaceId ? "offline" : socketStatus;

  const { data: countData } = useQuery({
    queryKey: ["approvals-count", workspaceId],
    queryFn: () =>
      fetchApprovalCount({
        workspaceId: workspaceId || undefined,
      }),
    enabled: Boolean(user && workspaceId),
    refetchInterval: feedStatus === "live" ? 15000 : 5000,
    placeholderData: (prev) => prev,
  });

  const refreshApprovals = useCallback(() => {
    queryClient.invalidateQueries({ queryKey: ["approvals"] });
    queryClient.invalidateQueries({ queryKey: ["approvals-count"] });
  }, [queryClient]);

  useEffect(() => {
    if (!user || !workspaceId) {
      return;
    }

    let cancelled = false;
    let authRetry = 0;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let heartbeatTimer: ReturnType<typeof setInterval> | null = null;

    const cleanupSocket = () => {
      if (heartbeatTimer) {
        clearInterval(heartbeatTimer);
        heartbeatTimer = null;
      }
      if (wsRef.current) {
        try {
          wsRef.current.close(1000, "Cleanup");
        } catch {
          // ignore close errors during teardown
        }
        wsRef.current = null;
      }
    };

    const scheduleReconnect = () => {
      if (cancelled) return;
      const delay = Math.min(
        BASE_RECONNECT_DELAY_MS * Math.pow(2, attemptRef.current),
        MAX_RECONNECT_DELAY_MS
      );
      attemptRef.current += 1;
      reconnectTimer = setTimeout(() => {
        void connect();
      }, delay);
    };

    const connect = async () => {
      if (cancelled) return;
      cleanupSocket();

      let ticket: string;
      try {
        ticket = await fetchWsTicket("workspace", workspaceId);
      } catch (err: unknown) {
        if (cancelled) return;
        const status = (err as { response?: { status?: number } })?.response?.status;
        if (status === 401 || status === 403) {
          setSocketStatus("offline");
          return;
        }
        setSocketStatus("polling");
        scheduleReconnect();
        return;
      }
      if (cancelled || !ticket) return;

      const wsUrl = `${getWsBaseUrl()}/api/ws/workspace/${encodeURIComponent(
        workspaceId
      )}?ticket=${encodeURIComponent(ticket)}`;

      let socket: WebSocket;
      try {
        socket = new WebSocket(wsUrl);
      } catch {
        requestAnimationFrame(() => {
          if (!cancelled) setSocketStatus("polling");
        });
        scheduleReconnect();
        return;
      }
      wsRef.current = socket;

      socket.onopen = () => {
        if (cancelled) {
          socket.close(1000);
          return;
        }
        attemptRef.current = 0;
        authRetry = 0;
        setSocketStatus("live");
        queryClient.invalidateQueries({ queryKey: ["approvals"] });
        queryClient.invalidateQueries({
          queryKey: ["approvals-count", workspaceId],
        });

        heartbeatTimer = setInterval(() => {
          if (socket.readyState === WebSocket.OPEN) {
            try {
              socket.send(JSON.stringify({ action: "ping" }));
            } catch {
              // ignore heartbeat write error
            }
          }
        }, HEARTBEAT_INTERVAL_MS);
      };

      socket.onmessage = (event) => {
        if (cancelled) return;
        try {
          const payload = JSON.parse(event.data) as {
            type?: string;
            approval?: ApprovalRecord;
            execution?: {
              execution_id?: string;
              status?: string;
              outcome?: string;
              summary?: string;
            };
            pending?: number;
            workspace_id?: string;
          };
          setLastEventAt(new Date().toISOString());

          if (payload.type === "pong") {
            return;
          }

          if (payload.type === "approval.created" && payload.approval) {
            const ticket = payload.approval;
            queryClient.invalidateQueries({ queryKey: ["approvals"] });
            queryClient.invalidateQueries({
              queryKey: ["approvals-count", workspaceId],
            });
            if (ticket.execution_id) {
              queryClient.invalidateQueries({
                queryKey: ["request", ticket.execution_id],
              });
            }

            if (!notifiedIdsRef.current.has(ticket.approval_id)) {
              notifiedIdsRef.current.add(ticket.approval_id);
              toast.warning(`Approval required: ${ticket.tool_name}`, {
                description:
                  ticket.reason ||
                  `Risk level ${ticket.risk_level} awaits operator decision.`,
                action: {
                  label: "Review",
                  onClick: () => router.push("/dashboard/approvals"),
                },
              });
            }
            return;
          }

          if (
            payload.type === "approval.updated" ||
            payload.type === "approval.expired"
          ) {
            queryClient.invalidateQueries({ queryKey: ["approvals"] });
            queryClient.invalidateQueries({
              queryKey: ["approvals-count", workspaceId],
            });
            if (payload.approval?.execution_id) {
              queryClient.invalidateQueries({
                queryKey: ["request", payload.approval.execution_id],
              });
            }
            return;
          }

          if (
            payload.type === "approval.count" &&
            typeof payload.pending === "number"
          ) {
            queryClient.setQueryData(
              ["approvals-count", payload.workspace_id || workspaceId],
              {
                pending: payload.pending,
                workspace_id: payload.workspace_id || workspaceId,
              }
            );
            queryClient.invalidateQueries({ queryKey: ["approvals"] });
            return;
          }

          if (
            (payload.type === "execution.parked" ||
              payload.type === "execution.resumed" ||
              payload.type === "execution.outcome") &&
            payload.execution
          ) {
            const exec = payload.execution;
            queryClient.invalidateQueries({ queryKey: ["requests"] });
            if (exec.execution_id) {
              queryClient.invalidateQueries({
                queryKey: ["request", exec.execution_id],
              });
            }
            if (
              payload.type === "execution.parked" ||
              payload.type === "execution.resumed"
            ) {
              queryClient.invalidateQueries({ queryKey: ["approvals"] });
              queryClient.invalidateQueries({
                queryKey: ["approvals-count", workspaceId],
              });
            }
            const evKey = `${payload.type}:${exec.execution_id || ""}`;
            if (payload.type === "execution.resumed" && !notifiedIdsRef.current.has(evKey)) {
              notifiedIdsRef.current.add(evKey);
              toast.success("Parked execution resumed", {
                description: exec.summary || exec.execution_id,
              });
            }
          }
        } catch {
          // ignore malformed frames
        }
      };

      socket.onerror = () => {
        if (!cancelled) {
          setSocketStatus("polling");
        }
      };

      socket.onclose = (event) => {
        if (heartbeatTimer) {
          clearInterval(heartbeatTimer);
          heartbeatTimer = null;
        }
        if (cancelled) return;

        if (event.code === 4401) {
          if (authRetry < 2) {
            authRetry += 1;
            setSocketStatus("polling");
            void refreshAccessToken().then((fresh) => {
              if (cancelled) return;
              if (fresh) {
                attemptRef.current = 0;
                void connect();
              } else {
                setSocketStatus("offline");
              }
            });
            return;
          }
          setSocketStatus("offline");
          return;
        }
        if (event.code === 4403) {
          setSocketStatus("offline");
          return;
        }
        setSocketStatus("polling");
        scheduleReconnect();
      };
    };

    void connect();

    return () => {
      cancelled = true;
      if (reconnectTimer) {
        clearTimeout(reconnectTimer);
      }
      cleanupSocket();
    };
  }, [user, workspaceId, queryClient, router]);

  return (
    <LiveEventsContext.Provider
      value={{
        feedStatus,
        pendingCount: countData?.pending ?? 0,
        lastEventAt,
        refreshApprovals,
      }}
    >
      {children}
    </LiveEventsContext.Provider>
  );
}

export function useLiveEvents(): LiveEventsContextType {
  const ctx = useContext(LiveEventsContext);
  if (!ctx) {
    throw new Error("useLiveEvents must be used within a LiveEventsProvider");
  }
  return ctx;
}
