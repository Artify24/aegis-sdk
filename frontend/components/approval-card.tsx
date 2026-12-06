"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { toast } from "sonner";
import {
  AlertTriangle,
  Check,
  Clock,
  ExternalLink,
  Hash,
  ShieldAlert,
  ShieldCheck,
  Terminal,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  ApprovalDecisionType,
  ApprovalRecord,
  extractApprovalErrorMessage,
  submitApprovalDecision,
} from "@/lib/approvals";
import { cn } from "@/lib/utils";

function generateIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `idem_${Date.now()}_${Math.random().toString(36).slice(2, 12)}`;
}

function getRiskStyle(riskLevel: string): string {
  const norm = (riskLevel || "HIGH").toUpperCase();
  if (norm === "CRITICAL") {
    return "bg-red-500/15 text-red-400 border-red-500/30";
  }
  if (norm === "HIGH") {
    return "bg-orange-500/15 text-orange-400 border-orange-500/30";
  }
  if (norm === "MEDIUM") {
    return "bg-amber-500/15 text-amber-400 border-amber-500/30";
  }
  return "bg-emerald-500/15 text-emerald-400 border-emerald-500/30";
}

function getStatusStyle(status: string): string {
  const norm = (status || "").toUpperCase();
  if (norm === "PENDING") {
    return "bg-sky-500/10 text-sky-400 border-sky-500/30";
  }
  if (norm === "APPROVED") {
    return "bg-emerald-500/10 text-emerald-400 border-emerald-500/30";
  }
  if (norm === "DENIED") {
    return "bg-red-500/10 text-red-400 border-red-500/30";
  }
  if (norm === "EXPIRED") {
    return "bg-amber-500/10 text-amber-400 border-amber-500/30";
  }
  return "bg-slate-800/70 text-slate-400 border-slate-700";
}

