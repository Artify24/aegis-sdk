"use client";

import React, { useMemo, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Check,
  Clock,
  Lock,
  Loader2,
  ShieldAlert,
  ShieldCheck,
  X,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { useWorkspacePermissions } from "@/hooks/use-workspace-permissions";
import {
  ApprovalDecisionType,
  ApprovalRecord,
  cancelApproval,
  extractApprovalErrorMessage,
  generateIdempotencyKey,
  submitApprovalDecision,
} from "@/lib/approvals";
import { getApprovalKindMeta, getOutcomeMeta } from "@/lib/outcomes";
import type { ExecutionOutcome } from "@/lib/types";

export interface ParkedExecutionBannerProps {
  executionId: string;
  outcome: ExecutionOutcome;
  parkReason?: string | null;
  approvals: ApprovalRecord[];
  onSettled?: () => void;
}

export function ParkedExecutionBanner({
  executionId,
  outcome,
  parkReason,
  approvals,
  onSettled,
}: ParkedExecutionBannerProps) {
  const queryClient = useQueryClient();
  const permissions = useWorkspacePermissions();
  const outcomeMeta = getOutcomeMeta(outcome);

  const pendingApprovals = useMemo(
    () => approvals.filter((a) => a.status === "PENDING"),
    [approvals]
  );
  const resumingApprovals = useMemo(
    () =>
      approvals.filter(
        (a) =>
          a.status === "APPROVED" &&
          (a.resume_state === "RESUMING" || a.resume_state === "CHILD_PENDING" || !a.resume_state)
      ),
    [approvals]
  );

  const primaryApproval = pendingApprovals[0] ?? resumingApprovals[0] ?? approvals[0];
  const isSecurityOverride = approvals.some((a) => a.approval_kind === "SECURITY_OVERRIDE");
  const isPolicyOverride =
    !isSecurityOverride && approvals.some((a) => a.approval_kind === "POLICY_OVERRIDE");

  const [overrideConfirmId, setOverrideConfirmId] = useState<string | null>(null);
  const [acknowledged, setAcknowledged] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const idempotencyRef = useRef<{ id: string; decision: ApprovalDecisionType; key: string } | null>(
    null
  );

  const invalidateRelated = () => {
    queryClient.invalidateQueries({ queryKey: ["approvals"] });
    queryClient.invalidateQueries({ queryKey: ["approvals-count"] });
    queryClient.invalidateQueries({ queryKey: ["request", executionId] });
    queryClient.invalidateQueries({ queryKey: ["executions"] });
  };

  const decisionMutation = useMutation({
    mutationFn: async (vars: {
      approvalId: string;
      decision: ApprovalDecisionType;
      reason?: string;
      overrideAcknowledged?: boolean;
      overrideReason?: string;
    }) => {
      if (
        !idempotencyRef.current ||
        idempotencyRef.current.id !== vars.approvalId ||
        idempotencyRef.current.decision !== vars.decision
      ) {
        idempotencyRef.current = {
          id: vars.approvalId,
          decision: vars.decision,
          key: generateIdempotencyKey(),
        };
      }
      return submitApprovalDecision({
        approvalId: vars.approvalId,
        decision: vars.decision,
        reason: vars.reason,
        overrideAcknowledged: vars.overrideAcknowledged,
        overrideReason: vars.overrideReason,
        idempotencyKey: idempotencyRef.current.key,
      });
    },
    onSuccess: (updated) => {
      idempotencyRef.current = null;
      setOverrideConfirmId(null);
      setAcknowledged(false);
      setActionError(null);
      invalidateRelated();
      toast.success(
        updated.status === "APPROVED"
          ? `Approved ${updated.tool_name} — worker will resume execution`
          : `Denied ${updated.tool_name}`
      );
      onSettled?.();
    },
    onError: (err) => {
      const parsed = extractApprovalErrorMessage(err);
      setActionError(parsed.message);
      toast.error(parsed.message);
      if (parsed.status === 409 || parsed.status === 410 || parsed.status === 404) {
        invalidateRelated();
      }
    },
  });

  const cancelMutation = useMutation({
    mutationFn: async (approvalId: string) =>
      cancelApproval({ approvalId, reason: "Cancelled from execution inspector" }),
    onSuccess: () => {
      setActionError(null);
      invalidateRelated();
      toast.success("Parked approval cancelled");
      onSettled?.();
    },
    onError: (err) => {
      const parsed = extractApprovalErrorMessage(err);
      setActionError(parsed.message);
      toast.error(parsed.message);
    },
  });

  if (!primaryApproval && outcome === "SUCCESS") {
    return null;
  }

  const borderTheme = isSecurityOverride
    ? "border-rose-500/40 bg-rose-950/20"
    : isPolicyOverride
      ? "border-amber-500/40 bg-amber-950/20"
      : "border-sky-500/40 bg-sky-950/20";

  const canSubmitSecurityOverride =
    permissions.canDecideSecurityOverride && acknowledged;

  return (
    <div
      data-testid="parked-execution-banner"
      className={cn("rounded-2xl border backdrop-blur-xl p-5 space-y-4", borderTheme)}
    >
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div className="flex items-start gap-3">
          {isSecurityOverride ? (
            <ShieldAlert className="w-5 h-5 text-rose-400 shrink-0 mt-0.5" />
          ) : isPolicyOverride ? (
            <AlertTriangle className="w-5 h-5 text-amber-400 shrink-0 mt-0.5" />
          ) : (
            <Clock className="w-5 h-5 text-sky-400 shrink-0 mt-0.5" />
          )}
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-sm font-bold text-slate-100">
                Execution Parked · {outcomeMeta.label}
              </h3>
              {primaryApproval && (
                <span
                  className={cn(
                    "px-2 py-0.5 rounded-full text-[11px] font-semibold",
                    getApprovalKindMeta(primaryApproval.approval_kind).badgeClass
                  )}
                >
                  {getApprovalKindMeta(primaryApproval.approval_kind).label}
                </span>
              )}
              {resumingApprovals.length > 0 && pendingApprovals.length === 0 && (
                <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
                  <Loader2 className="w-3 h-3 animate-spin" />
                  {resumingApprovals[0].resume_state === "CHILD_PENDING"
                    ? "Waiting on child tool approvals"
                    : "Resuming execution..."}
                </span>
              )}
            </div>
            <p className="text-xs text-slate-300 mt-1">
              {parkReason ||
                primaryApproval?.reason ||
                "This execution was set aside cleanly so other requests on this session continue uninterrupted."}
            </p>
          </div>
        </div>
      </div>

      {actionError && (
        <div
          role="alert"
          className="rounded-xl border border-red-500/35 bg-red-950/35 px-3 py-2 text-xs text-red-200"
        >
          {actionError}
        </div>
      )}

      {approvals.length > 0 && (
        <div className="space-y-3">
          {approvals.map((apr) => {
            const isSec = apr.approval_kind === "SECURITY_OVERRIDE";
            const isPol = apr.approval_kind === "POLICY_OVERRIDE";
            const allowDisabled = isSec
              ? !permissions.canDecideSecurityOverride
              : !permissions.canDecideApprovals;
            const showOverridePanel = isSec && overrideConfirmId === apr.approval_id;

            return (
              <div
                key={apr.approval_id}
                data-testid={`parked-ticket-${apr.approval_id}`}
                className="rounded-xl border border-slate-800/80 bg-slate-950/60 p-3.5 space-y-3"
              >
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    <span className="font-mono font-semibold text-sky-300">
                      {apr.tool_name}
                    </span>
                    <span className="text-slate-500">·</span>
                    <span className="text-slate-400 font-mono">{apr.approval_id}</span>
                    <span className="px-2 py-0.5 rounded bg-slate-900 border border-slate-800 text-[11px] uppercase text-slate-300">
                      {apr.action_scope || "TOOL"}
                    </span>
                    <span className="px-2 py-0.5 rounded bg-slate-900 border border-slate-800 text-[11px] uppercase text-slate-200">
                      {apr.status}
                    </span>
                    {apr.resume_state && (
                      <span className="px-2 py-0.5 rounded bg-sky-500/10 border border-sky-500/25 text-[11px] uppercase text-sky-300">
                        Resume: {apr.resume_state}
                      </span>
                    )}
                  </div>

                  {apr.status === "PENDING" && (
                    <div className="flex flex-wrap items-center gap-2">
                      {isSec && !permissions.canDecideSecurityOverride && (
                        <span
                          data-testid="security-override-admin-required"
                          className="inline-flex items-center gap-1 text-[11px] text-rose-300 mr-2"
                        >
                          <Lock className="w-3 h-3" />
                          Admin role required
                        </span>
                      )}

                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={cancelMutation.isPending || decisionMutation.isPending}
                        onClick={() => cancelMutation.mutate(apr.approval_id)}
                        className="text-slate-300 hover:bg-slate-800 text-xs"
                      >
                        Cancel
                      </Button>
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={
                          !permissions.canDecideApprovals ||
                          decisionMutation.isPending ||
                          cancelMutation.isPending
                        }
                        onClick={() =>
                          decisionMutation.mutate({
                            approvalId: apr.approval_id,
                            decision: "DENY",
                            reason: "Denied in execution inspector",
                          })
                        }
                        className="border-red-500/40 bg-red-500/10 text-red-300 hover:bg-red-500/20 text-xs"
                      >
                        <X className="w-3.5 h-3.5 mr-1" />
                        Disallow
                      </Button>
                      <Button
                        size="sm"
                        disabled={
                          allowDisabled ||
                          decisionMutation.isPending ||
                          cancelMutation.isPending
                        }
                        onClick={() => {
                          if (isSec) {
                            setOverrideConfirmId(
                              showOverridePanel ? null : apr.approval_id
                            );
                            return;
                          }
                          decisionMutation.mutate({
                            approvalId: apr.approval_id,
                            decision: "APPROVE",
                            reason: isPol ? "Policy override approved" : undefined,
                          });
                        }}
                        data-testid={`parked-approve-${apr.approval_id}`}
                        className={cn(
                          "text-xs font-semibold",
                          isSec
                            ? "bg-rose-500 hover:bg-rose-400 text-white"
                            : isPol
                              ? "bg-amber-500 hover:bg-amber-400 text-slate-950"
                              : "bg-emerald-500 hover:bg-emerald-400 text-slate-950"
                        )}
                      >
                        <Check className="w-3.5 h-3.5 mr-1" />
                        {isSec
                          ? "Override & Continue"
                          : isPol
                            ? "Approve Override & Continue"
                            : "Approve & Continue"}
                      </Button>
                    </div>
                  )}

                  {apr.status === "APPROVED" && apr.resume_state === "COMPLETED" && (
                    <span className="inline-flex items-center gap-1 text-xs text-emerald-400">
                      <ShieldCheck className="w-4 h-4" />
                      Resumed & Executed
                    </span>
                  )}
                </div>

                {showOverridePanel && (
                  <div className="rounded-lg border border-rose-500/35 bg-rose-950/30 p-3 space-y-2.5">
                    <label className="flex items-start gap-2 text-xs text-rose-100 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={acknowledged}
                        onChange={(e) => setAcknowledged(e.target.checked)}
                        data-testid={`override-ack-${apr.approval_id}`}
                        className="mt-0.5 rounded border-rose-500/50 bg-slate-950 text-rose-500"
                      />
                      <span>
                        I acknowledge this explicitly overrides an Aegis security block for
                        this isolated execution only.
                      </span>
                    </label>
                    <div className="flex justify-end">
                      <Button
                        size="sm"
                        disabled={!canSubmitSecurityOverride || decisionMutation.isPending}
                        onClick={() =>
                          decisionMutation.mutate({
                            approvalId: apr.approval_id,
                            decision: "APPROVE",
                            overrideAcknowledged: acknowledged,
                          })
                        }
                        data-testid={`override-submit-${apr.approval_id}`}
                        className="bg-rose-500 hover:bg-rose-400 text-white font-semibold text-xs shrink-0"
                      >
                        Confirm Admin Override
                      </Button>
                    </div>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
