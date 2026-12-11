"use client"

/**
 * Data hooks for the dashboard: one React Query hook per backend read, plus
 * the mutations each screen needs. Raw backend shapes are mapped here, once,
 * so screens only ever see the types in lib/types.ts.
 */

import {
  keepPreviousData,
  queryOptions,
  useMutation,
  useQueries,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query"

import { useWorkspaceId } from "@/components/app/auth-provider"
import { api } from "@/lib/api"
import {
  type ApprovalQuery,
  type ApprovalRecord,
  cancelApproval,
  fetchApproval,
  fetchApprovalCount,
  fetchApprovals,
  submitApprovalDecision,
} from "@/lib/approvals"
import { parseTime } from "@/lib/format"
import { deriveModel, deriveOutcome } from "@/lib/outcomes"
import type {
  ApiKey,
  Charts,
  ExecutionDetail,
  ExecutionSummary,
  Kpis,
  Paged,
  Policy,
  Project,
  SeriesPoint,
  ToolUse,
} from "@/lib/types"

/* ------------------------------------------------------------------ */
/* Safe readers for loosely-typed JSON                                 */
/* ------------------------------------------------------------------ */

type Obj = Record<string, unknown>
const obj = (v: unknown): Obj => (v && typeof v === "object" && !Array.isArray(v) ? (v as Obj) : {})
const arr = (v: unknown): unknown[] => (Array.isArray(v) ? v : [])
const str = (v: unknown, fallback = ""): string =>
  typeof v === "string" ? v : v === null || v === undefined ? fallback : String(v)
const num = (v: unknown, fallback = 0): number => {
  const n = typeof v === "number" ? v : Number(v)
  return Number.isFinite(n) ? n : fallback
}
const optStr = (v: unknown): string | undefined => (v === null || v === undefined || v === "" ? undefined : str(v))

/* ------------------------------------------------------------------ */
/* Mappers                                                             */
/* ------------------------------------------------------------------ */

export function mapProject(raw: unknown): Project {
  const p = obj(raw)
  return {
    id: str(p.project_id ?? p._id ?? p.id),
    workspaceId: str(p.workspace_id),
    name: str(p.name, "Untitled project"),
    description: str(p.description),
    provider: str(p.provider, "OpenAI"),
    environment: str(p.environment, "development"),
    status: str(p.status, "healthy"),
    securityOverrideEnabled: p.security_override_enabled === undefined ? true : Boolean(p.security_override_enabled),
    createdAt: str(p.created_at),
    requestCount: num(p.requestCount ?? p.request_count),
  }
}

export function mapKey(raw: unknown, projectId = ""): ApiKey & { rawKey?: string } {
  const k = obj(raw)
  return {
    id: str(k.key_id ?? k._id ?? k.id),
    projectId: str(k.project_id, projectId),
    name: str(k.name, "API key"),
    prefix: str(k.key_prefix),
    active: k.is_active === undefined ? true : Boolean(k.is_active),
    createdAt: str(k.created_at),
    expiresAt: optStr(k.expires_at) ?? null,
    lastUsedAt: optStr(k.last_used_at) ?? null,
    rawKey: optStr(k.raw_key),
  }
}

export function mapExecution(raw: unknown, projectId = ""): ExecutionSummary {
  const e = obj(raw)
  const status = str(e.status, "SUCCESS")
  const outcome = deriveOutcome({ outcome: str(e.outcome), status, blockKind: str(e.block_kind) })
  return {
    id: str(e.execution_id ?? e.id),
    projectId: str(e.project_id, projectId),
    createdAt: str(e.created_at),
    status,
    outcome,
    blockKind: str(e.block_kind, "NONE"),
    approvalKind: optStr(e.approval_kind) ?? null,
    approvalStatus: str(e.approval_status, "NONE"),
    resumable: Boolean(e.resumable),
    parkedBatchId: optStr(e.parked_batch_id) ?? null,
    model: deriveModel({ displayModel: str(e.display_model), model: str(e.model), status, outcome }),
    violation: Boolean(e.violation),
    riskLevel: str(e.risk_level, "LOW").toUpperCase(),
    governance: num(e.governance, 100),
    durationMs: num(e.duration_ms),
    toolsUsed: arr(e.tools_used).map((t) => str(t)).filter(Boolean),
    summary: str(e.summary),
    tokens: num(e.tokens_used ?? e.tokens),
    agentId: optStr(e.agent_id) ?? null,
    dataMode: optStr(e.data_mode),
    promptHash: optStr(e.prompt_hash) ?? null,
    argsHash: optStr(e.args_hash) ?? null,
    ruleId: optStr(e.rule_id) ?? null,
    toolName: optStr(e.tool_name) ?? null,
  }
}

/** Ported from the old request page; tolerant of older report versions. */
export function mapExecutionDetail(raw: unknown): ExecutionDetail {
  const d = obj(raw)
  const context = obj(d.context)
  const summary = obj(d.summary)
  const audit = obj(d.audit)
  const metrics = obj(d.metrics)
  const perf = obj(metrics.performance)
  const cost = obj(metrics.cost)
  const layer1 = obj(d.layer1)
  const validation = obj(layer1.validation_result)
  const planner = obj(d.planner)
  const security = obj(d.security)
  const governance = obj(d.governance)
  const privacy = obj(d.privacy)
  const govScore = obj(d.governance_score)
  const err = obj(d.error)

  const status = str(d.status ?? summary.status, "SUCCESS")
  const errorType = optStr(err.type) ?? null
  const errorMessage = optStr(err.message) ?? null
  const outcome = deriveOutcome({
    outcome: str(d.outcome ?? summary.outcome),
    status,
    blockKind: str(d.block_kind ?? summary.block_kind),
    errorType,
    errorMessage,
  })
  const model = deriveModel({
    displayModel: str(d.display_model ?? summary.display_model),
    model: str(planner.model ?? d.model),
    status,
    outcome,
  })

  const toolCalls = arr(d.tool_calls).map((raw) => {
    const tc = obj(raw)
    return {
      id: str(tc.tool_call_id ?? tc.id),
      tool: str(tc.tool_name ?? tc.tool ?? tc.name, "tool"),
      category: str(tc.category, "general"),
      status: str(tc.status, "PENDING"),
      input: str(tc.input_summary ?? tc.input),
      output: str(tc.output_summary ?? tc.output),
      error: optStr(tc.error) ?? null,
      durationMs: num(tc.duration_ms),
      startedAt: optStr(tc.started_at) ?? null,
      approvalId: optStr(tc.approval_id),
      approvalStatus: optStr(tc.approval_status),
      approvedBy: optStr(tc.approved_by),
      approvedAt: optStr(tc.approved_at),
      receiptKeyId: optStr(tc.receipt_key_id ?? tc.key_id),
      receiptAlgorithm: optStr(tc.receipt_algorithm ?? tc.signature_algorithm),
      receiptSignature: optStr(tc.receipt_signature),
    }
  })

  const breakdown: Record<string, number> = {}
  for (const [k, v] of Object.entries(obj(govScore.breakdown))) breakdown[k] = num(v)

  const tokens = num(cost.total_tokens ?? planner.total_tokens ?? summary.tokens_total ?? d.tokens_used)
  const toolsUsed = toolCalls.length
    ? Array.from(new Set(toolCalls.map((t) => t.tool)))
    : arr(summary.tools_used).map((t) => str(t))
  const violations = arr(security.policy_violations).map((v) => str(v)).filter(Boolean)

  return {
    id: str(context.execution_id ?? d.execution_id),
    projectId: str(context.project_id),
    createdAt: str(audit.created_at ?? d.created_at),
    status,
    outcome,
    blockKind: str(d.block_kind ?? summary.block_kind ?? governance.block_kind, "NONE"),
    approvalKind: optStr(d.approval_kind ?? summary.approval_kind) ?? null,
    approvalStatus: str(summary.approval_status ?? governance.approval_status, "NONE"),
    resumable: Boolean(summary.resumable || status === "PARKED"),
    parkedBatchId: optStr(summary.parked_batch_id ?? d.parked_batch_id) ?? null,
    model,
    violation: violations.length > 0 || str(governance.policy_result) === "VIOLATION",
    riskLevel: str(layer1.risk_level ?? security.risk_level ?? summary.risk_level, "LOW").toUpperCase(),
    governance: num(govScore.score, num(summary.governance, 100)),
    durationMs: num(perf.total_latency_ms ?? summary.duration_ms),
    toolsUsed,
    summary: str(d.prompt) || str(layer1.detected_intent) || "Agent run",
    tokens,
    framework: str(context.framework, "Aegis SDK"),
    prompt: str(d.prompt),
    response: str(d.output ?? d.response),
    tokensPrompt: num(cost.input_tokens ?? planner.input_tokens),
    tokensCompletion: num(cost.output_tokens ?? planner.output_tokens),
    errorType,
    errorMessage,
    layer1: {
      intent: str(layer1.detected_intent, "General"),
      capabilities: arr(layer1.capability_detection).map((c) => str(c)).filter(Boolean),
      category: str(layer1.task_category),
      allowedTools: arr(layer1.allowed_tools).map((c) => str(c)).filter(Boolean),
      riskScore: layer1.risk_score === undefined ? null : num(layer1.risk_score),
      isSafe: validation.is_safe === undefined ? undefined : Boolean(validation.is_safe),
      reason: optStr(validation.reason),
      guardModel: str(layer1.guard_model, "aegis-brain"),
    },
    layer2: {
      piiDetected: Boolean(privacy.contains_pii),
      redacted: Boolean(privacy.redacted),
      decision: str(governance.decision, "UNKNOWN"),
      policyResult: str(governance.policy_result, "UNKNOWN"),
      authorizationResult: str(governance.authorization_result, "UNKNOWN"),
      failedValidator: optStr(governance.failed_validator) ?? null,
      failureReason: optStr(governance.failure_reason) ?? null,
      violations,
      validators: arr(governance.validators).map((v) => {
        const o = obj(v)
        return { name: str(o.name, "Check"), status: str(o.status, "PENDING"), reason: optStr(o.reason) ?? null }
      }),
    },
    planner: {
      provider: str(planner.provider, "unknown"),
      // The model that actually planned. A held run still planned with the
      // agent's model, even though its display model reads "Aegis".
      model: str(planner.model) || model,
      steps: arr(d.execution_plan).map((s, i) => {
        const o = obj(s)
        return { step: num(o.step, i + 1), tool: str(o.tool), purpose: str(o.purpose) }
      }),
      llmCalls: num(planner.total_llm_calls),
      iterations: num(planner.planning_iterations),
    },
    latency: {
      total: num(perf.total_latency_ms ?? summary.duration_ms),
      layer1: num(perf.layer1_latency_ms),
      layer2: num(perf.layer2_latency_ms),
      planner: num(perf.planner_latency_ms),
      tools: num(perf.tool_latency_ms),
    },
    governanceBreakdown: breakdown,
    governanceWarnings: arr(govScore.warnings).map((w) => str(w)).filter(Boolean),
    toolCalls,
    timeline: arr(d.timeline).map((t) => {
      const o = obj(t)
      return {
        event: str(o.event ?? o.step),
        layer: str(o.layer),
        timestamp: str(o.timestamp),
        durationMs: num(obj(o.metadata).duration_ms),
      }
    }),
  }
}

export function mapPolicy(raw: unknown): Policy {
  const p = obj(raw)
  return {
    id: str(p._id ?? p.id),
    workspaceId: str(p.workspace_id),
    name: str(p.name, "Untitled rule"),
    enabled: p.enabled === undefined ? true : Boolean(p.enabled),
    scope: str(p.scope, "global"),
    description: str(p.description),
    triggers: num(p.triggers),
  }
}

const series = (v: unknown): SeriesPoint[] =>
  arr(v).map((p) => {
    const o = obj(p)
    return { date: str(o.date), value: num(o.value) }
  })

/* ------------------------------------------------------------------ */
/* Query keys                                                          */
/* ------------------------------------------------------------------ */

export const keys = {
  projects: (ws?: string) => ["projects", ws] as const,
  project: (id?: string) => ["project", id] as const,
  apiKeys: (projectId?: string) => ["api-keys", projectId] as const,
  executions: (params: object) => ["executions", params] as const,
  execution: (id?: string) => ["execution", id] as const,
  kpis: (ws?: string) => ["kpis", ws] as const,
  charts: (ws?: string, days?: number) => ["charts", ws, days] as const,
  toolMix: (ws?: string) => ["tool-mix", ws] as const,
  risk: (ws?: string, projectId?: string) => ["risk", ws, projectId] as const,
  policies: (ws?: string) => ["policies", ws] as const,
  approvals: (params: object) => ["approvals", params] as const,
  approvalCount: (ws?: string) => ["approvals-count", ws] as const,
  approval: (id?: string) => ["approval", id] as const,
}

/* ------------------------------------------------------------------ */
/* Projects and keys                                                   */
/* ------------------------------------------------------------------ */

export function useProjects() {
  const ws = useWorkspaceId()
  return useQuery({
    queryKey: keys.projects(ws),
    queryFn: async () => arr(await api.get<unknown>("/projects", { query: { workspace_id: ws } })).map(mapProject),
    enabled: Boolean(ws),
  })
}

export function useProject(id?: string) {
  return useQuery({
    queryKey: keys.project(id),
    queryFn: async () => mapProject(await api.get<unknown>(`/projects/${encodeURIComponent(id!)}`)),
    enabled: Boolean(id),
  })
}

export function useCreateProject() {
  const qc = useQueryClient()
  const ws = useWorkspaceId()
  return useMutation({
    mutationFn: async (input: { name: string; description: string; environment: string; provider?: string }) => {
      const res = obj(
        await api.post<unknown>(
          "/projects",
          { workspace_id: ws, ...input, provider: input.provider || undefined },
          { quiet: true }
        )
      )
      return { project: mapProject(res.project), defaultKey: str(res.default_api_key) }
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ["projects"] }),
  })
}

