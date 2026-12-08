import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ApprovalCard } from "@/components/approval-card";
import type { ApprovalRecord } from "@/lib/approvals";

const mockSubmit = vi.fn();
const mockCancel = vi.fn();
let currentRole = "admin";

vi.mock("@/contexts/auth-context", () => ({
  useAuth: () => ({
    activeWorkspace: {
      workspace_id: "ws-1",
      name: "Test WS",
      slug: "test-ws",
      plan: "enterprise",
      role: currentRole,
    },
  }),
}));

vi.mock("@/lib/approvals", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/approvals")>();
  return {
    ...actual,
    submitApprovalDecision: (...args: Parameters<typeof actual.submitApprovalDecision>) =>
      mockSubmit(...args),
    cancelApproval: (...args: Parameters<typeof actual.cancelApproval>) => mockCancel(...args),
  };
});

function renderWithQuery(ui: React.ReactElement) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

function makeApproval(overrides: Partial<ApprovalRecord> = {}): ApprovalRecord {
  const now = Date.now();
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
  };
}

describe("ApprovalCard", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    currentRole = "admin";
  });

  it("blocks SECURITY_OVERRIDE approval for non-admin approvers", () => {
    currentRole = "approver";
    renderWithQuery(<ApprovalCard approval={makeApproval()} />);

    expect(screen.getByTestId("admin-required-hint-apr_test_1")).toBeInTheDocument();
    expect(screen.getByTestId("approve-btn-apr_test_1")).toBeDisabled();
    expect(screen.getByTestId("deny-btn-apr_test_1")).not.toBeDisabled();
  });

  it("requires only acknowledgment checkbox for admin SECURITY_OVERRIDE", async () => {
    const user = userEvent.setup();
    mockSubmit.mockResolvedValue({ ...makeApproval(), status: "APPROVED" });

    renderWithQuery(<ApprovalCard approval={makeApproval()} />);
    await user.click(screen.getByTestId("approve-btn-apr_test_1"));

    const confirmBtn = screen.getByTestId("card-override-submit-apr_test_1");
    expect(confirmBtn).toBeDisabled();

    await user.click(screen.getByTestId("card-override-ack-apr_test_1"));
    expect(confirmBtn).not.toBeDisabled();

    await user.click(confirmBtn);
    await waitFor(() => {
      expect(mockSubmit).toHaveBeenCalledWith(
        expect.objectContaining({
          approvalId: "apr_test_1",
          decision: "APPROVE",
          overrideAcknowledged: true,
        })
      );
    });
  });

  it("shows resume_state pill when an approved ticket is resuming", () => {
    renderWithQuery(
      <ApprovalCard
        approval={makeApproval({
          approval_kind: "POLICY_OVERRIDE",
          action_scope: "TOOL",
          tool_name: "pay_invoice",
          status: "APPROVED",
          resume_state: "RESUMING",
        })}
      />
    );
    expect(screen.getByTestId("approval-resume-state-apr_test_1")).toHaveTextContent(
      "Resume: RESUMING"
    );
  });
});
