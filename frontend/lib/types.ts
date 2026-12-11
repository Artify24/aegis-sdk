/** Shapes returned by the Aegis backend (FastAPI, see ../backend/app). */

export type ExecutionOutcome =
  | "PENDING"
  | "SUCCESS"
  | "FAILED"
  | "SECURITY_BLOCK"
  | "POLICY_VIOLATION"
  | "APPROVAL_REQUIRED"
  | "APPROVAL_DENIED"
  | "APPROVAL_EXPIRED"
  | "CANCELLED"
  | "KILLED"

export type BlockKind =
  | "NONE"
  | "SECURITY"
  | "POLICY"
  | "APPROVAL"
  | "GOVERNANCE"
  | "BUDGET"
  | "KILL_SWITCH"

export type RiskLevel = "LOW" | "MEDIUM" | "HIGH" | "CRITICAL"

export interface User {
  id: string
  email: string
  name: string
  isVerified: boolean
  mfaEnabled: boolean
}

export interface Workspace {
  workspace_id: string
  name: string
  slug: string
  plan: string
  role?: string
}

export interface Project {
  id: string
  workspaceId: string
  name: string
  description: string
  provider: string
  environment: "production" | "development" | "staging" | string
  status: string
  securityOverrideEnabled: boolean
  createdAt: string
  requestCount: number
}

export interface ApiKey {
  id: string
  projectId: string
  name: string
  prefix: string
  active: boolean
  createdAt: string
  expiresAt: string | null
  lastUsedAt: string | null
}

/** A row from GET /api/executions (get_report_summary). */
export interface ExecutionSummary {
  id: string
  projectId: string
  createdAt: string
  status: string
  outcome: ExecutionOutcome
  blockKind?: BlockKind | string
  approvalKind?: string | null
  approvalStatus?: string
  resumable: boolean
  parkedBatchId?: string | null
  model: string
  violation: boolean
  riskLevel: RiskLevel | string
  governance: number
  durationMs: number
  toolsUsed: string[]
  summary: string
  tokens: number
  agentId?: string | null
  dataMode?: string
  promptHash?: string | null
  argsHash?: string | null
  ruleId?: string | null
  toolName?: string | null
}

export interface ToolCallDetail {
  id: string
  tool: string
  category: string
  status: string
  input: string
  output: string
  error: string | null
  durationMs: number
  startedAt: string | null
  approvalId?: string
  approvalStatus?: string
  approvedBy?: string
  approvedAt?: string
  receiptKeyId?: string
  receiptAlgorithm?: string
  receiptSignature?: string
}

export interface ValidatorResult {
  name: string
  status: string
  reason: string | null
}

export interface ExecutionDetail extends ExecutionSummary {
  framework: string
  prompt: string
  response: string
  tokensPrompt: number
  tokensCompletion: number
  errorType: string | null
  errorMessage: string | null
  layer1: {
    intent: string
    capabilities: string[]
    category: string
    allowedTools: string[]
    riskScore: number | null
    isSafe?: boolean
    reason?: string
    guardModel: string
  }
  layer2: {
    piiDetected: boolean
    redacted: boolean
    decision: string
    policyResult: string
    authorizationResult: string
    failedValidator: string | null
    failureReason: string | null
    violations: string[]
    validators: ValidatorResult[]
  }
  planner: {
    provider: string
    model: string
    steps: Array<{ step: number; tool: string; purpose: string }>
    llmCalls: number
    iterations: number
  }
  latency: {
    total: number
    layer1: number
    layer2: number
    planner: number
    tools: number
  }
  governanceBreakdown: Record<string, number>
  governanceWarnings: string[]
  toolCalls: ToolCallDetail[]
  timeline: Array<{ event: string; layer: string; timestamp: string; durationMs: number }>
}

export interface Paged<T> {
  data: T[]
  total: number
  page: number
  limit: number
  hasNext: boolean
}

export interface Kpis {
  activeProjects: number
  totalExecutions: number
  totalToolCalls: number
  tokenUsage: number
  totalCost: number
  avgLatency: number
  successRate: number
  blockedExecutions: number
}

export interface SeriesPoint {
  date: string
  value: number
}

export interface Charts {
  tokens: SeriesPoint[]
  cost: SeriesPoint[]
  sessions: SeriesPoint[]
  tools: SeriesPoint[]
}

export interface ToolUse {
  tool: string
  count: number
}

export interface Policy {
  id: string
  workspaceId: string
  name: string
  enabled: boolean
  scope: "global" | "project" | "tool" | string
  description: string
  triggers: number
}