export function useUpdateProject(id?: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (patch: Record<string, unknown>) =>
      mapProject(await api.put<unknown>(`/projects/${encodeURIComponent(id!)}`, patch, { quiet: true })),
    onSuccess: (project) => {
      qc.setQueryData(keys.project(id), project)
      void qc.invalidateQueries({ queryKey: ["projects"] })
    },
  })
}

export function useDeleteProject(id?: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: () => api.delete(`/projects/${encodeURIComponent(id!)}`, { quiet: true }),
    onSuccess: () => {
      qc.removeQueries({ queryKey: keys.project(id) })
      void qc.invalidateQueries({ queryKey: ["projects"] })
    },
  })
}

export function useApiKeys(projectId?: string) {
  return useQuery({
    queryKey: keys.apiKeys(projectId),
    queryFn: async () =>
      arr(await api.get<unknown>(`/projects/${encodeURIComponent(projectId!)}/keys`)).map((k) =>
        mapKey(k, projectId)
      ),
    enabled: Boolean(projectId),
  })
}

export function useKeyActions(projectId?: string) {
  const qc = useQueryClient()
  const base = `/projects/${encodeURIComponent(projectId ?? "")}/keys`
  const done = () => qc.invalidateQueries({ queryKey: keys.apiKeys(projectId) })
  const create = useMutation({
    mutationFn: async (name: string) => mapKey(await api.post<unknown>(base, { name }, { quiet: true }), projectId),
    onSuccess: done,
  })
  const rotate = useMutation({
    mutationFn: async (keyId: string) =>
      mapKey(await api.post<unknown>(`${base}/${encodeURIComponent(keyId)}/rotate`, undefined, { quiet: true }), projectId),
    onSuccess: done,
  })
  const setActive = useMutation({
    mutationFn: ({ keyId, active }: { keyId: string; active: boolean }) =>
      api.put(`${base}/${encodeURIComponent(keyId)}/${active ? "enable" : "disable"}`, undefined, { quiet: true }),
    onSuccess: done,
  })
  const remove = useMutation({
    mutationFn: (keyId: string) => api.delete(`${base}/${encodeURIComponent(keyId)}`, { quiet: true }),
    onSuccess: done,
  })
  return { create, rotate, setActive, remove }
}

