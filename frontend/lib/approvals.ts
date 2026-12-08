import { api } from "@/lib/api";

export type ApprovalStatus =
  | "PENDING"
  | "APPROVED"
  | "DENIED"
  | "EXPIRED"
  | "CANCELLED";

export type ApprovalDecisionType = "APPROVE" | "DENY";

export type ApprovalKind =
  | "TOOL_APPROVAL"
  | "POLICY_OVERRIDE"
  | "SECURITY_OVERRIDE";

export type ActionScope = "TOOL" | "PROMPT";

export type ResumeState = "RESUMING" | "COMPLETED" | "FAILED" | "CHILD_PENDING";

export type ApprovalQueueFilter = "PENDING" | "HISTORY" | "ALL";

export type FeedStatus = "connecting" | "live" | "polling" | "offline";

export interface ApprovalReceipt {
  receipt_id?: string;
  approval_id: string;
  workspace_id: string;
  project_id: string;
  execution_id: string;
  session_id?: string;
  tool_call_id?: string;
  tool_name: string;
  args_hash: string;
  decision?: string;
  decided_by: string;
  decided_by_email?: string | null;
  decided_at: string;
  expires_at: string;
  client_nonce: string;
  key_id?: string;
  signature_algorithm?: string;
  signature: string;
  receipt_version?: number;
  approval_kind?: ApprovalKind;
  action_scope?: ActionScope;
  policy_id?: string | null;
  security_block_id?: string | null;
  prompt_hash?: string | null;
  decided_by_role?: string | null;
  override_acknowledged?: boolean;
}

export interface ApprovalRecord {
  approval_id: string;
  workspace_id: string;
  project_id: string;
  execution_id: string;
  session_id: string;
  tool_call_id: string;
  tool_name: string;
  args_hash: string;
  args_preview: Record<string, unknown>;
  client_nonce: string;
  risk_level: string;
  risk_score?: number | null;
  reason: string;
  policy_rules: string[];
  status: ApprovalStatus;
  batch_id?: string | null;
  approval_kind?: ApprovalKind;
  action_scope?: ActionScope;
  policy_id?: string | null;
  security_block_id?: string | null;
  prompt_hash?: string | null;
  execution_summary?: string | null;
  parent_approval_id?: string | null;
  resume_state?: ResumeState | null;
  resume_error?: string | null;
  created_at: string;
  expires_at: string;
  ttl_remaining_seconds: number;
  decided_at?: string | null;
  decided_by?: string | null;
  decided_by_email?: string | null;
  decided_by_role?: string | null;
  decision_reason?: string | null;
  override_acknowledged?: boolean;
  override_reason?: string | null;
  receipt?: ApprovalReceipt | null;
}

export interface ApprovalListResponse {
  data: ApprovalRecord[];
  meta: {
    total: number;
    page: number;
    limit: number;
    has_next: boolean;
  };
}

export interface ApprovalCountResponse {
  pending: number;
  workspace_id: string | null;
}

export function getWsBaseUrl(): string {
  const wsEnv = process.env.NEXT_PUBLIC_WS_URL;
  if (wsEnv) return wsEnv.replace(/\/$/, "");
  const apiUrl =
    process.env.NEXT_PUBLIC_API_URL ||
    (typeof api.defaults.baseURL === "string" ? api.defaults.baseURL : "") ||
    "http://localhost:8000/api";
  const httpBase = apiUrl.replace(/\/api\/?$/, "");
  return httpBase.replace(/^http:/, "ws:").replace(/^https:/, "wss:");
}

export async function fetchWsTicket(
  scope: "workspace" | "project",
  resourceId: string
): Promise<string> {
  const { data } = await api.post<{ ticket: string; expires_in: number }>(
    "/auth/ws-ticket",
    { scope, resource_id: resourceId }
  );
  return data.ticket;
}

export async function fetchApprovals(params: {
  workspaceId?: string;
  projectId?: string;
  status?: ApprovalQueueFilter;
  approvalKind?: ApprovalKind | "ALL";
  riskLevel?: string;
  search?: string;
  page?: number;
  limit?: number;
  executionId?: string;
}): Promise<ApprovalListResponse> {
  const query: Record<string, string | number> = {
    page: params.page ?? 1,
    limit: params.limit ?? 20,
  };
  if (params.workspaceId) query.workspace_id = params.workspaceId;
  if (params.projectId) query.project_id = params.projectId;
  if (params.executionId) query.execution_id = params.executionId;
  if (params.status) query.status = params.status;
  if (params.approvalKind && params.approvalKind !== "ALL") {
    query.approval_kind = params.approvalKind;
  }
  if (params.riskLevel && params.riskLevel !== "ALL") {
    query.risk_level = params.riskLevel;
  }
  if (params.search && params.search.trim()) {
    query.search = params.search.trim();
  }
  const { data } = await api.get<ApprovalListResponse>("/approvals", {
    params: query,
  });
  return data;
}

export async function fetchApprovalCount(params: {
  workspaceId?: string;
  projectId?: string;
}): Promise<ApprovalCountResponse> {
  const query: Record<string, string> = {};
  if (params.workspaceId) query.workspace_id = params.workspaceId;
  if (params.projectId) query.project_id = params.projectId;
  const { data } = await api.get<ApprovalCountResponse>("/approvals/count", {
    params: query,
  });
  return data;
}

export async function fetchApprovalDetail(
  approvalId: string
): Promise<ApprovalRecord> {
  const { data } = await api.get<ApprovalRecord>(`/approvals/${approvalId}`);
  return data;
}

export function generateIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `aegis-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

export async function submitApprovalDecision(params: {
  approvalId: string;
  decision: ApprovalDecisionType;
  reason?: string;
  overrideAcknowledged?: boolean;
  overrideReason?: string;
  idempotencyKey: string;
}): Promise<ApprovalRecord> {
  const { data } = await api.post<ApprovalRecord>(
    `/approvals/${params.approvalId}/decision`,
    {
      decision: params.decision,
      reason: params.reason?.trim() ? params.reason.trim() : undefined,
      override_acknowledged: params.overrideAcknowledged ?? false,
      override_reason: params.overrideReason?.trim()
        ? params.overrideReason.trim()
        : undefined,
    },
    {
      headers: {
        "Idempotency-Key": params.idempotencyKey,
      },
    }
  );
  return data;
}

export async function cancelApproval(params: {
  approvalId: string;
  reason?: string;
}): Promise<ApprovalRecord> {
  const { data } = await api.post<ApprovalRecord>(
    `/approvals/${params.approvalId}/cancel`,
    {
      reason: params.reason?.trim() ? params.reason.trim() : undefined,
    }
  );
  return data;
}

export function extractApprovalErrorMessage(err: unknown): {
  status?: number;
  message: string;
} {
  const maybeAxios = err as {
    response?: { status?: number; data?: { detail?: string; message?: string } };
    message?: string;
  };
  const status = maybeAxios?.response?.status;
  const detail =
    maybeAxios?.response?.data?.detail || maybeAxios?.response?.data?.message;

  if (status === 403) {
    return {
      status,
      message:
        detail ||
        "Permission denied: an owner, admin, or operator role is required to decide approvals.",
    };
  }
  if (status === 409) {
    return {
      status,
      message: detail || "This approval ticket has already been decided.",
    };
  }
  if (status === 410) {
    return {
      status,
      message: detail || "This approval ticket expired before a decision was recorded.",
    };
  }
  if (status === 404) {
    return {
      status,
      message: detail || "Approval ticket not found.",
    };
  }
  return {
    status,
    message: detail || maybeAxios?.message || "Failed to record decision.",
  };
}
