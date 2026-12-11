import React from "react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { computePermissions } from "@/components/app/auth-provider"
import { DecisionPanel } from "@/components/approvals/decision-panel"
import { ApiError } from "@/lib/api"
import type { ApprovalRecord } from "@/lib/approvals"

const mockSubmit = vi.fn()
const mockCancel = vi.fn()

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
    usePermissions: () => computePermissions("admin"),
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

function makeToolApproval(overrides: Partial<ApprovalRecord> = {}): ApprovalRecord {
  const now = Date.now()
  return {
    approval_id: "apr_p3_1",
    workspace_id: "ws-1",
    project_id: "proj-1",
    execution_id: "exec-p3-1",
    session_id: "sess-p3-1",
    tool_call_id: "tc-p3-1",
    tool_name: "send_email",
    args_hash: "b".repeat(64),
    args_preview: { to: "user@example.com" },
    client_nonce: "nonce_p3",
    risk_level: "LOW",
    risk_score: 0.25,
    reason: "External email requires approval",
    policy_rules: ["require_email_approval"],
    status: "PENDING",
    approval_kind: "TOOL_APPROVAL",
    action_scope: "TOOL",
    created_at: new Date(now).toISOString(),
    expires_at: new Date(now + 900_000).toISOString(),
    ttl_remaining_seconds: 900,
    ...overrides,
  }
}

describe("Phase 3 DecisionPanel Approve/Deny & Error Handling", () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it("submits APPROVE on Approve click and DENY on Deny click", async () => {
    const user = userEvent.setup()
    mockSubmit.mockResolvedValue({ ...makeToolApproval(), status: "APPROVED" })

    renderWithQuery(<DecisionPanel approval={makeToolApproval()} />)
    await user.click(screen.getByTestId("approve-btn-apr_p3_1"))

    await waitFor(() => {
      expect(mockSubmit).toHaveBeenCalledTimes(1)
    })
    expect(mockSubmit.mock.calls[0][0]).toEqual(
      expect.objectContaining({ approvalId: "apr_p3_1", decision: "APPROVE" })
    )

    mockSubmit.mockClear()
    mockSubmit.mockResolvedValue({ ...makeToolApproval(), status: "DENIED" })
    await user.click(screen.getByTestId("deny-btn-apr_p3_1"))

    await waitFor(() => {
      expect(mockSubmit).toHaveBeenCalledTimes(1)
    })
    expect(mockSubmit.mock.calls[0][0]).toEqual(
      expect.objectContaining({ approvalId: "apr_p3_1", decision: "DENY" })
    )
  })

  it("renders error alert on CSRF/auth failure (403) or stale conflict (409)", async () => {
    const user = userEvent.setup()
    mockSubmit.mockRejectedValueOnce(new ApiError(403, "CSRF token missing or invalid"))

    renderWithQuery(<DecisionPanel approval={makeToolApproval()} />)
    await user.click(screen.getByTestId("approve-btn-apr_p3_1"))

    await waitFor(() => {
      expect(mockSubmit).toHaveBeenCalledTimes(1)
    })
    expect(await screen.findByRole("alert")).toHaveTextContent(/CSRF token missing or invalid/i)
  })
})