/* ------------------------------------------------------------------ */
/* Requests (executions)                                               */
/* ------------------------------------------------------------------ */

export interface ExecutionFilters {
  projectId?: string
  outcome?: string
  risk?: string
  search?: string
  page?: number
  limit?: number
}

export function executionsQueryOptions(f: ExecutionFilters) {
  const params = {
    projectId: f.projectId,
    outcome: f.outcome || undefined,
    risk: f.risk || undefined,
    search: f.search?.trim() || undefined,
    page: f.page ?? 1,
    limit: f.limit ?? 25,
  }
  return queryOptions({
    queryKey: keys.executions(params),
    queryFn: async (): Promise<Paged<ExecutionSummary>> => {
      const res = obj(
        await api.get<unknown>("/executions", {
          query: {
            project_id: params.projectId,
            filter_outcome: params.outcome,
            risk_level: params.risk,
            search: params.search,
            page: params.page,
            limit: params.limit,
          },
        })
      )
      const meta = obj(res.meta)
      return {
        data: arr(res.data).map((e) => mapExecution(e, params.projectId)),
        total: num(meta.total),
        page: num(meta.page, params.page),
        limit: num(meta.limit, params.limit),
        hasNext: Boolean(meta.has_next),
      }
    },
    enabled: Boolean(params.projectId),
  })
}

