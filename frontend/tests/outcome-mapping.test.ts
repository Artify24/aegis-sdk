import { describe, expect, it } from "vitest";
import { computeWorkspacePermissions } from "@/hooks/use-workspace-permissions";
import {
  deriveDisplayModel,
  deriveExecutionOutcome,
  getApprovalKindMeta,
  getOutcomeMeta,
} from "@/lib/outcomes";

describe("outcome and displayModel derivation", () => {
  it("distinguishes SECURITY_BLOCK, POLICY_VIOLATION, APPROVAL_REQUIRED, and SUCCESS cleanly", () => {
    expect(
      deriveExecutionOutcome({
        status: "BLOCKED",
        errorType: "PromptValidationError",
      })
    ).toBe("SECURITY_BLOCK");

    expect(
      deriveExecutionOutcome({
        status: "BLOCKED",
        errorType: "PolicyViolationError",
        blockKind: "POLICY",
      })
    ).toBe("POLICY_VIOLATION");

    expect(
      deriveExecutionOutcome({
        status: "PARKED",
        outcome: "APPROVAL_REQUIRED",
        blockKind: "APPROVAL",
      })
    ).toBe("APPROVAL_REQUIRED");

    expect(
      deriveExecutionOutcome({
        status: "BLOCKED",
        errorType: "ApprovalDeniedError",
      })
    ).toBe("APPROVAL_DENIED");

    expect(
      deriveExecutionOutcome({
        status: "BLOCKED",
        errorType: "ApprovalTimeoutError",
      })
    ).toBe("APPROVAL_EXPIRED");

    expect(deriveExecutionOutcome({ status: "SUCCESS" })).toBe("SUCCESS");
  });

  it("never shows Unknown or llama3-70b-8192 fallback on blocked, parked, or killed reports", () => {
    expect(
      deriveDisplayModel({
        displayModel: null,
        model: "Unknown",
        status: "BLOCKED",
        outcome: "SECURITY_BLOCK",
      })
    ).toBe("Aegis");

    expect(
      deriveDisplayModel({
        displayModel: "",
        model: "llama3-70b-8192",
        status: "PARKED",
        outcome: "POLICY_VIOLATION",
      })
    ).toBe("Aegis");

    expect(
      deriveDisplayModel({
        displayModel: "gpt-4o-mini",
        model: "gpt-4o-mini",
        status: "SUCCESS",
        outcome: "SUCCESS",
      })
    ).toBe("gpt-4o-mini");
  });

  it("provides human-readable labels for outcomes and approval kinds", () => {
    expect(getOutcomeMeta("POLICY_VIOLATION").label).toBe("Policy Violation");
    expect(getOutcomeMeta("SECURITY_BLOCK").label).toBe("Security Block");
    expect(getApprovalKindMeta("SECURITY_OVERRIDE").adminOnly).toBe(true);
    expect(getApprovalKindMeta("POLICY_OVERRIDE").adminOnly).toBe(false);
  });

  it("enforces workspace role permissions accurately", () => {
    const owner = computeWorkspacePermissions("owner");
    expect(owner.canDecideApprovals).toBe(true);
    expect(owner.canDecideSecurityOverride).toBe(true);
    expect(owner.canToggleSecurityOverride).toBe(true);

    const approver = computeWorkspacePermissions("approver");
    expect(approver.canDecideApprovals).toBe(true);
    expect(approver.canDecideSecurityOverride).toBe(false);
    expect(approver.canToggleSecurityOverride).toBe(false);

    const member = computeWorkspacePermissions("member");
    expect(member.canDecideApprovals).toBe(false);
    expect(member.canDecideSecurityOverride).toBe(false);
  });
});
