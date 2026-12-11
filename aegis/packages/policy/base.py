from typing import Any, Optional, Protocol, runtime_checkable

from ..models import ApprovalKind, BlockKind


class PolicyViolationError(Exception):
    """
    Raised when an input, output, or tool action violates a registered policy.
    The runtime intercepts this to classify or fail cleanly.
    """
    def __init__(
        self,
        message: str,
        *,
        block_kind: BlockKind = BlockKind.POLICY,
        overridable: bool = True,
        policy_id: Optional[str] = None,
        approval_kind: Optional[ApprovalKind] = ApprovalKind.POLICY_OVERRIDE,
        tool_name: Optional[str] = None,
        arguments: Optional[dict[str, Any]] = None,
        tool_call_id: Optional[str] = None,
        read_only_exempt: bool = False,
    ):
        self.message = message
        self.block_kind = block_kind
        self.overridable = overridable
        self.policy_id = policy_id
        self.approval_kind = approval_kind
        self.tool_name = tool_name
        self.arguments = arguments
        self.tool_call_id = tool_call_id
        self.read_only_exempt = read_only_exempt
        super().__init__(self.message)


class SecurityBlockError(PolicyViolationError):
    """
    Raised when adversarial or hard-security validation blocks a request or action.
    Non-overridable unless explicit admin break-glass override is enabled on both SDK & project.
    """
    def __init__(
        self,
        message: str,
        *,
        security_block_id: Optional[str] = None,
        injection_type: Optional[str] = None,
        prompt_hash: Optional[str] = None,
        tool_name: Optional[str] = None,
        arguments: Optional[dict[str, Any]] = None,
        tool_call_id: Optional[str] = None,
    ):
        self.security_block_id = security_block_id
        self.injection_type = injection_type
        self.prompt_hash = prompt_hash
        super().__init__(
            message,
            block_kind=BlockKind.SECURITY,
            overridable=False,
            policy_id=security_block_id,
            approval_kind=ApprovalKind.SECURITY_OVERRIDE,
            tool_name=tool_name,
            arguments=arguments,
            tool_call_id=tool_call_id,
        )


class ApprovalRequiredError(PolicyViolationError):
    """
    Raised when an action is high-risk but permissible if the user explicitly approves.
    """
    def __init__(
        self,
        message: str,
        *,
        policy_id: Optional[str] = None,
        tool_name: Optional[str] = None,
        arguments: Optional[dict[str, Any]] = None,
        tool_call_id: Optional[str] = None,
        read_only_exempt: bool = False,
        ticket: Optional[dict[str, Any]] = None,
    ):
        self.ticket: dict[str, Any] = dict(ticket or {})
        super().__init__(
            message,
            block_kind=BlockKind.APPROVAL,
            overridable=True,
            policy_id=policy_id,
            approval_kind=ApprovalKind.TOOL_APPROVAL,
            tool_name=tool_name,
            arguments=arguments,
            tool_call_id=tool_call_id,
            read_only_exempt=read_only_exempt,
        )


class ApprovalDeniedError(ApprovalRequiredError):
    """Raised when a human approver denies the action or approval policy forbids execution."""
    pass


class ApprovalTimeoutError(ApprovalRequiredError):
    """Raised when a pending HITL approval expires or client wait times out."""
    pass


class ApprovalUnavailableError(ApprovalRequiredError):
    """Raised when the HITL control plane cannot be reached or rejects the request."""
    pass


class ApprovalStateConflictError(ApprovalUnavailableError):
    """Raised when transitioning ticket resume state hits an invalid 409 state conflict."""
    pass


class ApprovalIntegrityError(ApprovalRequiredError):
    """Raised when an approval receipt fails cryptographic/action binding checks."""
    pass


class SessionKilledException(PolicyViolationError):
    """
    Raised when a hard security violation or invariant violation triggers the Kill Switch.
    Execution is completely halted and cannot be resumed.
    """
    def __init__(self, message: str):
        super().__init__(
            message,
            block_kind=BlockKind.KILL_SWITCH,
            overridable=False,
            approval_kind=None,
        )


@runtime_checkable
class PolicyProvider(Protocol):
    """
    Interface for implementing guardrails and policies.
    """
    async def evaluate_input(self, state: dict[str, Any]) -> None:
        """Evaluate input before LLM execution. Raise PolicyViolationError if failed."""
        ...

    async def evaluate_output(self, response: Any) -> None:
        """Evaluate output after LLM execution. Raise PolicyViolationError if failed."""
        ...

    async def evaluate_tool(self, tool_call: dict[str, Any]) -> None:
        """Evaluate a tool call before execution. Raise PolicyViolationError if failed."""
        ...
