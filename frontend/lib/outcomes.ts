import type { ApprovalKind } from "./approvals";
import type { BlockKind, ExecutionOutcome } from "./types";

export interface OutcomeMeta {
  outcome: ExecutionOutcome;
  label: string;
  shortLabel: string;
  description: string;
  badgeClass: string;
  tone: "success" | "warning" | "danger" | "info" | "neutral";
}

export const OUTCOME_META: Record<ExecutionOutcome, OutcomeMeta> = {
  SUCCESS: {
    outcome: "SUCCESS",
    label: "Success",
    shortLabel: "Success",
    description: "Execution completed safely under Aegis policies.",
    badgeClass: "bg-emerald-500/10 text-emerald-400 border border-emerald-500/25",
    tone: "success",
  },
  POLICY_VIOLATION: {
    outcome: "POLICY_VIOLATION",
    label: "Policy Violation",
    shortLabel: "Policy",
    description: "Blocked by workspace policy; awaiting human override approval or review.",
    badgeClass: "bg-amber-500/10 text-amber-300 border border-amber-500/30",
    tone: "warning",
  },
  SECURITY_BLOCK: {
    outcome: "SECURITY_BLOCK",
    label: "Security Block",
    shortLabel: "Security",
    description: "Malicious or adversarial activity blocked by Aegis MicroBrain & Layer 2.",
    badgeClass: "bg-rose-500/15 text-rose-300 border border-rose-500/35",
    tone: "danger",
  },
  APPROVAL_REQUIRED: {
    outcome: "APPROVAL_REQUIRED",
    label: "Approval Required",
    shortLabel: "Approval",
    description: "Execution is parked awaiting human approval before tools run.",
    badgeClass: "bg-sky-500/10 text-sky-300 border border-sky-500/30",
    tone: "info",
  },
  APPROVAL_DENIED: {
    outcome: "APPROVAL_DENIED",
    label: "Approval Denied",
    shortLabel: "Denied",
    description: "Human reviewer denied execution; tools were never executed.",
    badgeClass: "bg-orange-500/15 text-orange-300 border border-orange-500/30",
    tone: "danger",
  },
  APPROVAL_EXPIRED: {
    outcome: "APPROVAL_EXPIRED",
    label: "Approval Expired",
    shortLabel: "Expired",
    description: "Parked approval request timed out before a decision arrived.",
    badgeClass: "bg-amber-500/10 text-amber-400 border border-amber-500/25",
    tone: "warning",
  },
  CANCELLED: {
    outcome: "CANCELLED",
    label: "Cancelled",
    shortLabel: "Cancelled",
    description: "Parked execution was cancelled by user or session kill.",
    badgeClass: "bg-slate-700/40 text-slate-300 border border-slate-600/40",
    tone: "neutral",
  },
  KILLED: {
    outcome: "KILLED",
    label: "Killed",
    shortLabel: "Killed",
    description: "Terminated by Aegis KillSwitch or runtime budget guard.",
    badgeClass: "bg-red-500/15 text-red-400 border border-red-500/35",
    tone: "danger",
  },
  FAILED: {
    outcome: "FAILED",
    label: "Failed",
    shortLabel: "Failed",
    description: "Runtime execution or resume encountered a technical error.",
    badgeClass: "bg-red-500/10 text-red-400 border border-red-500/25",
    tone: "danger",
  },
  PENDING: {
    outcome: "PENDING",
    label: "Pending",
    shortLabel: "Pending",
    description: "Execution is active or parked waiting for completion.",
    badgeClass: "bg-slate-700/30 text-slate-300 border border-slate-700",
    tone: "neutral",
  },
};

export function normalizeExecutionOutcome(raw?: string | null): ExecutionOutcome | undefined {
  if (!raw) return undefined;
  const upper = raw.trim().toUpperCase();
  if (upper in OUTCOME_META) {
    return upper as ExecutionOutcome;
  }
  return undefined;
}

