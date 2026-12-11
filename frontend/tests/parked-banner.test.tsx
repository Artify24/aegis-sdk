import React from "react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { computePermissions } from "@/components/app/auth-provider"
import { RequestDetailScreen } from "@/components/screens/request-detail"
import type { ApprovalRecord } from "@/lib/approvals"
import type { ExecutionDetail } from "@/lib/types"

let roleValue = "approver"
let mockApprovalsList: ApprovalRecord[] = []
let mockExecution: ExecutionDetail

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: React.AnchorHTMLAttributes<HTMLAnchorElement> & { href: string }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}))

vi.mock("@/components/app/auth-provider", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/components/app/auth-provider")>()
  return {
    ...actual,
    usePermissions: () => computePermissions(roleValue),
  }
})

vi.mock("@/lib/queries", () => ({
  useExecution: () => ({ isPending: false, error: null, data: mockExecution, refetch: vi.fn() }),
  useApprovals: () => ({ data: { data: mockApprovalsList, meta: { total: mockApprovalsList.length, page: 1, limit: 20, has_next: false } } }),
  useProjects: () => ({ data: [{ id: "proj-1", name: "Test Project" }] }),
}))

function renderWithQuery(ui: React.ReactElement) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>)
}

function makeApproval(overrides: Partial<ApprovalRecord> = {}): ApprovalRecord {
  const now = Date.now()
  return {
    approval_id: "apr_pol_1",
    workspace_id: "ws-1",
    project_id: "proj-1",
    execution_id: "exec-pol-1",
    session_id: "sess-1",
    tool_call_id: "tc-1",
    tool_name: "transfer_money",
    args_hash: "b".repeat(64),
    args_preview: { amount: 250000 },
    client_nonce: "nonce_pol_1",
    risk_level: "HIGH",
    risk_score: 0.85,
    reason: "Exceeds 100,000 limit",
    policy_rules: ["pol_100k"],
    status: "PENDING",
    approval_kind: "POLICY_OVERRIDE",
    action_scope: "TOOL",
    created_at: new Date(now).toISOString(),
    expires_at: new Date(now + 300_000).toISOString(),
    ttl_remaining_seconds: 300,
    ...overrides,
  }
}

describe("RequestDetailScreen WaitingBanner", () => {
  beforeEach(() => {
    roleValue = "approver"
    mockExecution = {
      id: "exec-pol-1",
      projectId: "proj-1",
      createdAt: new Date().toISOString(),
      status: "PARKED",
      outcome: "POLICY_VIOLATION",
      blockKind: "POLICY",
      approvalKind: "POLICY_OVERRIDE",
      approvalStatus: "PENDING",
      resumable: true,
      parkedBatchId: "batch-1",
      model: "Aegis",
      violation: true,
      riskLevel: "HIGH",
      governance: 75,
      durationMs: 120,
      toolsUsed: ["transfer_money"],
      summary: "Transfer 250000",
      tokens: 0,
      framework: "Aegis SDK",
      prompt: "Transfer 250000",
      response: "",
      tokensPrompt: 0,
      tokensCompletion: 0,
      errorType: null,
      errorMessage: null,
      layer1: {
        intent: "transfer",
        capabilities: [],
        category: "finance",
        allowedTools: [],
        riskScore: 0.85,
        guardModel: "aegis-brain",
      },
      layer2: {
        piiDetected: false,
        redacted: false,
        decision: "HOLD",
        policyResult: "VIOLATION",
        authorizationResult: "PENDING",
        failedValidator: "policy",
        failureReason: "Exceeds 100,000 limit",
        violations: ["pol_100k"],
        validators: [],
      },
      planner: { provider: "openai", model: "gpt-4o-mini", steps: [], llmCalls: 1, iterations: 1 },
      latency: { total: 120, layer1: 20, layer2: 20, planner: 80, tools: 0 },
      governanceBreakdown: { request_validation: 20 },
      governanceWarnings: [],
      toolCalls: [],
      timeline: [],
    }
    mockApprovalsList = [makeApproval()]
  })

  it("shows WaitingBanner with review link for an approver on POLICY_OVERRIDE", () => {
    renderWithQuery(<RequestDetailScreen id="exec-pol-1" projectId="proj-1" />)
    const banner = screen.getByTestId("parked-execution-banner")
    expect(banner).toHaveTextContent(/Rule override waiting for a person/i)
    const link = screen.getByRole("button", { name: /Review this call/i })
    expect(link).toHaveAttribute("href", "/dashboard/approvals?focus=apr_pol_1")
  })

  it("gates SECURITY_OVERRIDE review CTA to admins", () => {
    roleValue = "approver"
    mockApprovalsList = [
      makeApproval({
        approval_id: "apr_sec_1",
        approval_kind: "SECURITY_OVERRIDE",
        action_scope: "PROMPT",
      }),
    ]
    renderWithQuery(<RequestDetailScreen id="exec-pol-1" projectId="proj-1" />)
    const banner = screen.getByTestId("parked-execution-banner")
    expect(banner).toHaveTextContent(/Only an admin can decide a security override/i)
    expect(screen.queryByRole("button", { name: /Review this call/i })).not.toBeInTheDocument()
  })
})
