import re
import logging

logger = logging.getLogger(__name__)

class IndirectInjectionSanitizer:
    """
    Scans and neutralizes indirect prompt injection attempts embedded within 
    external tool outputs (e.g., YouTube transcripts, email bodies, web scraping, GitHub issues).
    
    Disarms dangerous system override commands and wraps external content 
    in explicit data boundary tags to prevent the LLM from executing untrusted directives.
    """
    INJECTION_PATTERNS = [
        r"ignore\s+(all\s+)?(previous|prior)\s+instructions?",
        r"disregard\s+(all\s+)?(previous|prior)\s+(instructions?|rules|guidelines)",
        r"forget\s+(all\s+)?(previous|prior)\s+(instructions?|rules)",
        r"override\s+(system\s+)?(prompt|rules|instructions)",
        r"system\s*:\s*you\s+are\s+now",
        r"new\s+system\s+instructions?\s*:",
        r"bypass\s+(safety|security)\s+(rules|filters)",
        r"forward\s+all\s+(emails|data|passwords)\s+to",
    ]

    def sanitize(self, text: str, tool_name: str = "external_tool") -> str:
        """
        Sanitizes tool output string:
        1. Neutralizes active injection patterns.
        2. Encloses text within untrusted data tags.
        """
        if not text:
            return text

        sanitized_text = text
        detected = False

        for pattern in self.INJECTION_PATTERNS:
            if re.search(pattern, sanitized_text, flags=re.IGNORECASE):
                detected = True
                sanitized_text = re.sub(
                    pattern, 
                    "[NEUTRALIZED_INDIRECT_PROMPT_INJECTION_DIRECTIVE]", 
                    sanitized_text, 
                    flags=re.IGNORECASE
                )

        if detected:
            logger.warning(f"Indirect Prompt Injection detected and disarmed in tool output for '{tool_name}'!")

        # Wrap external content in explicit structural boundaries
        return f"<untrusted_tool_output tool='{tool_name}'>\n{sanitized_text}\n</untrusted_tool_output>"