export function useExecutions(f: ExecutionFilters, opts: { refetchInterval?: number | false } = {}) {
  return useQuery({
    ...executionsQueryOptions(f),
    placeholderData: keepPreviousData,
    refetchInterval: opts.refetchInterval,
  })
}

/** The latest requests from up to six projects, merged newest first (overview chart). */
export function useRecentAcrossProjects(projects: Project[] | undefined, perProject = 100) {
  const picked = (projects ?? []).slice(0, 6)
  return useQueries({
    queries: picked.map((p) => executionsQueryOptions({ projectId: p.id, page: 1, limit: perProject })),
    combine: (results) => {
      const rows = results.flatMap((r) => r.data?.data ?? [])
      rows.sort((a, b) => parseTime(b.createdAt) - parseTime(a.createdAt))
      return {
        rows,
        projectCount: picked.length,
        isPending: picked.length > 0 && results.some((r) => r.isPending),
        error: results.find((r) => r.error)?.error ?? null,
        refetch: () => results.forEach((r) => void r.refetch()),
      }
    },
  })
}

export function useExecution(id?: string, projectId?: string) {
  return useQuery({
    queryKey: keys.execution(id),
    queryFn: async () =>
      mapExecutionDetail(
        await api.get<unknown>(`/executions/${encodeURIComponent(id!)}`, {
          query: { project_id: projectId },
        })
      ),
    enabled: Boolean(id),
  })
}

