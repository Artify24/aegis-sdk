"use client";

import { useState, useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { motion, AnimatePresence } from "motion/react";
import {
  CheckCircle2,
  Filter,
  Radio,
  RefreshCw,
  Search,
  ShieldCheck,
} from "lucide-react";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/auth-context";
import { Project } from "@/lib/types";
import {
  ApprovalKind,
  ApprovalQueueFilter,
  FeedStatus,
  fetchApprovals,
} from "@/lib/approvals";
import { useLiveEvents } from "@/providers/live-events-provider";
import { ApprovalCard } from "@/components/approval-card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

const LIVE_BADGES: Record<
  FeedStatus,
  { label: string; cls: string; dot: string }
> = {
  connecting: {
    label: "Connecting",
    cls: "text-slate-400 border-slate-700 bg-slate-800/40",
    dot: "bg-slate-400",
  },
  live: {
    label: "Live",
    cls: "text-emerald-400 border-emerald-500/30 bg-emerald-500/10",
    dot: "bg-emerald-400 animate-pulse",
  },
  polling: {
    label: "Polling",
    cls: "text-sky-400 border-sky-500/30 bg-sky-500/10",
    dot: "bg-sky-400 animate-pulse",
  },
  offline: {
    label: "Offline",
    cls: "text-red-400 border-red-500/30 bg-red-500/10",
    dot: "bg-red-400",
  },
};

export default function ApprovalsPage() {
  const { activeWorkspace } = useAuth();
  const { feedStatus, pendingCount, refreshApprovals } = useLiveEvents();

  const [statusTab, setStatusTab] = useState<ApprovalQueueFilter>("PENDING");
  const [projectSelection, setProjectSelection] = useState<{
    workspaceId?: string;
    projectId: string;
  }>({ projectId: "" });
  const [riskFilter, setRiskFilter] = useState<string>("ALL");
  const [kindFilter, setKindFilter] = useState<ApprovalKind | "ALL">("ALL");
  const [search, setSearch] = useState<string>("");
  const [debouncedSearch, setDebouncedSearch] = useState<string>("");
  const [pageState, setPageState] = useState<{
    workspaceId?: string;
    page: number;
  }>({ page: 1 });
  const limit = 20;

  const selectedProjectId =
    projectSelection.workspaceId === activeWorkspace?.workspace_id
      ? projectSelection.projectId
      : "";
  const page =
    pageState.workspaceId === activeWorkspace?.workspace_id
      ? pageState.page
      : 1;

  const setSelectedProjectId = (projectId: string) => {
    setProjectSelection({
      workspaceId: activeWorkspace?.workspace_id,
      projectId,
    });
  };
  const setPage = (updater: number | ((prev: number) => number)) => {
    setPageState((prev) => {
      const current =
        prev.workspaceId === activeWorkspace?.workspace_id ? prev.page : 1;
      const next = typeof updater === "function" ? updater(current) : updater;
      return { workspaceId: activeWorkspace?.workspace_id, page: next };
    });
  };

  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedSearch(search);
      setPageState({ workspaceId: activeWorkspace?.workspace_id, page: 1 });
    }, 300);
    return () => clearTimeout(timer);
  }, [search, activeWorkspace?.workspace_id]);

  const { data: projects = [] } = useQuery<Project[]>({
    queryKey: ["projects", activeWorkspace?.workspace_id],
    queryFn: async () => {
      const { data } = await api.get("/projects", {
        params: { workspace_id: activeWorkspace?.workspace_id },
      });
      return (data || []).map((p: Record<string, unknown>) => ({
        ...p,
        id: String(p.project_id || p._id || p.id || ""),
      })) as Project[];
    },
    enabled: Boolean(activeWorkspace?.workspace_id),
  });

  const { data, isLoading, isFetching } = useQuery({
    queryKey: [
      "approvals",
      activeWorkspace?.workspace_id,
      statusTab,
      selectedProjectId,
      kindFilter,
      riskFilter,
      debouncedSearch,
      page,
    ],
    queryFn: () =>
      fetchApprovals({
        workspaceId: activeWorkspace?.workspace_id,
        projectId: selectedProjectId || undefined,
        status: statusTab,
        approvalKind: kindFilter,
        riskLevel: riskFilter,
        search: debouncedSearch,
        page,
        limit,
      }),
    enabled: Boolean(activeWorkspace?.workspace_id),
    refetchInterval: feedStatus === "live" ? 15000 : 5000,
    placeholderData: (prev) => prev,
  });

  const approvals = data?.data || [];
  const meta = data?.meta || {
    total: 0,
    page: 1,
    limit,
    has_next: false,
  };
  const totalPages = Math.max(1, Math.ceil(meta.total / limit));
  const badge = LIVE_BADGES[feedStatus] ?? LIVE_BADGES.offline;

  return (
    <div className="max-w-7xl mx-auto space-y-6 pb-20">
      {/* Page Header */}
      <div className="flex flex-col sm:flex-row items-start sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-3xl font-display font-bold mb-1 text-slate-50 flex items-center gap-3">
            <ShieldCheck className="w-8 h-8 text-sky-400" />
            Approval Queue
          </h1>
          <p className="text-slate-400">
            Review and authorize high-risk tool executions out-of-band in real
            time.
          </p>
        </div>

        <div className="flex items-center gap-2.5">
          <span
            data-testid="approvals-feed-status"
            title="Realtime event feed status"
            className={cn(
              "px-3 py-1.5 rounded-full text-xs font-semibold flex items-center gap-2 border",
              badge.cls
            )}
          >
            <Radio className="w-3.5 h-3.5" />
            <span className={cn("w-1.5 h-1.5 rounded-full", badge.dot)} />
            {badge.label}
          </span>
          <Button
            variant="outline"
            size="sm"
            onClick={refreshApprovals}
            className="border-slate-800 bg-slate-900/50 text-slate-300 hover:bg-slate-800 rounded-full"
          >
            <RefreshCw
              className={cn("w-3.5 h-3.5 mr-1.5", isFetching && "animate-spin")}
            />
            Refresh
          </Button>
        </div>
      </div>

      {/* Tabs */}
      <div className="flex items-center gap-2 border-b border-slate-800/60 pb-px">
        {(
          [
            { id: "PENDING", label: "Pending", count: pendingCount },
            { id: "HISTORY", label: "History" },
            { id: "ALL", label: "All" },
          ] as { id: ApprovalQueueFilter; label: string; count?: number }[]
        ).map((tab) => {
          const active = statusTab === tab.id;
          return (
            <button
              key={tab.id}
              onClick={() => {
                setStatusTab(tab.id);
                setPage(1);
              }}
              className={cn(
                "px-4 py-3 text-sm font-medium transition-all relative flex items-center gap-2",
                active
                  ? "text-sky-400"
                  : "text-slate-400 hover:text-slate-200 hover:bg-slate-800/30 rounded-t-lg"
              )}
            >
              {tab.label}
              {typeof tab.count === "number" && tab.count > 0 && (
                <span className="px-2 py-0.5 rounded-full text-xs font-mono bg-amber-500/20 text-amber-300 border border-amber-500/30">
                  {tab.count}
                </span>
              )}
              {active && (
                <motion.div
                  layoutId="approvalsActiveTab"
                  className="absolute bottom-0 left-0 right-0 h-0.5 bg-sky-400 rounded-t-full"
                />
              )}
            </button>
          );
        })}
      </div>

      {/* Filter Bar */}
      <div className="flex flex-col md:flex-row gap-3">
        <div className="flex bg-slate-900/50 border border-slate-800/60 rounded-xl px-3 py-1.5 items-center shrink-0">
          <span className="text-xs text-slate-400 mr-2 font-medium">
            Project:
          </span>
          <select
            aria-label="Filter by project"
            value={selectedProjectId}
            onChange={(e) => {
              setSelectedProjectId(e.target.value);
              setPage(1);
            }}
            className="bg-transparent text-sm text-slate-200 border-none outline-none focus:ring-0 cursor-pointer"
          >
            <option value="" className="bg-slate-950 text-slate-200">
              All projects
            </option>
            {projects.map((p) => (
              <option
                key={p.id}
                value={p.id}
                className="bg-slate-950 text-slate-200"
              >
                {p.name}
              </option>
            ))}
          </select>
        </div>

        <div className="flex bg-slate-900/50 border border-slate-800/60 rounded-xl px-3 py-1.5 items-center shrink-0">
          <Filter className="w-3.5 h-3.5 text-slate-400 mr-2" />
          <span className="text-xs text-slate-400 mr-2 font-medium">Risk:</span>
          <select
            aria-label="Filter by approval kind"
            value={kindFilter}
            onChange={(e) => {
              setKindFilter(e.target.value as ApprovalKind | "ALL");
              setPage(1);
            }}
            className="bg-transparent text-sm text-slate-200 border-none outline-none focus:ring-0 cursor-pointer mr-2"
          >
            <option value="ALL" className="bg-slate-950 text-slate-200">
              All types
            </option>
            <option value="TOOL_APPROVAL" className="bg-slate-950 text-slate-200">
              Tool Approvals
            </option>
            <option value="POLICY_OVERRIDE" className="bg-slate-950 text-slate-200">
              Policy Overrides
            </option>
            <option value="SECURITY_OVERRIDE" className="bg-slate-950 text-slate-200">
              Security Overrides
            </option>
          </select>
          <select
            aria-label="Filter by risk level"
            value={riskFilter}
            onChange={(e) => {
              setRiskFilter(e.target.value);
              setPage(1);
            }}
            className="bg-transparent text-sm text-slate-200 border-none outline-none focus:ring-0 cursor-pointer"
          >
            <option value="ALL" className="bg-slate-950 text-slate-200">
              All levels
            </option>
            <option value="CRITICAL" className="bg-slate-950 text-slate-200">
              CRITICAL
            </option>
            <option value="HIGH" className="bg-slate-950 text-slate-200">
              HIGH
            </option>
            <option value="MEDIUM" className="bg-slate-950 text-slate-200">
              MEDIUM
            </option>
            <option value="LOW" className="bg-slate-950 text-slate-200">
              LOW
            </option>
          </select>
        </div>

        <div className="relative flex-1">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-slate-500" />
          <Input
            placeholder="Search by tool name, execution ID, or policy reason..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="pl-9 bg-slate-900/50 border-slate-800/60 focus-visible:ring-sky-500/50 rounded-xl w-full"
          />
        </div>
      </div>

      {/* Queue List */}
      {isLoading ? (
        <div className="space-y-4">
          {[1, 2, 3].map((i) => (
            <div
              key={i}
              className="h-44 rounded-2xl border border-slate-800/60 bg-slate-900/40 animate-pulse p-5"
            />
          ))}
        </div>
      ) : approvals.length === 0 ? (
        <div className="py-20 text-center border border-slate-800/50 border-dashed rounded-2xl bg-slate-900/20 backdrop-blur-sm">
          <CheckCircle2 className="w-12 h-12 text-emerald-500/60 mx-auto mb-4" />
          <h3 className="text-xl font-semibold text-slate-200 mb-2">
            {statusTab === "PENDING"
              ? "No pending approvals"
              : "No approval records found"}
          </h3>
          <p className="text-slate-500 max-w-md mx-auto text-sm">
            {statusTab === "PENDING"
              ? "When an agent operating in dashboard HITL mode triggers a high-risk tool, it will appear here in real time."
              : "Adjust your filters or search query to inspect past approval decisions."}
          </p>
        </div>
      ) : (
        <AnimatePresence mode="popLayout">
          <div className="space-y-4">
            {approvals.map((approval) => (
              <motion.div
                key={approval.approval_id}
                layout
                initial={{ opacity: 0, y: 8 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -8 }}
                transition={{ duration: 0.18 }}
              >
                <ApprovalCard approval={approval} />
              </motion.div>
            ))}
          </div>
        </AnimatePresence>
      )}

      {/* Pagination */}
      {meta.total > limit && (
        <div className="flex items-center justify-between pt-4 border-t border-slate-800/60 text-sm text-slate-400">
          <span>
            Page {page} of {totalPages} ({meta.total} total)
          </span>
          <div className="flex items-center gap-2">
            <Button
              size="sm"
              variant="outline"
              disabled={page <= 1}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              className="border-slate-800 bg-slate-900/50 text-slate-300"
            >
              Previous
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={!meta.has_next}
              onClick={() => setPage((p) => p + 1)}
              className="border-slate-800 bg-slate-900/50 text-slate-300"
            >
              Next
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
