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
  | "KILLED";

export type BlockKind =
  | "NONE"
  | "SECURITY"
  | "POLICY"
  | "APPROVAL"
  | "GOVERNANCE"
  | "BUDGET"
  | "KILL_SWITCH";

export interface Project {
  id: string;
  name: string;
  description: string;
  status: "active" | "inactive" | "error";
  environment: "production" | "development" | "staging";
  provider?: string;
  createdAt: string;
  updatedAt: string;
  requestCount: number;
  securityOverrideEnabled?: boolean;
}

export interface ApiKey {
  id: string;
  projectId: string;
  name: string;
  key: string;
  maskedKey: string;
  createdAt: string;
  lastUsedAt: string | null;
  status: "active" | "revoked";
}

export interface ExecutionRequest {
  id: string;
  projectId: string;
  timestamp: string;
  status: "success" | "blocked" | "parked" | "error";
  rawStatus?: string;
  outcome?: ExecutionOutcome;
  blockKind?: BlockKind;
  approvalKind?: "TOOL_APPROVAL" | "POLICY_OVERRIDE" | "SECURITY_OVERRIDE";
  model: string;
  displayModel?: string;
  durationMs: number;
  tokensTotal: number;
  tokensPrompt: number;
  tokensCompletion: number;
  parkedBatchId?: string | null;
  resumable?: boolean;
  riskScore: string;
  governanceScore: number;
  summary: string;
  framework?: string;
}

export interface ExecutionToolCallDetail {
  id: string;
  tool: string;
  input: string;
  output: string;
  durationMs: number;
  approvalId?: string;
  approvalStatus?: string;
  receiptKeyId?: string;
  receiptAlgorithm?: string;
  receiptSignature?: string;
}

export interface ExecutionDetail extends ExecutionRequest {
  prompt: string;
  response: string;
  layer1Analysis: {
    intent: string;
    entities: string[];
    sentiment: string;
    language: string;
    isSafe?: boolean;
    safetyReason?: string;
  };
  layer2Governance: {
    piiDetected: boolean;
    decision: string;
    policyResult: string;
    policyViolations: string[];
    validators?: Array<{ name: string; status: string; reason?: string | null }>;
  };
  planner: {
    strategy: string;
    steps: string[];
    totalLlmCalls?: number;
    iterations?: number;
    toolSchemaRetries?: number;
  };
  governanceScoreBreakdown?: Record<string, number>;
  toolCalls: ExecutionToolCallDetail[];
  timeline: {
    event: string;
    timestamp: string;
    durationMs: number;
    metadata?: Record<string, unknown>;
  }[];
  errorType?: string | null;
  errorMessage?: string | null;
}