export function ApprovalCard({
  approval,
  showExecutionLink = true,
  onDecided,
}: {
  approval: ApprovalRecord;
  showExecutionLink?: boolean;
  onDecided?: (updated: ApprovalRecord) => void;
}) {
  const queryClient = useQueryClient();
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const [confirmMode, setConfirmMode] = useState<"NONE" | "APPROVE" | "DENY">(
    "NONE"
  );
  const [denyReason, setDenyReason] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);
  const pendingKeyRef = useRef<{
    decision: ApprovalDecisionType;
    key: string;
  } | null>(null);

  useEffect(() => {
    if (approval.status !== "PENDING") return;
    const raf = requestAnimationFrame(() => {
      setNowMs(Date.now());
    });
    const interval = setInterval(() => {
      setNowMs(Date.now());
    }, 1000);
    return () => {
      cancelAnimationFrame(raf);
      clearInterval(interval);
    };
  }, [approval.status, approval.approval_id, approval.expires_at]);

  const remainingSeconds = useMemo(() => {
    const expiresMs = Date.parse(approval.expires_at);
    if (!Number.isFinite(expiresMs)) {
      return Math.max(0, approval.ttl_remaining_seconds ?? 0);
    }
    return Math.max(0, Math.ceil((expiresMs - nowMs) / 1000));
  }, [approval.expires_at, approval.ttl_remaining_seconds, nowMs]);

  const isExpired =
    approval.status === "EXPIRED" ||
    (approval.status === "PENDING" && remainingSeconds <= 0);
  const effectiveStatus =
    isExpired && approval.status === "PENDING" ? "EXPIRED" : approval.status;
  const isPending = effectiveStatus === "PENDING";

  const riskUpper = (approval.risk_level || "HIGH").toUpperCase();
  const requiresHighRiskConfirm =
    riskUpper === "HIGH" || riskUpper === "CRITICAL";

  const decisionMutation = useMutation({
    mutationFn: async (vars: {
      decision: ApprovalDecisionType;
      reason?: string;
    }) => {
      if (
        !pendingKeyRef.current ||
        pendingKeyRef.current.decision !== vars.decision
      ) {
        pendingKeyRef.current = {
          decision: vars.decision,
          key: generateIdempotencyKey(),
        };
      }
      return submitApprovalDecision({
        approvalId: approval.approval_id,
        decision: vars.decision,
        reason: vars.reason,
        idempotencyKey: pendingKeyRef.current.key,
      });
    },
    onSuccess: (updated) => {
      pendingKeyRef.current = null;
      setActionError(null);
      setConfirmMode("NONE");
      setDenyReason("");
      queryClient.invalidateQueries({ queryKey: ["approvals"] });
      queryClient.invalidateQueries({ queryKey: ["approvals-count"] });
      if (updated.execution_id) {
        queryClient.invalidateQueries({
          queryKey: ["request", updated.execution_id],
        });
      }
      toast.success(
        updated.status === "APPROVED"
          ? `Allowed ${updated.tool_name}`
          : `Disallowed ${updated.tool_name}`
      );
      onDecided?.(updated);
    },
    onError: (err) => {
      const parsed = extractApprovalErrorMessage(err);
      setActionError(parsed.message);
      toast.error(parsed.message);
      if (parsed.status === 409 || parsed.status === 410 || parsed.status === 404) {
        pendingKeyRef.current = null;
        setConfirmMode("NONE");
        queryClient.invalidateQueries({ queryKey: ["approvals"] });
        queryClient.invalidateQueries({ queryKey: ["approvals-count"] });
      }
    },
  });

  const handleAllowClick = () => {
    setActionError(null);
    if (requiresHighRiskConfirm && confirmMode !== "APPROVE") {
      setConfirmMode("APPROVE");
      return;
    }
    decisionMutation.mutate({ decision: "APPROVE" });
  };

  const handleDisallowClick = () => {
    setActionError(null);
    if (confirmMode !== "DENY") {
      setConfirmMode("DENY");
      return;
    }
    decisionMutation.mutate({
      decision: "DENY",
      reason: denyReason,
    });
  };

  const formattedArgs = useMemo(() => {
    try {
      return JSON.stringify(approval.args_preview || {}, null, 2);
    } catch {
      return "{}";
    }
  }, [approval.args_preview]);

  return (
    <div
      data-testid={`approval-card-${approval.approval_id}`}
      className={cn(
        "rounded-2xl border bg-slate-900/45 backdrop-blur-xl p-5 transition-all shadow-lg",
        isPending
          ? "border-slate-700/80 hover:border-sky-500/40"
          : "border-slate-800/60 opacity-95"
      )}
    >
      {/* Top Row */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 mb-4">
        <div className="flex flex-wrap items-center gap-2.5">
          <span className="inline-flex items-center gap-2 px-3 py-1 rounded-lg bg-slate-950/80 border border-slate-800 font-mono text-sm font-semibold text-sky-400">
            <Terminal className="w-3.5 h-3.5 text-sky-500" />
            {approval.tool_name}
          </span>
          <span
            className={cn(
              "px-2.5 py-0.5 rounded-full text-[11px] font-bold uppercase tracking-wider border",
              getRiskStyle(approval.risk_level)
            )}
          >
            {riskUpper}
          </span>
          <span
            data-testid={`approval-status-${approval.approval_id}`}
            className={cn(
              "px-2.5 py-0.5 rounded-full text-[11px] font-semibold uppercase tracking-wider border inline-flex items-center gap-1.5",
              getStatusStyle(effectiveStatus)
            )}
          >
            {effectiveStatus === "PENDING" && (
              <span className="w-1.5 h-1.5 rounded-full bg-sky-400 animate-pulse" />
            )}
            {effectiveStatus}
          </span>
        </div>

        <div className="flex items-center gap-3 text-xs">
          {approval.status === "PENDING" && (
            <span
              data-testid={`approval-countdown-${approval.approval_id}`}
              className={cn(
                "px-2.5 py-1 rounded-md font-mono border inline-flex items-center gap-1.5",
                isExpired
                  ? "bg-amber-500/10 text-amber-400 border-amber-500/30"
                  : remainingSeconds <= 15
                    ? "bg-red-500/10 text-red-400 border-red-500/30"
                    : remainingSeconds <= 30
                      ? "bg-amber-500/10 text-amber-400 border-amber-500/30"
                      : "bg-slate-950/70 text-slate-300 border-slate-800"
              )}
            >
              <Clock className="w-3.5 h-3.5" />
              {isExpired ? "Expired" : `${remainingSeconds}s left`}
            </span>
          )}
          <span
            title={approval.args_hash}
            className="hidden md:inline-flex items-center gap-1 px-2.5 py-1 rounded-md bg-slate-950/70 border border-slate-800 font-mono text-slate-400"
          >
            <Hash className="w-3 h-3 text-slate-500" />
            sha256: {approval.args_hash.slice(0, 12)}…
          </span>
        </div>
      </div>

      {/* Reason & Policy rules */}
      <div className="space-y-3 mb-4">
        <p className="text-sm text-slate-200 leading-relaxed">
          {approval.reason || "High-risk tool execution requires human approval."}
        </p>

        {approval.policy_rules && approval.policy_rules.length > 0 && (
          <div className="flex flex-wrap gap-1.5">
            {approval.policy_rules.map((rule, idx) => (
              <span
                key={`${rule}-${idx}`}
                className="text-[11px] px-2 py-0.5 rounded bg-slate-800/80 border border-slate-700/70 text-slate-300 font-mono"
              >
                {rule}
              </span>
            ))}
          </div>
        )}
      </div>

      {/* Scrubbed Args Preview */}
      <div className="rounded-xl border border-slate-800/80 bg-[#0A0E17] overflow-hidden mb-4">
        <div className="px-3.5 py-1.5 bg-slate-900/80 border-b border-slate-800/80 flex items-center justify-between text-[11px] font-bold uppercase tracking-wider text-slate-400">
          <span>Redacted Tool Arguments</span>
          <span className="font-mono font-normal text-slate-500">
            {approval.approval_id}
          </span>
        </div>
        <pre className="p-3.5 text-xs font-mono text-amber-200/90 overflow-x-auto max-h-44">
          {formattedArgs}
        </pre>
      </div>

      {/* Inline API error if any */}
      {actionError && (
        <div
          role="alert"
          className="mb-4 rounded-xl border border-red-500/30 bg-red-950/30 px-3.5 py-2.5 text-xs text-red-300 flex items-start gap-2"
        >
          <ShieldAlert className="w-4 h-4 text-red-400 shrink-0 mt-0.5" />
          <span>{actionError}</span>
        </div>
      )}

      {/* Confirmation Bars */}
      {isPending && confirmMode === "APPROVE" && (
        <div className="mb-4 rounded-xl border border-amber-500/30 bg-amber-950/20 p-3.5 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div className="flex items-start gap-2 text-xs text-amber-200">
            <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
            <span>
              This is a <strong>{riskUpper}</strong>-risk action. Confirming
              issues a one-time signed execution receipt.
            </span>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <Button
              size="sm"
              variant="ghost"
              disabled={decisionMutation.isPending}
              onClick={() => setConfirmMode("NONE")}
              className="text-slate-300 hover:bg-slate-800"
            >
              Cancel
            </Button>
            <Button
              size="sm"
              disabled={decisionMutation.isPending || isExpired}
              onClick={() => decisionMutation.mutate({ decision: "APPROVE" })}
              className="bg-emerald-500 hover:bg-emerald-400 text-slate-950 font-semibold"
            >
              {decisionMutation.isPending ? "Allowing..." : "Confirm Allow"}
            </Button>
          </div>
        </div>
      )}

      {isPending && confirmMode === "DENY" && (
        <div className="mb-4 rounded-xl border border-red-500/30 bg-red-950/20 p-3.5 space-y-3">
          <div className="text-xs text-red-200 font-medium">
            Disallow execution (optional reason recorded in audit log):
          </div>
          <div className="flex flex-col sm:flex-row gap-2">
            <Input
              value={denyReason}
              onChange={(e) => setDenyReason(e.target.value)}
              placeholder="Optional denial reason..."
              disabled={decisionMutation.isPending}
              className="bg-slate-950/80 border-slate-800 text-xs h-9"
            />
            <div className="flex items-center gap-2 shrink-0">
              <Button
                size="sm"
                variant="ghost"
                disabled={decisionMutation.isPending}
                onClick={() => {
                  setConfirmMode("NONE");
                  setDenyReason("");
                }}
                className="text-slate-300 hover:bg-slate-800"
              >
                Cancel
              </Button>
              <Button
                size="sm"
                disabled={decisionMutation.isPending || isExpired}
                onClick={() =>
                  decisionMutation.mutate({
                    decision: "DENY",
                    reason: denyReason,
                  })
                }
                className="bg-red-500 hover:bg-red-400 text-white font-semibold"
              >
                {decisionMutation.isPending
                  ? "Disallowing..."
                  : "Confirm Disallow"}
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* Footer & Primary Actions */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pt-3 border-t border-slate-800/60">
        <div className="flex flex-wrap items-center gap-3 text-xs text-slate-400">
          {showExecutionLink && approval.execution_id && (
            <Link
              href={`/dashboard/requests/${approval.execution_id}`}
              className="inline-flex items-center gap-1 text-sky-400 hover:text-sky-300 font-mono transition-colors"
            >
              <span>Exec {approval.execution_id.slice(0, 12)}</span>
              <ExternalLink className="w-3 h-3" />
            </Link>
          )}
          <span>
            Created{" "}
            {approval.created_at
              ? new Date(approval.created_at).toLocaleString()
              : "just now"}
          </span>
          {approval.decided_by_email && (
            <span className="text-slate-300">
              by <span className="font-mono">{approval.decided_by_email}</span>
            </span>
          )}
          {approval.decision_reason && (
            <span className="italic text-slate-400">
              “{approval.decision_reason}”
            </span>
          )}
          {approval.receipt?.signature && (
            <span
              title={`Receipt ${approval.receipt.receipt_id}`}
              className="inline-flex items-center gap-1 text-emerald-400/90 font-mono"
            >
              <ShieldCheck className="w-3.5 h-3.5" />
              sig: {approval.receipt.signature.slice(0, 12)}…
            </span>
          )}
        </div>

        {approval.status === "PENDING" && confirmMode === "NONE" && (
          <div className="flex items-center gap-2 shrink-0">
            <Button
              size="sm"
              variant="outline"
              disabled={decisionMutation.isPending || isExpired}
              onClick={handleDisallowClick}
              data-testid={`deny-btn-${approval.approval_id}`}
              className="border-red-500/40 bg-red-500/10 text-red-300 hover:bg-red-500/20 hover:text-red-200"
            >
              <X className="w-4 h-4 mr-1.5" />
              Disallow
            </Button>
            <Button
              size="sm"
              disabled={decisionMutation.isPending || isExpired}
              onClick={handleAllowClick}
              data-testid={`approve-btn-${approval.approval_id}`}
              className="bg-emerald-500 hover:bg-emerald-400 text-slate-950 font-semibold shadow-[0_0_15px_rgba(16,185,129,0.25)]"
            >
              <Check className="w-4 h-4 mr-1.5" />
              Allow
            </Button>
          </div>
        )}
      </div>
    </div>
  );
}
