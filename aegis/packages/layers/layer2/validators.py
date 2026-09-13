import re
import html
import logging
from typing import Protocol
from ...models import ProposedAction
from ...context import ExecutionContext
from ...policy.base import PolicyViolationError
from ...governance.ifc import TaintLevel

logger = logging.getLogger(__name__)

class Validator(Protocol):
    async def validate(self, action: ProposedAction, context: ExecutionContext) -> None:
        """Validates the proposed action. Raises PolicyViolationError if invalid."""
        ...


class ToolScopeValidator:
    """
    Layer 2 Tool Scope Validator: Enforces caller-level tool restrictions.
    If the caller passed an explicit `allowed_tools` list or Layer 1 constrained scope,
    ensures the proposed tool is strictly in that restricted set.
    """
    async def validate(self, action: ProposedAction, context: ExecutionContext) -> None:
        logger.debug(f"Layer 2: Tool Scope Validator checking action: {action.tool_name}")

        meta = context.metadata or {}
        req_meta = (context.request.metadata if context.request else {}) or {}
        merged_meta = {**req_meta, **meta}

        restricted_tools = merged_meta.get("allowed_tools")
        if restricted_tools is not None:
            if action.tool_name not in restricted_tools:
                raise PolicyViolationError(
                    f"Caller scope restriction: Tool '{action.tool_name}' is not allowed for this execution context."
                )

        logger.debug(f"Layer 2: Tool Scope Validator passed for {action.tool_name}")


class ToolAuthorizationValidator:
    """
    Layer 2 Tool Authorization Validator: Enforces the Layer 1 least-privilege tool allowlist.
    Ensures that the LLM planner only invokes tools approved by Layer 1 analysis or a verified HITL token.
    """
    async def validate(self, action: ProposedAction, context: ExecutionContext) -> None:
        logger.debug(f"Layer 2: Tool Authorization Validator checking {action.tool_name}")
        
        # Verify if an explicit, cryptographically bound HITL token approved this action
        if context.layer1.hitl_approved_action_id:
            logger.debug(f"Action '{action.tool_name}' permitted under verified HITL token {context.layer1.hitl_approved_action_id}")
            return

        allowed_tools = context.layer1.allowed_tools
        if not allowed_tools:
            raise PolicyViolationError(f"Unauthorized tool '{action.tool_name}' requested — no tools are authorized for this request.")
            
        if action.tool_name not in allowed_tools:
            raise PolicyViolationError(f"Unauthorized tool '{action.tool_name}' requested. Authorized tools: {allowed_tools}")


class ToolArgumentValidator:
    """
    Layer 2 Tool Argument Validator: Sanitizes and validates tool input parameters.
    Prevents SQL injection, path traversal, malformed JSON payloads, command obfuscation,
    and unauthorized shell/subprocess code injections (C5 Fix).
    """
    DANGEROUS_PATTERNS = [
        # Shell / Process / Code execution
        r"exec\s*\(",
        r"eval\s*\(",
        r"subprocess\s*\.",
        r"__import__\s*\(",
        r"os\s*\.\s*(system|popen|spawn)\s*\(",
        r"Popen\s*\(",
        r"\bshell\s*=\s*True\b",
        r"compile\s*\(",
        r"__builtins__",

        # Path traversal
        r"\.\.[/\\]",
        r"~[/\\]",

        # Destructive SQL Commands (checked across all string args)
        r"\bDROP\s+(TABLE|DATABASE|INDEX|VIEW)\b",
        r"\bDELETE\s+FROM\b",
        r"\bTRUNCATE\s+(TABLE)?\b",
        r"\bALTER\s+TABLE\b",

        # Script / XSS injection
        r"<\s*script",
        r"javascript\s*:",
        r"on\w+\s*=\s*['\"]",

        # Obfuscated HTML entities / Null bytes
        r"&#\d+;",
        r"\x00",
    ]

    async def validate(self, action: ProposedAction, context: ExecutionContext) -> None:
        logger.debug(f"Layer 2: Tool Argument Validator checking arguments for {action.tool_name}")
        args = action.arguments or {}

        # 1. Database table identifier validation
        for table_key in ("table", "table_name", "schema", "target_table"):
            if table_key in args and args[table_key]:
                table_val = str(args[table_key]).strip()
                if not re.match(r"^[a-zA-Z0-9_]+$", table_val):
                    raise PolicyViolationError(
                        f"Tool argument validation failed: Invalid database identifier '{table_val}'. "
                        "Identifiers must contain only alphanumeric characters and underscores."
                    )

        # 2. JSON argument syntax validation
        for key, val in args.items():
            if ("json" in key.lower() or "data" in key.lower()) and isinstance(val, str) and val.strip().startswith(("{", "[")):
                import json
                try:
                    json.loads(val)
                except json.JSONDecodeError as e:
                    raise PolicyViolationError(
                        f"Tool argument validation failed: Parameter '{key}' is not valid JSON ({e})."
                    )

        # 3. Parameterized dangerous pattern inspection across ALL arguments (C5 Fix)
        for param_name, param_val in args.items():
            if isinstance(param_val, str):
                # Normalize: unescape HTML entities and collapse whitespace
                normalized = html.unescape(re.sub(r"\s+", " ", param_val)).lower()
                for pattern in self.DANGEROUS_PATTERNS:
                    if re.search(pattern, normalized, re.IGNORECASE):
                        raise PolicyViolationError(
                            f"Tool argument validation failed: Parameter '{param_name}' contains prohibited pattern: '{pattern}'."
                        )


class IFCTaintValidator:
    """
    Layer 2 Information Flow Control (IFC) Validator:
    Guarantees that data originating from UNTRUSTED sources cannot flow into HIGH or CRITICAL risk tools without approval.
    """
    HIGH_RISK_PREFIXES = ("db_write", "file_delete", "email_send", "stripe_", "admin_", "system_", "shell_")

    async def validate(self, action: ProposedAction, context: ExecutionContext) -> None:
        ifc = context.state.get("ifc")
        if not ifc:
            return

        taint = ifc.get_taint(action.tool_name, default=TaintLevel.SAFE) if hasattr(ifc, "get_taint") else TaintLevel.SAFE
        risk = context.layer1.risk_level.upper()

        is_high_risk_tool = any(action.tool_name.startswith(p) for p in self.HIGH_RISK_PREFIXES) or risk in ("HIGH", "CRITICAL")

        if taint == TaintLevel.UNTRUSTED and is_high_risk_tool and not context.layer1.hitl_approved_action_id:
            raise PolicyViolationError(
                f"Information Flow Control: UNTRUSTED data flow blocked from executing high-risk tool '{action.tool_name}'."
            )

