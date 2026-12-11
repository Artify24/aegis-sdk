import React from "react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { computePermissions } from "@/components/app/auth-provider"
import { DecisionPanel } from "@/components/approvals/decision-panel"
import type { ApprovalRecord } from "@/lib/approvals"

const mockSubmit = vi.fn()
const mockCancel = vi.fn()
let currentRole = "admin"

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
    usePermissions: () => computePermissions(currentRole),
  }
})

vi.mock("@/lib/approvals", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/approvals")>()
  return {
    ...actual,
    submitApprovalDecision: (...args: Parameters<typeof actual.submitApprovalDecision>) =>
      mockSubmit(...args),
    cancelApproval: (...args: Parameters<typeof actual.cancelApproval>) => mockCancel(...args),
  }
})

function renderWithQuery(ui: React.ReactElement) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>)
}

function makeApproval(overrides: Partial<ApprovalRecord> = {}): ApprovalRecord {
  const now = Date.now()
  return {
    approval_id: "apr_test_1",
    workspace_id: "ws-1",
    project_id: "proj-1",
    execution_id: "exec-1",
    session_id: "sess-1",
    tool_call_id: "tc-1",
    tool_name: "AEGIS_PROMPT_GATE",
    args_hash: "a".repeat(64),
    args_preview: { security_block_id: "sec_direct_override" },
    client_nonce: "nonce_1234",
    risk_level: "CRITICAL",
    risk_score: 0.95,
    reason: "Prompt override requested",
    policy_rules: ["sec_direct_override"],
    status: "PENDING",
    approval_kind: "SECURITY_OVERRIDE",
    action_scope: "PROMPT",
    created_at: new Date(now).toISOString(),
    expires_at: new Date(now + 900_000).toISOString(),
    ttl_remaining_seconds: 900,
    ...overrides,
  }
}

describe("DecisionPanel (ApprovalCard replacement)", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    currentRole = "admin"
  })

  it("blocks SECURITY_OVERRIDE approval for non-admin approvers", () => {
    currentRole = "approver"
    renderWithQuery(<DecisionPanel approval={makeApproval()} />)

    expect(screen.getByTestId("admin-required-hint-apr_test_1")).toHaveTextContent(
      /Only an admin can decide a security override/i
    )
    expect(screen.queryByTestId("approve-btn-apr_test_1")).not.toBeInTheDocument()
  })

  it("requires acknowledgment and reason for admin SECURITY_OVERRIDE and submits after confirmation", async () => {
    const user = userEvent.setup()
    mockSubmit.mockResolvedValue({ ...makeApproval(), status: "APPROVED" })

    renderWithQuery(<DecisionPanel approval={makeApproval()} />)

    await user.click(screen.getByTestId("approve-btn-apr_test_1"))
    expect(screen.getByRole("alert")).toHaveTextContent(/tick the box first/i)
    expect(mockSubmit).not.toHaveBeenCalled()

    await user.click(screen.getByTestId("card-override-ack-apr_test_1"))
    await user.type(
      screen.getByPlaceholderText(/For example: a security test we run every week/i),
      "Authorized weekly red-team prompt"
    )
    await user.click(screen.getByTestId("approve-btn-apr_test_1"))

    const confirmButtons = screen.getAllByRole("button", { name: /Override the block/i })
    await user.click(confirmButtons[confirmButtons.length - 1])

    await waitFor(() => {
      expect(mockSubmit).toHaveBeenCalledTimes(1)
    })
    expect(mockSubmit.mock.calls[0][0]).toEqual(
      expect.objectContaining({
        approvalId: "apr_test_1",
        decision: "APPROVE",
        overrideAcknowledged: true,
        overrideReason: "Authorized weekly red-team prompt",
      })
    )
  })

  it("renders signed receipt when approval is already approved", () => {
    renderWithQuery(
      <DecisionPanel
        approval={makeApproval({
          approval_kind: "POLICY_OVERRIDE",
          action_scope: "TOOL",
          tool_name: "pay_invoice",
          status: "APPROVED",
          decided_by_email: "admin@example.com",
          receipt: {
            approval_id: "apr_test_1",
            workspace_id: "ws-1",
            project_id: "proj-1",
            execution_id: "exec-1",
            tool_name: "pay_invoice",
            args_hash: "a".repeat(64),
            decided_by: "usr-1",
            decided_by_email: "admin@example.com",
            decided_at: new Date().toISOString(),
            expires_at: new Date(Date.now() + 60_000).toISOString(),
            client_nonce: "nonce_1234",
            key_id: "k-1",
            signature_algorithm: "Ed25519",
            signature: "sig_deadbeef123456",
          },
        })}
      />
    )
    expect(screen.getByTestId("approval-status-apr_test_1")).toHaveTextContent("Approved")
    expect(screen.getByText(/sig_deadbeef123456/)).toBeInTheDocument()
  })
})