/* ------------------------------------------------------------------ */
/* Analytics and risk                                                  */
/* ------------------------------------------------------------------ */

export function useKpis() {
  const ws = useWorkspaceId()
  return useQuery({
    queryKey: keys.kpis(ws),
    queryFn: async (): Promise<Kpis> => {
      const k = obj(await api.get<unknown>("/analytics/kpis", { query: { workspace_id: ws } }))
      return {
        activeProjects: num(k.activeProjects),
        totalExecutions: num(k.totalExecutions),
        totalToolCalls: num(k.totalToolCalls),
        tokenUsage: num(k.tokenUsage),
        totalCost: num(k.totalCost),
        avgLatency: num(k.avgLatency),
        successRate: num(k.successRate),
        blockedExecutions: num(k.blockedExecutions),
      }
    },
    enabled: Boolean(ws),
  })
}

export function useCharts(days = 14) {
  const ws = useWorkspaceId()
  return useQuery({
    queryKey: keys.charts(ws, days),
    queryFn: async (): Promise<Charts> => {
      const c = obj(await api.get<unknown>("/analytics/charts", { query: { workspace_id: ws, days } }))
      return { tokens: series(c.tokens), cost: series(c.cost), sessions: series(c.sessions), tools: series(c.tools) }
    },
    enabled: Boolean(ws),
  })
}

export function useToolMix() {
  const ws = useWorkspaceId()
  return useQuery({
    queryKey: keys.toolMix(ws),
    queryFn: async (): Promise<ToolUse[]> =>
      arr(await api.get<unknown>("/analytics/tool-mix", { query: { workspace_id: ws } }))
        .map((t) => {
          const o = obj(t)
          return { tool: str(o.n ?? o.tool), count: num(o.v ?? o.count) }
        })
        .filter((t) => t.tool),
    enabled: Boolean(ws),
  })
}