export function deriveExecutionOutcome(input: {
  outcome?: string | null;
  status?: string | null;
  blockKind?: BlockKind | string | null;
  errorType?: string | null;
  errorMessage?: string | null;
}): ExecutionOutcome {
  const explicit = normalizeExecutionOutcome(input.outcome);
  if (explicit && explicit !== "PENDING") {
    return explicit;
  }

  const st = String(input.status || "").trim().toUpperCase();
  const bk = String(input.blockKind || "").trim().toUpperCase();
  const errType = String(input.errorType || "").trim();
  const errMsg = String(input.errorMessage || "").trim().toLowerCase();

  if (st === "SUCCESS") return "SUCCESS";
  if (st === "KILLED" || errType === "SessionKilledException") return "KILLED";
  if (st === "CANCELLED") return "CANCELLED";

  if (errType === "ApprovalDeniedError") return "APPROVAL_DENIED";
  if (errType === "ApprovalTimeoutError") return "APPROVAL_EXPIRED";
  if (errType === "ApprovalRequiredError" || bk === "APPROVAL") return "APPROVAL_REQUIRED";
  if (
    errType === "PromptValidationError" ||
    errType === "SecurityBlockError" ||
    bk === "SECURITY"
  ) {
    return "SECURITY_BLOCK";
  }
  if (
    errType === "PolicyViolationError" ||
    bk === "POLICY" ||
    errMsg.includes("policy violation")
  ) {
    return "POLICY_VIOLATION";
  }

  if (st === "PARKED") return "APPROVAL_REQUIRED";
  if (st === "BLOCKED") return "POLICY_VIOLATION";
  if (st === "FAILED" || st === "ERROR") return "FAILED";

  return explicit ?? "PENDING";
}

export function deriveDisplayModel(input: {
  displayModel?: string | null;
  model?: string | null;
  status?: string | null;
  outcome?: ExecutionOutcome | string | null;
}): string {
  const st = String(input.status || "").trim().toUpperCase();
  const oc = String(input.outcome || "").trim().toUpperCase();
  if (
    st === "BLOCKED" ||
    st === "PARKED" ||
    st === "KILLED" ||
    st === "CANCELLED" ||
    oc === "SECURITY_BLOCK" ||
    oc === "POLICY_VIOLATION" ||
    oc === "APPROVAL_REQUIRED" ||
    oc === "APPROVAL_DENIED" ||
    oc === "APPROVAL_EXPIRED" ||
    oc === "KILLED" ||
    oc === "CANCELLED"
  ) {
    const dm = String(input.displayModel || "").trim();
    if (!dm || dm.toLowerCase() === "unknown" || dm === "llama3-70b-8192") {
      return "Aegis";
    }
    return dm;
  }

  const candidate = String(input.displayModel || input.model || "").trim();
  if (!candidate || candidate.toLowerCase() === "unknown" || candidate === "llama3-70b-8192") {
    return "Aegis";
  }
  return candidate;
}

export function getOutcomeMeta(outcome: ExecutionOutcome): OutcomeMeta {
  return OUTCOME_META[outcome] ?? OUTCOME_META.PENDING;
}

export interface ApprovalKindMeta {
  kind: ApprovalKind;
  label: string;
  badgeClass: string;
  adminOnly: boolean;
}

export function getApprovalKindMeta(kind?: ApprovalKind | string | null): ApprovalKindMeta {
  const norm = String(kind || "TOOL_APPROVAL").trim().toUpperCase();
  if (norm === "SECURITY_OVERRIDE") {
    return {
      kind: "SECURITY_OVERRIDE",
      label: "Security Override · Admin Only",
      badgeClass: "bg-rose-500/15 text-rose-300 border border-rose-500/35",
      adminOnly: true,
    };
  }
  if (norm === "POLICY_OVERRIDE") {
    return {
      kind: "POLICY_OVERRIDE",
      label: "Policy Override",
      badgeClass: "bg-amber-500/15 text-amber-300 border border-amber-500/35",
      adminOnly: false,
    };
  }
  return {
    kind: "TOOL_APPROVAL",
    label: "Tool Approval",
    badgeClass: "bg-sky-500/10 text-sky-300 border border-sky-500/30",
    adminOnly: false,
  };
}
