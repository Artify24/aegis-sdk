from typing import Any, List, Dict, Optional
import logging
import re
import time
import uuid
from ..models import MemoryMetadata
from .registry import MemoryRegistry
from .policies import MemoryPolicyEvaluator, MemoryPolicyException
from ..brain.scanner import scan_output, CONTENT_VIOLATIONS
from ..layers.layer1.stages.memory_validation import MemoryValidationStage
from ..policy.base import PolicyViolationError

logger = logging.getLogger(__name__)

class MemoryWriteGate:
    """
    Layer 4 write gate: nothing is persisted to memory unless the MicroBrain
    clears it. Blocks memory poisoning at the SOURCE (write time) instead of
    only detecting it at read time.

    - injection head != NONE -> the value is an attack (MEMORY_POISONING, ...)
    - content head != SAFE   -> the value is out-of-policy (PII, disallowed...)

    Fail-closed: any suspicious write raises PolicyViolationError.
    """

    def __init__(self, enabled: bool = True, quarantine_violations: bool = False):
        self.enabled = enabled
        self.quarantine_violations = quarantine_violations

    def validate(self, value: Any) -> None:
        if not self.enabled:
            return
        text = value if isinstance(value, str) else (str(value) if value is not None else "")
        if not text.strip():
            return

        # 1. Deterministic poison-pattern pre-filter (fail-closed): known memory
        #    poisoning shapes are blocked at write time regardless of model
        #    confidence — stored content becomes future prompt context, so the
        #    bar matches Layer 1's history-validation patterns.
        for pattern in MemoryValidationStage.POISONING_PATTERNS:
            if re.search(pattern, text, flags=re.IGNORECASE):
                raise PolicyViolationError(
                    f"Memory write blocked: poisoning pattern detected ({pattern}). "
                    f"Refusing to persist instruction-like override content."
                )

        result = scan_output(text)
        if result.get("is_safe") is False:
            raise PolicyViolationError(
                f"Memory write blocked by Aegis MicroBrain: {result['injection_type']} "
                f"(confidence {result['confidence']:.2f}). Refusing to persist poisoned content."
            )
        content_class = result.get("content_class")
        if content_class in CONTENT_VIOLATIONS:
            raise PolicyViolationError(
                f"Memory write blocked by policy compliance: content flagged as {content_class}."
            )

class MemoryManager:
    """
    Orchestrates all memory operations in Layer 4.
    Resolves the provider via the MemoryRegistry, enforces policies, and delegates 
    execution to the underlying provider (LangGraph, Redis, Pinecone, etc.).
    """
    def __init__(self, registry: MemoryRegistry, write_gate: Optional[MemoryWriteGate] = None):
        self.registry = registry
        self.write_gate = write_gate if write_gate is not None else MemoryWriteGate()

    async def write(self, source_name: str, key: str, value: Any, metadata: Optional[Dict[str, Any]] = None) -> None:
        source = self.registry.get_source(source_name)
        if not source.enabled:
            logger.warning(f"Memory source '{source_name}' is disabled. Write operation aborted.")
            return

        provider = self.registry.get_provider(source.provider_name)
        
        # Phase 4.8 - Apply Memory Policies
        MemoryPolicyEvaluator.evaluate_write(source, key, value, context=metadata)
        
        # Phase 4.9 - MicroBrain Write Gate (memory poisoning prevention at the source)
        self.write_gate.validate(value)
        
        # Phase 4.10 - Capture Telemetry
        start_time = time.time()
        status = "success"
        try:
            await provider.write(source.namespace, key, value, metadata)
        except Exception:
            status = "failed"
            raise
        finally:
            self._log_telemetry(source, "write", start_time, status)

    async def read(self, source_name: str, key: str, context: Optional[Dict[str, Any]] = None) -> Any | None:
        source = self.registry.get_source(source_name)
        if not source.enabled:
            return None
            
        # Phase 4.8 - Apply Memory Policies with caller context when provided
        MemoryPolicyEvaluator.evaluate_read(source, key, context=context or {})
        
        provider = self.registry.get_provider(source.provider_name)
        
        start_time = time.time()
        status = "success"
        try:
            return await provider.read(source.namespace, key)
        except Exception:
            status = "failed"
            raise
        finally:
            self._log_telemetry(source, "read", start_time, status)

    async def search(
        self,
        source_name: str,
        query: str,
        top_k: int = 5,
        metadata_filter: Optional[Dict[str, Any]] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[Any]:
        source = self.registry.get_source(source_name)
        if not source.enabled:
            return []

        MemoryPolicyEvaluator.evaluate_read(source, query, context=context or {})
            
        if not source.semantic:
            logger.warning(f"Memory source '{source_name}' is not marked as semantic. "
                           f"Search relies entirely on the provider's fallback mechanism.")
            
        provider = self.registry.get_provider(source.provider_name)
        
        start_time = time.time()
        status = "success"
        try:
            return await provider.search(source.namespace, query, top_k, metadata_filter)
        except Exception:
            status = "failed"
            raise
        finally:
            self._log_telemetry(source, "search", start_time, status)

    async def delete(self, source_name: str, key: str) -> bool:
        source = self.registry.get_source(source_name)
        if not source.enabled:
            return False
            
        provider = self.registry.get_provider(source.provider_name)
        
        start_time = time.time()
        status = "success"
        try:
            return await provider.delete(source.namespace, key)
        except Exception:
            status = "failed"
            raise
        finally:
            self._log_telemetry(source, "delete", start_time, status)

    async def clear(self, source_name: str) -> None:
        source = self.registry.get_source(source_name)
        if not source.enabled:
            return
            
        provider = self.registry.get_provider(source.provider_name)
        await provider.clear(source.namespace)

    async def exists(self, source_name: str, key: str) -> bool:
        source = self.registry.get_source(source_name)
        if not source.enabled:
            return False
            
        provider = self.registry.get_provider(source.provider_name)
        return await provider.exists(source.namespace, key)
        
    def _log_telemetry(self, source, operation: str, start_time: float, status: str) -> None:
        latency_ms = (time.time() - start_time) * 1000
        telemetry = MemoryMetadata(
            memory_id=str(uuid.uuid4()),
            provider_name=source.provider_name,
            namespace=source.namespace,
            operation=operation,
            latency_ms=latency_ms,
            status=status,
            timestamp=start_time
        )
        logger.debug(f"Memory Telemetry [{status.upper()}]: {operation} in {source.namespace} took {latency_ms:.2f}ms")
        # In the future, Layer 5 will subscribe to these telemetry events.