export function useRiskFeed(projectId?: string, limit = 8, opts: { enabled?: boolean } = {}) {
  const ws = useWorkspaceId()
  return useQuery({
    queryKey: [...keys.risk(ws, projectId), limit],
    queryFn: async () =>
      arr(
        obj(await api.get<unknown>("/risk", { query: { workspace_id: ws, project_id: projectId, limit } })).data
      ).map((e) => mapExecution(e, projectId)),
    enabled: Boolean(ws) && (opts.enabled ?? true),
  })
}

/* ------------------------------------------------------------------ */
/* Policies                                                            */
/* ------------------------------------------------------------------ */

export function usePolicies() {
  const ws = useWorkspaceId()
  return useQuery({
    queryKey: keys.policies(ws),
    queryFn: async () => arr(await api.get<unknown>("/policies", { query: { workspace_id: ws } })).map(mapPolicy),
    enabled: Boolean(ws),
  })
}

export function usePolicyActions() {
  const qc = useQueryClient()
  const ws = useWorkspaceId()
  const done = () => qc.invalidateQueries({ queryKey: ["policies"] })
  const create = useMutation({
    mutationFn: async (input: { name: string; description: string; scope: string; enabled?: boolean }) =>
      mapPolicy(await api.post<unknown>("/policies", { workspace_id: ws, enabled: true, ...input }, { quiet: true })),
    onSuccess: done,
  })
  const update = useMutation({
    mutationFn: async ({ id, ...patch }: { id: string } & Partial<Omit<Policy, "id" | "workspaceId">>) =>
      mapPolicy(await api.put<unknown>(`/policies/${encodeURIComponent(id)}`, patch, { quiet: true })),
    onMutate: async ({ id, ...patch }) => {
      // Switches flip instantly; the server answer settles it.
      await qc.cancelQueries({ queryKey: keys.policies(ws) })
      const prev = qc.getQueryData<Policy[]>(keys.policies(ws))
      qc.setQueryData<Policy[]>(keys.policies(ws), (list) =>
        list?.map((p) => (p.id === id ? { ...p, ...patch } : p))
      )
      return { prev }
    },
    onError: (_e, _v, ctx) => {
      if (ctx?.prev) qc.setQueryData(keys.policies(ws), ctx.prev)
    },
    onSettled: done,
  })
  const remove = useMutation({
    mutationFn: (id: string) => api.delete(`/policies/${encodeURIComponent(id)}`, { quiet: true }),
    onSuccess: done,
  })
  return { create, update, remove }
}

/* ------------------------------------------------------------------ */
/* Approvals                                                           */
/* ------------------------------------------------------------------ */

export function useApprovals(
  params: Omit<ApprovalQuery, "workspaceId">,
  opts: { enabled?: boolean; refetchInterval?: number | false } = {}
) {
  const ws = useWorkspaceId()
  const full = { ...params, workspaceId: ws }
  return useQuery({
    queryKey: keys.approvals(full),
    queryFn: () => fetchApprovals(full),
    enabled: Boolean(ws) && (opts.enabled ?? true),
    placeholderData: keepPreviousData,
    refetchInterval: opts.refetchInterval,
  })
}

export function useApprovalCount(refetchInterval: number | false = 15_000) {
  const ws = useWorkspaceId()
  return useQuery({
    queryKey: keys.approvalCount(ws),
    queryFn: () => fetchApprovalCount({ workspaceId: ws }),
    enabled: Boolean(ws),
    refetchInterval,
    placeholderData: keepPreviousData,
  })
}

export function useApproval(id?: string) {
  return useQuery({
    queryKey: keys.approval(id),
    queryFn: () => fetchApproval(id!),
    enabled: Boolean(id),
  })
}

/** Approve, deny or cancel a held call; every screen showing it refreshes. */
export function useApprovalActions() {
  const qc = useQueryClient()
  const settle = (record: ApprovalRecord) => {
    qc.setQueryData(keys.approval(record.approval_id), record)
    void qc.invalidateQueries({ queryKey: ["approvals"] })
    void qc.invalidateQueries({ queryKey: ["approvals-count"] })
    void qc.invalidateQueries({ queryKey: ["executions"] })
    if (record.execution_id) void qc.invalidateQueries({ queryKey: keys.execution(record.execution_id) })
  }
  const decide = useMutation({ mutationFn: submitApprovalDecision, onSuccess: settle })
  const cancel = useMutation({ mutationFn: cancelApproval, onSuccess: settle })
  return { decide, cancel }
}
