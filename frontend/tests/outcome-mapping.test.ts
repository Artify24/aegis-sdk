import { describe, expect, it } from "vitest"
import { computePermissions } from "@/components/app/auth-provider"
import { APPROVAL_KIND_META } from "@/lib/approvals"
import { deriveModel, deriveOutcome, outcomeMeta } from "@/lib/outcomes"

describe("outcome and displayModel derivation", () => {
  it("distinguishes SECURITY_BLOCK, POLICY_VIOLATION, APPROVAL_REQUIRED, and SUCCESS cleanly", () => {
    expect(
      deriveOutcome({
        status: "BLOCKED",
        errorType: "PromptValidationError",
      })
    ).toBe("SECURITY_BLOCK")

    expect(
      deriveOutcome({
        status: "BLOCKED",
        errorType: "PolicyViolationError",
        blockKind: "POLICY",
      })
    ).toBe("POLICY_VIOLATION")

    expect(
      deriveOutcome({
        status: "PARKED",
        outcome: "APPROVAL_REQUIRED",
        blockKind: "APPROVAL",
      })
    ).toBe("APPROVAL_REQUIRED")

    expect(
      deriveOutcome({
        status: "BLOCKED",
        errorType: "ApprovalDeniedError",
      })
    ).toBe("APPROVAL_DENIED")

    expect(
      deriveOutcome({
        status: "BLOCKED",
        errorType: "ApprovalTimeoutError",
      })
    ).toBe("APPROVAL_EXPIRED")

    expect(deriveOutcome({ status: "SUCCESS" })).toBe("SUCCESS")
  })

  it("never shows Unknown or llama3-70b-8192 fallback on blocked, parked, or killed reports", () => {
    expect(
      deriveModel({
        displayModel: null,
        model: "Unknown",
        status: "BLOCKED",
        outcome: "SECURITY_BLOCK",
      })
    ).toBe("Aegis")

    expect(
      deriveModel({
        displayModel: "",
        model: "llama3-70b-8192",
        status: "PARKED",
        outcome: "POLICY_VIOLATION",
      })
    ).toBe("Aegis")

    expect(
      deriveModel({
        displayModel: "gpt-4o-mini",
        model: "gpt-4o-mini",
        status: "SUCCESS",
        outcome: "SUCCESS",
      })
    ).toBe("gpt-4o-mini")
  })

  it("provides human-readable labels for outcomes and approval kinds", () => {
    expect(outcomeMeta("POLICY_VIOLATION").chip).toBe("Rule")
    expect(outcomeMeta("SECURITY_BLOCK").chip).toBe("Blocked")
    expect(APPROVAL_KIND_META.SECURITY_OVERRIDE.adminOnly).toBe(true)
    expect(APPROVAL_KIND_META.POLICY_OVERRIDE.adminOnly).toBe(false)
  })

  it("enforces workspace role permissions accurately", () => {
    const owner = computePermissions("owner")
    expect(owner.canDecideApprovals).toBe(true)
    expect(owner.canDecideSecurityOverride).toBe(true)
    expect(owner.canToggleSecurityOverride).toBe(true)

    const approver = computePermissions("approver")
    expect(approver.canDecideApprovals).toBe(true)
    expect(approver.canDecideSecurityOverride).toBe(false)
    expect(approver.canToggleSecurityOverride).toBe(false)

    const member = computePermissions("member")
    expect(member.canDecideApprovals).toBe(false)
    expect(member.canDecideSecurityOverride).toBe(false)
  })
})
