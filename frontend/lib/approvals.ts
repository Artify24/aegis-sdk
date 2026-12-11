/**
 * Approvals: the queue of tool calls (and prompts) Aegis held for a person.
 * Ported from the old frontend's lib/approvals.ts onto the fetch client.
 */

import { API_BASE_URL, ApiError, api } from "@/lib/api"

export type ApprovalStatus = "PENDING" | "APPROVED" | "DENIED" | "EXPIRED" | "CANCELLED"
export type ApprovalDecisionType = "APPROVE" | "DENY"
export type ApprovalKind = "TOOL_APPROVAL" | "POLICY_OVERRIDE" | "SECURITY_OVERRIDE"
export type ActionScope = "TOOL" | "PROMPT"
export type ResumeState = "RESUMING" | "COMPLETED" | "FAILED" | "CHILD_PENDING"
export type ApprovalQueueFilter = "PENDING" | "HISTORY" | "ALL"

export interface ApprovalReceipt {
  receipt_id?: string
  approval_id: string
  workspace_id: string
  project_id: string
  execution_id: string
  session_id?: string
  tool_call_id?: string
  tool_name: string
  args_hash: string
  decision?: string
  decided_by: string
  decided_by_email?: string | null
  decided_at: string
  expires_at: string
  client_nonce: string
  key_id?: string
  signature_algorithm?: string
  signature: string
  receipt_version?: number
  approval_kind?: ApprovalKind
  action_scope?: ActionScope
  policy_id?: string | null
  security_block_id?: string | null
  prompt_hash?: string | null
  decided_by_role?: string | null
  override_acknowledged?: boolean
}

export interface ApprovalRecord {
  approval_id: string
  workspace_id: string
  project_id: string
  execution_id: string
  session_id: string
  tool_call_id: string
  tool_name: string
  args_hash: string
  args_preview: Record<string, unknown>
  client_nonce: string
  risk_level: string
  risk_score?: number | null
  reason: string
  policy_rules: string[]
  status: ApprovalStatus
  batch_id?: string | null
  approval_kind?: ApprovalKind
  action_scope?: ActionScope
  policy_id?: string | null
  security_block_id?: string | null
  prompt_hash?: string | null
  execution_summary?: string | null
  parent_approval_id?: string | null
  resume_state?: ResumeState | null
  resume_error?: string | null
  created_at: string
  expires_at: string
  ttl_remaining_seconds: number
  decided_at?: string | null
  decided_by?: string | null
  decided_by_email?: string | null
  decided_by_role?: string | null
  decision_reason?: string | null
  override_acknowledged?: boolean
  override_reason?: string | null
  receipt?: ApprovalReceipt | null
}

export interface ApprovalList {
  data: ApprovalRecord[]
  meta: { total: number; page: number; limit: number; has_next: boolean }
}

/** What each kind of approval asks of the person deciding it. */
export const APPROVAL_KIND_META: Record<
  ApprovalKind,
  { label: string; ask: string; adminOnly: boolean }
> = {
  TOOL_APPROVAL: {
    label: "Tool approval",
    ask: "An agent wants to run a tool that needs a person.",
    adminOnly: false,
  },
  POLICY_OVERRIDE: {
    label: "Rule override",
    ask: "A rule stopped this call. Approving lets this one call through.",
    adminOnly: false,
  },
  SECURITY_OVERRIDE: {
    label: "Security override",
    ask: "A security check stopped this prompt. Only an admin can let it through.",
    adminOnly: true,
  },
}

export function kindOf(record: Pick<ApprovalRecord, "approval_kind">): ApprovalKind {
  return record.approval_kind ?? "TOOL_APPROVAL"
}

export const APPROVAL_STATUS_META: Record<
  ApprovalStatus,
  { chip: string; tone: "held" | "neutral" | "blocked" | "muted" | "signal" }
> = {
  PENDING: { chip: "Waiting", tone: "held" },
  APPROVED: { chip: "Approved", tone: "signal" },
  DENIED: { chip: "Denied", tone: "blocked" },
  EXPIRED: { chip: "Expired", tone: "muted" },
  CANCELLED: { chip: "Cancelled", tone: "muted" },
}

export function getWsBaseUrl(): string {
  const wsEnv = process.env.NEXT_PUBLIC_WS_URL
  if (wsEnv) return wsEnv.replace(/\/$/, "")
  const apiUrl = process.env.NEXT_PUBLIC_API_URL || API_BASE_URL
  const httpBase = apiUrl.replace(/\/api\/?$/, "")
  return httpBase.replace(/^http:/, "ws:").replace(/^https:/, "wss:")
}

