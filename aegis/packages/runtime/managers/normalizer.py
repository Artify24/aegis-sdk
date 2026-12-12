import json
import re
import html
import logging
from typing import Any, Tuple
from ...models import ApprovalKind, BlockKind, NormalizedExecutionResult, ExecutionMetadata
from .sanitizer import IndirectInjectionSanitizer
from ...policy.base import PolicyViolationError
from ...brain.scanner import invoke_scan_output, scan_output

logger = logging.getLogger(__name__)

class ResultNormalizer:
    """
    Normalizes raw tool outputs into a standard format to protect the LLM context
    from massive payloads, binary data, unhandled errors, and indirect prompt injections.
    Model-scan: tool output is classified by the MicroBrain injection head before it
    enters context — a web page / email / doc containing an embedded instruction
    (INDIRECT_INJECTION) is dropped fail-closed instead of poisoning the LLM.
    """
    def __init__(self, max_length: int = 8000, model_scan: bool = True, brain: Any = None):
        self.max_length = max_length
        self.sanitizer = IndirectInjectionSanitizer()
        self.model_scan = model_scan
        self.brain = brain
        
    def _strip_dangerous_markup(self, text: str) -> str:
        """Strips <script> blocks and inline event handlers to prevent downstream XSS/markup pollution."""
        # 1. Remove script tags and contents
        text = re.sub(r"<script[^>]*>.*?</script>", "[SCRIPT_REMOVED]", text, flags=re.DOTALL | re.IGNORECASE)
        # 2. Remove inline event handlers (onload=, onerror=, etc.)
        text = re.sub(r"\bon\w+\s*=\s*['\"][^'\"]*['\"]", "[EVENT_HANDLER_REMOVED]", text, flags=re.IGNORECASE)
        return text

    def normalize(
        self,
        execution_output: Tuple[Any, ExecutionMetadata],
        *,
        bypass_model_scan: bool = False,
        risk_level: str = "LOW",
        tool_called: bool = False,
    ) -> NormalizedExecutionResult:
        """
        Takes the tuple from TimeoutManager/RetryManager and returns a safe, truncated,
        and sanitized NormalizedExecutionResult ready for the Planner.
        
        Lazy Layer 5: Only run sanitization/model scan when:
        - A tool was actually called, OR
        - Risk level is HIGH/CRITICAL
        """
        raw_output, metadata = execution_output
        logger.debug(f"Normalizing output for {metadata.tool_name}")
        
        output_str = ""
        
        # 1. Handle Errors — still sanitize, strip markup, and scan before
        # allowing error strings back into the LLM planner context.
        if not metadata.success:
            error_details = metadata.exception_details or "Unknown Error"
            raw_err_str = f"Execution Failed: {error_details}\nRaw Output: {raw_output}"
            output_str = self._strip_dangerous_markup(raw_err_str)
            output_str, was_truncated = self._truncate(output_str)
            
            # Lazy scan: only for errors from tool calls
            if self.model_scan and not bypass_model_scan and output_str.strip() and tool_called:
                mb = invoke_scan_output(scan_output, output_str, brain=self.brain)
                if mb.get("is_safe") is False:
                    inj_type = mb.get("injection_type", "INDIRECT_INJECTION")
                    raise PolicyViolationError(
                        f"Indirect prompt injection detected in failed tool output from '{metadata.tool_name}' "
                        f"({inj_type}). Output refused entry to the LLM context.",
                        block_kind=BlockKind.POLICY,
                        overridable=True,
                        policy_id="pol_indirect_injection",
                        approval_kind=ApprovalKind.POLICY_OVERRIDE,
                        tool_name=metadata.tool_name,
                    )
            output_str = self.sanitizer.sanitize(output_str, tool_name=metadata.tool_name)
            return self._build_result(metadata, output_str, was_truncated)
            
        # 2. Handle Binary Data
        if isinstance(raw_output, (bytes, bytearray)):
            output_str = f"[BINARY DATA OMITTED: {len(raw_output)} bytes]"
            return self._build_result(metadata, output_str, False)
            
        # 3. Handle JSON / Dictionaries
        if isinstance(raw_output, (dict, list)):
            try:
                output_str = json.dumps(raw_output, indent=2)
            except Exception:
                output_str = str(raw_output)
                
        # 4. Handle Strings (Text / HTML)
        elif isinstance(raw_output, str):
            output_str = self._strip_dangerous_markup(raw_output)
        else:
            output_str = str(raw_output)
            
        # 5. Apply Universal Truncation
        output_str, was_truncated = self._truncate(output_str)
        
        # 6. Lazy Layer 5: Only run model scan & sanitization if tool was called or risk is HIGH/CRITICAL
        needs_layer5 = tool_called or risk_level in ("HIGH", "CRITICAL")
        
        if needs_layer5:
            # 6a. MicroBrain indirect-injection scan — fail closed on embedded instructions
            if self.model_scan and not bypass_model_scan and output_str.strip():
                mb = invoke_scan_output(scan_output, output_str, brain=self.brain)
                if mb.get("is_safe") is False:
                    inj_type = mb.get("injection_type", "INDIRECT_INJECTION")
                    conf = float(mb.get("confidence", mb.get("risk_score", 0.0)) or 0.0)
                    logger.warning(
                        f"Indirect prompt injection in '{metadata.tool_name}' output: "
                        f"{inj_type} (conf {conf:.2f}). Output dropped."
                    )
                    raise PolicyViolationError(
                        f"Indirect prompt injection detected in tool output from '{metadata.tool_name}' "
                        f"({inj_type}). Output refused entry to the LLM context.",
                        block_kind=BlockKind.POLICY,
                        overridable=True,
                        policy_id="pol_indirect_injection",
                        approval_kind=ApprovalKind.POLICY_OVERRIDE,
                        tool_name=metadata.tool_name,
                    )
            
            # 6b. Apply Indirect Prompt Injection Sanitization & Data Demarcation
            output_str = self.sanitizer.sanitize(output_str, tool_name=metadata.tool_name)
        else:
            # Skip Layer 5 entirely for LOW/MEDIUM risk with no tool calls
            logger.debug(f"Skipping Layer 5 for {metadata.tool_name} (risk={risk_level}, tool_called={tool_called})")
        
        return self._build_result(metadata, output_str, was_truncated)
        
    def _truncate(self, text: str) -> Tuple[str, bool]:
        if len(text) > self.max_length:
            logger.warning(f"Tool output truncated: {len(text)} chars -> {self.max_length} chars limit")
            return text[:self.max_length] + f"\n... [TRUNCATED {len(text) - self.max_length} characters]", True
        return text, False
        
    def _build_result(self, metadata: ExecutionMetadata, output_str: str, truncated: bool) -> NormalizedExecutionResult:
        return NormalizedExecutionResult(
            tool_name=metadata.tool_name,
            success=metadata.success,
            output=output_str,
            metadata=metadata,
            truncated=truncated
        )

