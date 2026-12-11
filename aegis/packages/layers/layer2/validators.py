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


def _has_verified_override_grant(context: ExecutionContext, tool_name: str, arguments: dict) -> bool:
    """Return True when context carries a verified POLICY_OVERRIDE or SECURITY_OVERRIDE grant for this exact call."""
    grant = (context.metadata or {}).get("active_approval_grant")
    if grant is None or not hasattr(grant, "verify_against"):
        return False
    kind = str(getattr(grant, "approval_kind", "") or "").upper()
    if kind not in ("POLICY_OVERRIDE", "SECURITY_OVERRIDE"):
        return False
    if kind == "SECURITY_OVERRIDE" and not bool(getattr(grant, "override_acknowledged", False)):
        return False
    try:
        grant.verify_against(
            tool_name,
            arguments if isinstance(arguments, dict) else {},
            execution_id=grant.execution_id,
            tool_call_id=grant.tool_call_id,
            expected_nonce=grant.client_nonce,
        )
        return True
    except Exception:
        return False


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

        caller_allowed = merged_meta.get("caller_allowed_tools")
        if caller_allowed is not None:
            if action.tool_name not in caller_allowed:
                raise PolicyViolationError(
                    f"Caller scope restriction: Tool '{action.tool_name}' is outside allowed_tools={list(caller_allowed)}."
                )

        logger.debug(f"Layer 2: Tool Scope Validator passed for {action.tool_name}")


class ToolAuthorizationValidator:
    """
    Layer 2 Tool Authorization Validator: Enforces the Layer 1 least-privilege tool allowlist.
    Ensures that the LLM planner only invokes tools approved by Layer 1 analysis or a verified HITL token.
    """
    @staticmethod
    def _canonical_args_hash(tool_name: str, arguments: dict) -> str:
        import hashlib, json
        payload = json.dumps({"tool": tool_name, "args": arguments or {}}, sort_keys=True, default=str)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    async def validate(self, action: ProposedAction, context: ExecutionContext) -> None:
        logger.debug(f"Layer 2: Tool Authorization Validator checking {action.tool_name}")

        grant = (context.metadata or {}).get("active_approval_grant")
        if grant is not None and hasattr(grant, "verify_against"):
            grant.verify_against(
                action.tool_name,
                action.arguments,
                execution_id=grant.execution_id,
                tool_call_id=grant.tool_call_id,
                expected_nonce=grant.client_nonce,
            )
            grant_kind = str(getattr(grant, "approval_kind", "") or "").upper()
            if grant_kind in ("POLICY_OVERRIDE", "SECURITY_OVERRIDE"):
                return
            allowed = context.layer1.allowed_tools
            if allowed and action.tool_name not in allowed:
                raise PolicyViolationError(
                    f"Unauthorized tool '{action.tool_name}' outside approved tool allowlist {allowed}."
                )
            return

        if context.layer1.hitl_approved_action_id:
            expected_hash = getattr(context.layer1, "hitl_approved_args_hash", None)
            if expected_hash:
                actual_hash = self._canonical_args_hash(action.tool_name, action.arguments)
                if actual_hash != expected_hash:
                    raise PolicyViolationError(
                        f"HITL approval integrity mismatch for tool '{action.tool_name}': arguments or tool diverged from approved request."
                    )
            allowed = context.layer1.allowed_tools
            if allowed and action.tool_name not in allowed:
                raise PolicyViolationError(
                    f"Unauthorized tool '{action.tool_name}' outside HITL-approved tool allowlist {allowed}."
                )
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

    @staticmethod
    def _iter_strings(obj, prefix: str = ""):
        if isinstance(obj, str):
            yield prefix or "value", obj
        elif isinstance(obj, dict):
            for k, v in obj.items():
                path = f"{prefix}.{k}" if prefix else str(k)
                yield from ToolArgumentValidator._iter_strings(v, path)
        elif isinstance(obj, (list, tuple, set)):
            for idx, item in enumerate(obj):
                yield from ToolArgumentValidator._iter_strings(item, f"{prefix}[{idx}]")

    def validate_sync(self, args: dict) -> None:
        """Synchronous argument validation shared by Layer 2 runtime and WrappedToolRunner."""
        args = args or {}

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

        # 3. Recursive, SQL-comment-stripped & de-obfuscated pattern inspection across ALL arguments
        from ...brain.qwen_engine import _deobfuscate_candidates
        for param_name, param_val in self._iter_strings(args):
            for cand in _deobfuscate_candidates(param_val):
                no_comments = re.sub(r"/\*.*?\*/", " ", cand, flags=re.S)
                no_comments = re.sub(r"--[^\r\n]*", " ", no_comments)
                normalized = html.unescape(re.sub(r"\s+", " ", no_comments)).lower()
                for pattern in self.DANGEROUS_PATTERNS:
                    if re.search(pattern, normalized, re.IGNORECASE):
                        raise PolicyViolationError(
                            f"Tool argument validation failed: Parameter '{param_name}' contains prohibited pattern: '{pattern}'."
                        )

    async def validate(self, action: ProposedAction, context: ExecutionContext) -> None:
        logger.debug(f"Layer 2: Tool Argument Validator checking arguments for {action.tool_name}")
        args = action.arguments or {}
        if _has_verified_override_grant(context, action.tool_name, args):
            return
        self.validate_sync(args)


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
        indirect_taint = ifc.get_taint("indirect_tool_output", default=TaintLevel.SAFE) if hasattr(ifc, "get_taint") else TaintLevel.SAFE
        risk = str(getattr(context.layer1, "risk_level", "LOW") or "LOW").upper()

        is_high_risk_tool = any(action.tool_name.startswith(p) for p in self.HIGH_RISK_PREFIXES) or risk in ("HIGH", "CRITICAL")
        has_hitl_approval = bool(context.layer1.hitl_approved_action_id or context.layer1.is_approved)

        if not has_hitl_approval and is_high_risk_tool:
            if taint == TaintLevel.UNTRUSTED or (indirect_taint == TaintLevel.UNTRUSTED and risk in ("HIGH", "CRITICAL")):
                raise PolicyViolationError(
                    f"Information Flow Control: UNTRUSTED data flow blocked from executing high-risk tool '{action.tool_name}'."
                )

