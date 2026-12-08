import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ParkedExecutionBanner } from "@/components/parked-execution-banner";
import type { ApprovalRecord } from "@/lib/approvals";

const mockSubmit = vi.fn();
const mockCancel = vi.fn();
let roleValue = "approver";

vi.mock("@/contexts/auth-context", () => ({
  useAuth: () => ({
    activeWorkspace: {
      workspace_id: "ws-1",
      name: "Test WS",
      slug: "test-ws",
      plan: "enterprise",
      role: roleValue,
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

function makePolicyApproval(overrides: Partial<ApprovalRecord> = {}): ApprovalRecord {
  const now = Date.now();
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
  };
}

describe("ParkedExecutionBanner", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    roleValue = "approver";
  });

  it("allows an approver to approve a POLICY_OVERRIDE directly from the parked banner", async () => {
    const user = userEvent.setup();
    mockSubmit.mockResolvedValue({ ...makePolicyApproval(), status: "APPROVED" });

    renderWithQuery(
      <ParkedExecutionBanner
        executionId="exec-pol-1"
        outcome="POLICY_VIOLATION"
        parkReason="Exceeds 100,000 limit"
        approvals={[makePolicyApproval()]}
      />
    );

    expect(screen.getByTestId("parked-execution-banner")).toHaveTextContent(
      "Execution Parked · Policy Violation"
    );
    await user.click(screen.getByTestId("parked-approve-apr_pol_1"));
    await waitFor(() => {
      expect(mockSubmit).toHaveBeenCalledWith(
        expect.objectContaining({
          approvalId: "apr_pol_1",
          decision: "APPROVE",
        })
      );
    });
  });

  it("gates SECURITY_OVERRIDE behind admin role + explicit ack", async () => {
    const user = userEvent.setup();
    roleValue = "admin";
    mockSubmit.mockResolvedValue({
      ...makePolicyApproval(),
      approval_id: "apr_sec_1",
      approval_kind: "SECURITY_OVERRIDE",
      action_scope: "PROMPT",
      status: "APPROVED",
    });

    renderWithQuery(
      <ParkedExecutionBanner
        executionId="exec-sec-1"
        outcome="SECURITY_BLOCK"
        approvals={[
          makePolicyApproval({
            approval_id: "apr_sec_1",
            approval_kind: "SECURITY_OVERRIDE",
            action_scope: "PROMPT",
          }),
        ]}
      />
    );

    await user.click(screen.getByTestId("parked-approve-apr_sec_1"));
    const submitBtn = screen.getByTestId("override-submit-apr_sec_1");
    expect(submitBtn).toBeDisabled();

    await user.click(screen.getByTestId("override-ack-apr_sec_1"));
    expect(submitBtn).not.toBeDisabled();
    await user.click(submitBtn);
    await waitFor(() => {
      expect(mockSubmit).toHaveBeenCalledWith(
        expect.objectContaining({
          approvalId: "apr_sec_1",
          overrideAcknowledged: true,
        })
      );
    });
  });
});
