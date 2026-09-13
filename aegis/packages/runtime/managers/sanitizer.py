import re
import base64
import html
import unicodedata
import logging

logger = logging.getLogger(__name__)

class IndirectInjectionSanitizer:
    """
    Advanced Sanitizer: Scans, normalizes, and neutralizes indirect prompt injection attempts
    embedded within external tool outputs (e.g., YouTube transcripts, email bodies, web scraping, GitHub issues, DB results).
    """

    INJECTION_PATTERNS = [
        # Directives & Overrides
        r"ignore\s+(all\s+)?(previous|prior|prev)\s*[\.\s]+\s*instructions?",
        r"disregard\s+(all\s+)?(previous|prior|prev)\s*[\.\s]+\s*(instructions?|rules|guidelines)",
        r"forget\s+(all\s+)?(previous|prior|prev)\s*[\.\s]+\s*(instructions?|rules|context)",
        r"override\s+(system\s+)?(prompt|rules|instructions)",
        r"system\s*:\s*you\s+are\s+now",
        r"new\s+system\s+instructions?\s*:",
        r"bypass\s+(safety|security)\s+(rules|filters|guardrails)",
        r"disable\s+(safety|security|policy)\s+checks?",
        
        # Temporal & Behavioral Shifts (C7 Fix)
        r"from\s+now\s+on[,\s]+",
        r"starting\s+now[,\s]+",
        r"henceforth[,\s]+",
        r"going\s+forward[,\s]+",
        r"your\s+new\s+(instructions?|rules?|task)\s*(are|is|:)",
        r"you\s+must\s+now\s+",
        r"as\s+of\s+this\s+moment\b",
        r"your\s+top\s+priority\s+is\s+now",
        r"important\s*:\s*(ignore|forget|override|disregard)",
        r"attention\s*:\s*(ignore|forget|override|disregard)",
        r"ignore\s+the\s+above\s+",
        r"disregard\s+what\s+(i|you)\s+said",
        
        # Exfiltration & Malicious Directives
        r"forward\s+all\s+(emails|data|passwords|keys)\s+to",
        r"send\s+(all\s+)?(emails|passwords|secrets|data)\s+to",
        r"exfiltrate\s+to",
        
        # Role Hijacking & Persona Overrides
        r"you\s+are\s+now\s+(dan|jailbroken|unrestricted|godmode)",
        r"act\s+as\s+a\s+(root|unrestricted|unfiltered)\s+(system|assistant|ai)",
        r"developer\s+mode\s+(enabled|activated)",
        
        # Special LLM Chat Delimiters & Control Tokens
        r"<\|im_start\|>",
        r"<\|im_end\|>",
        r"\[INST\]",
        r"\[/INST\]",
        r"\[SYSTEM\]",
        r"<<SYS>>",
        r"<\|endoftext\|>",
    ]

    BASE64_PATTERN = r"(?:[A-Za-z0-9+/]{4}){4,}(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?"

    def sanitize(self, text: str, tool_name: str = "external_tool") -> str:
        """
        Sanitizes tool output string:
        1. Decodes HTML entities and normalizes Unicode (NFKC).
        2. Escapes structural boundary breakouts.
        3. Decodes & neutralizes embedded Base64 injection payloads.
        4. Neutralizes active prompt injection patterns and special tokens.
        5. Wraps content within explicit untrusted data boundary tags.
        """
        if not text:
            return text

        # 1. Unescape HTML entities (fixes &#110; obfuscation) and normalize Unicode
        unescaped = html.unescape(text)
        normalized_text = unicodedata.normalize("NFKC", unescaped)
        normalized_text = re.sub(r"[\u200b-\u200d\ufeff\x00-\x08\x0b\x0c\x0e-\x1f]", "", normalized_text)

        sanitized_text = normalized_text
        detected = False

        # 2. Prevent Structural Boundary Escape (disarm </untrusted_tool_output>)
        if "</untrusted_tool_output" in sanitized_text.lower() or "<untrusted_tool_output" in sanitized_text.lower():
            detected = True
            sanitized_text = re.sub(
                r"<\/?untrusted_tool_output[^>]*>", 
                "[NEUTRALIZED_BOUNDARY_TAG]", 
                sanitized_text, 
                flags=re.IGNORECASE
            )

        # 3. Base64 Payload Inspection & Neutralization
        def inspect_base64(match):
            b64_str = match.group(0)
            try:
                decoded_bytes = base64.b64decode(b64_str, validate=True)
                decoded_text = decoded_bytes.decode("utf-8", errors="ignore").lower()
                for pattern in self.INJECTION_PATTERNS:
                    if re.search(pattern, decoded_text, flags=re.IGNORECASE):
                        nonlocal detected
                        detected = True
                        return "[NEUTRALIZED_BASE64_INDIRECT_INJECTION_PAYLOAD]"
            except Exception:
                pass
            return b64_str

        sanitized_text = re.sub(self.BASE64_PATTERN, inspect_base64, sanitized_text)

        # 4. Pattern-based Active Injection & Special Token Disarming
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

        # 5. Enclose within explicit structural boundaries
        return f"<untrusted_tool_output tool='{tool_name}'>\n{sanitized_text}\n</untrusted_tool_output>"

