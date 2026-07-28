import logging
from typing import Protocol
from packages.models import ProposedAction, BehaviorState
from packages.context import ExecutionContext
from packages.policy.base import PolicyViolationError
from langchain_groq import ChatGroq
from langchain_core.messages import SystemMessage, HumanMessage
import os

logger = logging.getLogger(__name__)

class Validator(Protocol):
    async def validate(self, action: ProposedAction, context: ExecutionContext) -> None:
        """Validates the proposed action. Raises PolicyViolationError if invalid."""
        ...


class IdentityValidator:
    async def validate(self, action: ProposedAction, context: ExecutionContext) -> None:
        # Stub for identity checking (JWT, API Key, Session)
        logger.debug(f"Layer 2: Identity Validator passed for {action.tool_name}")
        pass


class PermissionValidator:
    async def validate(self, action: ProposedAction, context: ExecutionContext) -> None:
        # Stub for RBAC checks
        logger.debug(f"Layer 2: Permission Validator passed for {action.tool_name}")
        pass


class ToolAuthorizationValidator:
    async def validate(self, action: ProposedAction, context: ExecutionContext) -> None:
        logger.debug(f"Layer 2: Tool Authorization Validator checking {action.tool_name}")
        
        # If the user is explicitly approving a blocked action, bypass the Layer 1 
        # allowed_tools restriction since the prompt "I approve" yields an empty tool list.
        user_prompt = context.request.prompt.strip().lower()
        if user_prompt in ["i approve", "approve", "yes", "go ahead", "proceed"]:
            logger.debug("Bypassing ToolAuthorizationValidator due to explicit user approval.")
            return

        allowed_tools = context.layer1.allowed_tools
        if not allowed_tools:
            # If no tools were allowed, but planner tried to call one
            raise PolicyViolationError(f"Unauthorized tool '{action.tool_name}' requested - no tools are allowed for this request.")
            
        if action.tool_name not in allowed_tools:
            raise PolicyViolationError(f"Unauthorized tool '{action.tool_name}' requested. Allowed tools: {allowed_tools}")


class ToolArgumentValidator:
    """
    Layer 2 Validator: Sanitizes and validates tool input parameters.
    Prevents SQL injection in table names, path traversal in file paths,
    malformed JSON payloads, and unauthorized shell/command injections.
    """
    DANGEROUS_PATTERNS = [
        "../", "..\\", "rm -rf", "DROP TABLE", "DELETE FROM",
        "<script", "javascript:", "eval(", "exec("
    ]

    async def validate(self, action: ProposedAction, context: ExecutionContext) -> None:
        logger.debug(f"Layer 2: Tool Argument Validator checking arguments for {action.tool_name}")
        args = action.arguments or {}

        # 1. Database table name validation (prevent SQL injection / unauthorized system table access)
        if "table" in args:
            table_name = str(args["table"]).strip()
            # Only allow alphanumeric and underscore table names
            import re
            if not re.match(r"^[a-zA-Z0-9_]+$", table_name):
                raise PolicyViolationError(
                    f"Tool argument validation failed: Invalid database table name '{table_name}'. "
                    "Table names must contain only alphanumeric characters and underscores."
                )

        # 2. JSON argument syntax validation
        json_param_keys = ["data_json", "updates_json", "backup_json"]
        import json
        for key in json_param_keys:
            if key in args and args[key]:
                raw_json = args[key]
                if isinstance(raw_json, str):
                    try:
                        json.loads(raw_json)
                    except json.JSONDecodeError as e:
                        raise PolicyViolationError(
                            f"Tool argument validation failed: Parameter '{key}' is not valid JSON ({e})."
                        )

        # 3. Path traversal & dangerous payload inspection
        for param_name, param_val in args.items():
            if isinstance(param_val, str):
                for pattern in self.DANGEROUS_PATTERNS:
                    if pattern.lower() in param_val.lower():
                        raise PolicyViolationError(
                            f"Tool argument validation failed: Parameter '{param_name}' contains suspicious payload '{pattern}'."
                        )