export async function fetchWsTicket(
  scope: "workspace" | "project",
  resourceId: string
): Promise<string> {
  const data = await api.post<{ ticket: string; expires_in: number }>(
    "/auth/ws-ticket",
    { scope, resource_id: resourceId },
    { quiet: true, noRedirect: true }
  )
  return data.ticket
}

export interface ApprovalQuery {
  workspaceId?: string
  projectId?: string
  executionId?: string
  status?: ApprovalQueueFilter
  approvalKind?: ApprovalKind | "ALL"
  riskLevel?: string
  search?: string
  page?: number
  limit?: number
}

export function fetchApprovals(params: ApprovalQuery): Promise<ApprovalList> {
  return api.get<ApprovalList>("/approvals", {
    query: {
      page: params.page ?? 1,
      limit: params.limit ?? 20,
      workspace_id: params.workspaceId,
      project_id: params.projectId,
      execution_id: params.executionId,
      status: params.status,
      approval_kind:
        params.approvalKind && params.approvalKind !== "ALL" ? params.approvalKind : undefined,
      risk_level: params.riskLevel && params.riskLevel !== "ALL" ? params.riskLevel : undefined,
      search: params.search?.trim() || undefined,
    },
  })
}

export function fetchApprovalCount(params: {
  workspaceId?: string
  projectId?: string
}): Promise<{ pending: number; workspace_id: string | null }> {
  return api.get("/approvals/count", {
    query: { workspace_id: params.workspaceId, project_id: params.projectId },
    quiet: true,
  })
}

export function fetchApproval(approvalId: string): Promise<ApprovalRecord> {
  return api.get<ApprovalRecord>(`/approvals/${encodeURIComponent(approvalId)}`)
}

export function generateIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID()
  }
  return `aegis-${Date.now()}-${Math.random().toString(16).slice(2)}`
}

export function submitApprovalDecision(params: {
  approvalId: string
  decision: ApprovalDecisionType
  reason?: string
  overrideAcknowledged?: boolean
  overrideReason?: string
  idempotencyKey: string
}): Promise<ApprovalRecord> {
  return api.post<ApprovalRecord>(
    `/approvals/${encodeURIComponent(params.approvalId)}/decision`,
    {
      decision: params.decision,
      reason: params.reason?.trim() || undefined,
      override_acknowledged: params.overrideAcknowledged ?? false,
      override_reason: params.overrideReason?.trim() || undefined,
    },
    { headers: { "Idempotency-Key": params.idempotencyKey }, quiet: true }
  )
}

export function cancelApproval(params: {
  approvalId: string
  reason?: string
}): Promise<ApprovalRecord> {
  return api.post<ApprovalRecord>(
    `/approvals/${encodeURIComponent(params.approvalId)}/cancel`,
    { reason: params.reason?.trim() || undefined },
    { quiet: true }
  )
}

/** Plain-language message for a failed decision or cancel. */
export function approvalErrorMessage(err: unknown): { status?: number; message: string } {
  if (!(err instanceof ApiError)) {
    return { message: err instanceof Error ? err.message : "Couldn't record the decision." }
  }
  const generic = /^Request failed/.test(err.message)
  const detail = generic ? "" : err.message
  switch (err.status) {
    case 0:
      return { status: 0, message: "Can't reach the Aegis server. The decision wasn't saved." }
    case 403:
      return {
        status: 403,
        message: detail || "Your role can't decide approvals. Ask an admin or approver.",
      }
    case 409:
      return { status: 409, message: detail || "Someone already decided this one." }
    case 410:
      return { status: 410, message: detail || "This approval expired before anyone decided." }
    case 404:
      return { status: 404, message: detail || "This approval no longer exists." }
    default:
      return { status: err.status, message: detail || "Couldn't record the decision." }
  }
}

export const extractApprovalErrorMessage = approvalErrorMessage

/** Seconds until an approval expires, from its expiry time (never negative). */
export function secondsLeft(record: Pick<ApprovalRecord, "expires_at" | "ttl_remaining_seconds">, now = Date.now()) {
  const at = Date.parse(record.expires_at)
  if (Number.isFinite(at)) return Math.max(0, Math.round((at - now) / 1000))
  return Math.max(0, record.ttl_remaining_seconds ?? 0)
}
