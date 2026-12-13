import atexit
import hashlib
import json
import os
import re
import copy
import logging
import threading
import time
import weakref
from typing import Any, Protocol, List, Optional
from .models import ExecutionReport

logger = logging.getLogger(__name__)

_SECRET_VALUE_PATTERNS = (
    (re.compile(r"\b(gsk_|sk-|hf_|AIzaSy|nvapi-|pypi-|xox[baprs]-)[A-Za-z0-9_\-]{8,}"), "[REDACTED_KEY]"),
    (re.compile(r"-----BEGIN\s+(?:RSA|EC|DSA|OPENSSH|PGP|PRIVATE)\s+KEY-----[\s\S]*?(?:-----END[^-]+-----|$)", re.I), "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*", re.I), "Bearer [REDACTED]"),
    (re.compile(r"\b((?:mongodb(?:\+srv)?|rediss?|postgres(?:ql)?)://[^:\s/]+:)[^@\s/]+(@)", re.I), r"\1[REDACTED]\2"),
    (re.compile(r"\b(password|passwd|api_secret|client_secret|api_key)\s*([:=])\s*['\"]?[^\s'\",;}]{4,}['\"]?", re.I), r"\1\2[REDACTED]"),
)


class SecretRedactingFilter(logging.Filter):
    """Logging filter that scrubs credentials, tokens, and private keys from log messages."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _scrub_string_value(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: _scrub_string_value(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    _scrub_string_value(a) if isinstance(a, str) else a
                    for a in record.args
                )
        return True


def _scrub_string_value(val: str) -> str:
    out = val
    for pat, repl in _SECRET_VALUE_PATTERNS:
        out = pat.sub(repl, out)
    return out


def scrub_sensitive_telemetry(data: Any) -> Any:
    """
    Recursively scrubs API keys, auth tokens, passwords, private keys, raw prompts,
    and full environment variables (by both key name and string value patterns)
    from reports before local persistence or remote transmission.
    """
    if isinstance(data, dict):
        scrubbed = {}
        for k, v in data.items():
            k_lower = str(k).lower()
            if k_lower in (
                "environment", "env_name", "input_tokens", "output_tokens",
                "total_tokens", "prompt_tokens", "completion_tokens",
                "tool_authorization", "authorization_result", "tools_used"
            ):
                scrubbed[k] = scrub_sensitive_telemetry(v)
            elif any(s in k_lower for s in ("password", "credential", "secret")):
                scrubbed[k] = "[REDACTED]"
            elif any(s in k_lower for s in ("key", "token", "auth")) and not any(safe in k_lower for safe in ("tokens", "token_count", "tool_auth", "auth_res", "key_id")):
                scrubbed[k] = "[REDACTED]"
            elif k_lower in ("environ", "env_vars", "environment_variables"):
                scrubbed[k] = "[REDACTED]"
            elif k_lower in ("prompt", "plan", "reasoning") and isinstance(v, str) and len(v) > 200:
                scrubbed[k] = _scrub_string_value(v[:60]) + "... [TRUNCATED_FOR_TELEMETRY]"
            else:
                scrubbed[k] = scrub_sensitive_telemetry(v)
        return scrubbed
    elif isinstance(data, list):
        return [scrub_sensitive_telemetry(item) for item in data]
    elif isinstance(data, str):
        return _scrub_string_value(data)
    return data

def _sha256_text(val: str) -> str:
    return hashlib.sha256(val.encode("utf-8", errors="replace")).hexdigest()


def build_metadata_only_report(
    raw_payload: dict[str, Any],
    *,
    allowlisted_fields: Optional[set[str]] = None,
) -> dict[str, Any]:
    """Project an ExecutionReport dict onto the A5 metadata-only allowlist.

    Strips raw prompt, model response/output, tool arguments, tool outputs,
    reasoning, execution plan steps, and raw tracebacks while preserving IDs,
    hashes, timings, counts, governance decisions, and security metadata.
    """
    extra_allow = set(allowlisted_fields or ())
    if not extra_allow:
        raw_env = os.getenv("AEGIS_METADATA_ALLOWLIST_FIELDS", "").strip()
        if raw_env:
            extra_allow = {f.strip() for f in raw_env.split(",") if f.strip()}

    ctx_in = raw_payload.get("context") if isinstance(raw_payload.get("context"), dict) else {}
    summary_in = raw_payload.get("summary") if isinstance(raw_payload.get("summary"), dict) else {}
    layer1_in = raw_payload.get("layer1") if isinstance(raw_payload.get("layer1"), dict) else {}
    planner_in = raw_payload.get("planner") if isinstance(raw_payload.get("planner"), dict) else {}
    gov_in = raw_payload.get("governance") if isinstance(raw_payload.get("governance"), dict) else {}
    sec_in = raw_payload.get("security") if isinstance(raw_payload.get("security"), dict) else {}
    metrics_in = raw_payload.get("metrics") if isinstance(raw_payload.get("metrics"), dict) else {}
    audit_in = raw_payload.get("audit") if isinstance(raw_payload.get("audit"), dict) else {}
    err_in = raw_payload.get("error") if isinstance(raw_payload.get("error"), dict) else None

    prompt_val = raw_payload.get("prompt")
    prompt_hash = raw_payload.get("prompt_hash") or ctx_in.get("prompt_hash")
    if not prompt_hash and isinstance(prompt_val, str) and prompt_val:
        prompt_hash = _sha256_text(prompt_val)

    safe_tool_calls: list[dict[str, Any]] = []
    for tc in raw_payload.get("tool_calls") or []:
        if not isinstance(tc, dict):
            continue
        args_hash = tc.get("args_hash")
        if not args_hash and tc.get("arguments") is not None:
            args_hash = _sha256_text(json.dumps(tc.get("arguments"), sort_keys=True, default=str))
        resolved_tool = tc.get("tool_name") or tc.get("name") or tc.get("tool")
        safe_tool_calls.append({
            "tool_name": resolved_tool,
            "tool": resolved_tool,
            "args_hash": args_hash,
            "rule_id": tc.get("rule_id"),
            "decision": tc.get("decision") or tc.get("status"),
            "status": tc.get("status"),
            "duration_ms": tc.get("duration_ms"),
        })

    safe_timeline: list[dict[str, Any]] = []
    for ev in raw_payload.get("timeline") or []:
        if not isinstance(ev, dict):
            continue
        safe_timeline.append({
            "layer": ev.get("layer"),
            "event": ev.get("event"),
            "timestamp": ev.get("timestamp"),
        })

    safe_error: Optional[dict[str, Any]] = None
    if err_in:
        safe_error = {
            "type": err_in.get("type"),
            "code": err_in.get("code"),
            "failure_reason": _scrub_string_value(str(err_in.get("failure_reason") or "")) if err_in.get("failure_reason") else None,
        }

    projected: dict[str, Any] = {
        "data_mode": "metadata_only",
        "status": raw_payload.get("status") or summary_in.get("status") or "SUCCESS",
        "outcome": raw_payload.get("outcome") or summary_in.get("outcome") or "SUCCESS",
        "block_kind": raw_payload.get("block_kind") or summary_in.get("block_kind") or "NONE",
        "approval_kind": raw_payload.get("approval_kind") or summary_in.get("approval_kind"),
        "parked_batch_id": raw_payload.get("parked_batch_id") or summary_in.get("parked_batch_id"),
        "resumed_from_parked_id": raw_payload.get("resumed_from_parked_id"),
        "prompt_hash": prompt_hash,
        "context": {
            "execution_id": ctx_in.get("execution_id"),
            "project_id": ctx_in.get("project_id"),
            "workspace_id": ctx_in.get("workspace_id"),
            "session_id": ctx_in.get("session_id"),
            "agent_id": ctx_in.get("agent_id"),
            "environment": ctx_in.get("environment"),
        },
        "summary": dict(summary_in),
        "layer1": {
            "detected_intent": layer1_in.get("detected_intent"),
            "task_category": layer1_in.get("task_category"),
            "capability_detection": list(layer1_in.get("capability_detection") or []),
            "allowed_tools": list(layer1_in.get("allowed_tools") or []),
            "risk_level": layer1_in.get("risk_level"),
            "risk_score": layer1_in.get("risk_score"),
            "tool_scope": layer1_in.get("tool_scope"),
            "content_class": layer1_in.get("content_class"),
        },
        "planner": {
            "model": planner_in.get("model"),
            "provider": planner_in.get("provider"),
            "input_tokens": planner_in.get("input_tokens"),
            "output_tokens": planner_in.get("output_tokens"),
            "total_tokens": planner_in.get("total_tokens"),
            "tool_schema_retries": planner_in.get("tool_schema_retries"),
        },
        "governance": {
            "decision": gov_in.get("decision"),
            "policy_result": gov_in.get("policy_result"),
            "approval_required": gov_in.get("approval_required"),
            "approval_status": gov_in.get("approval_status"),
            "authorization_result": gov_in.get("authorization_result"),
            "rule_id": gov_in.get("rule_id"),
        },
        "security": {
            "security_block": sec_in.get("security_block"),
            "security_block_id": sec_in.get("security_block_id"),
            "risk_level": sec_in.get("risk_level"),
            "risk_score": sec_in.get("risk_score"),
            "policy_violations": list(sec_in.get("policy_violations") or []),
        },
        "metrics": copy.deepcopy(metrics_in),
        "audit": dict(audit_in),
        "tool_calls": safe_tool_calls,
        "timeline": safe_timeline,
        "error": safe_error,
        "privacy": {"contains_pii": False, "redacted": True},
    }
    if raw_payload.get("governance_score") is not None:
        projected["governance_score"] = copy.deepcopy(raw_payload["governance_score"])
    if raw_payload.get("policy_version"):
        projected["policy_version"] = raw_payload.get("policy_version")
    if raw_payload.get("policy_hash"):
        projected["policy_hash"] = raw_payload.get("policy_hash")
    for field_name in extra_allow:
        if field_name in raw_payload and field_name not in projected:
            projected[field_name] = copy.deepcopy(raw_payload[field_name])
    return projected


class ExecutionStore(Protocol):
    def save(self, report: ExecutionReport) -> None:
        """Saves an execution report to the store."""
        ...
        
    def load(self, execution_id: str) -> Optional[ExecutionReport]:
        """Loads an execution report from the store by its ID."""
        ...
        
    def list(self) -> List[str]:
        """Lists all execution report IDs."""
        ...
        
    def delete(self, execution_id: str) -> bool:
        """Deletes an execution report from the store."""
        ...

class JsonExecutionStore:
    """
    Local JSON file store for audit reports.
    Scrubs sensitive data, uses restricted file creation, and provides a
    durable, configurable audit trail.

    Resolution order for the storage directory:
      1. explicit ``directory`` argument,
      2. ``AEGIS_AUDIT_DIR`` environment variable,
      3. ``./aegis_audit`` relative to the current working directory.

    The temp directory is intentionally never used: execution reports are
    compliance artifacts and must survive reboots and temp cleaners.

    Retention: when ``retention_days`` (or ``AEGIS_AUDIT_RETENTION_DAYS``) is
    set, ``save()`` opportunistically prunes stored files older than the limit.
    """

    DEFAULT_DIR_NAME = "aegis_audit"

    def __init__(
        self,
        directory: Optional[str] = None,
        scrub: bool = True,
        retention_days: Optional[int] = None,
    ):
        if directory is None:
            directory = os.getenv("AEGIS_AUDIT_DIR") or self.DEFAULT_DIR_NAME
        self.directory = str(directory)
        self.scrub = scrub

        raw_retention = retention_days if retention_days is not None \
            else os.getenv("AEGIS_AUDIT_RETENTION_DAYS", "")
        try:
            self.retention_days = max(1, int(raw_retention)) if str(raw_retention).strip() else None
        except (TypeError, ValueError):
            self.retention_days = None
        self._last_prune: float = 0.0

        os.makedirs(self.directory, exist_ok=True)
        # Restrict to the owning user where the platform supports it.
        try:
            os.chmod(self.directory, 0o700)
        except OSError:
            pass
        if self.retention_days:
            self._prune_expired()

    def _get_path(self, execution_id: str) -> str:
        return os.path.join(self.directory, f"AG-{execution_id}.json")

    def _prune_expired(self) -> None:
        """Delete report files older than the retention window. Best-effort."""
        import time
        now = time.time()
        if now - self._last_prune < 3600:  # at most once per hour
            return
        self._last_prune = now
        cutoff = now - self.retention_days * 86400
        try:
            for name in os.listdir(self.directory):
                if not (name.startswith("AG-") and name.endswith(".json")):
                    continue
                path = os.path.join(self.directory, name)
                try:
                    if os.path.getmtime(path) < cutoff:
                        os.remove(path)
                        logger.debug(f"Retention prune: removed {name}")
                except OSError:
                    continue
        except OSError:
            pass

    def save(self, report: ExecutionReport) -> None:
        from datetime import datetime, timezone
        report.audit.stored_at = datetime.now(timezone.utc).isoformat()
        path = self._get_path(report.context.execution_id)
        try:
            report_dict = report.to_dict()
            if self.scrub:
                report_dict = scrub_sensitive_telemetry(report_dict)

            # Restricted file creation on platforms that support it (POSIX);
            # falls back gracefully elsewhere.
            fd = None
            try:
                import os as _os
                fd = _os.open(path, _os.O_WRONLY | _os.O_CREAT | _os.O_TRUNC, 0o600)
                with _os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(report_dict, f, indent=2, ensure_ascii=False)
                    f.write("\n")
                fd = None
            except (AttributeError, PermissionError, NotImplementedError):
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(report_dict, f, indent=2, ensure_ascii=False)
            finally:
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

            logger.debug(f"Saved ExecutionReport to {path}")
            if self.retention_days:
                self._prune_expired()
        except Exception as e:
            logger.error(f"Failed to save ExecutionReport: {e}")
            
    def load(self, execution_id: str) -> Optional[ExecutionReport]:
        path = self._get_path(execution_id)
        if not os.path.exists(path):
            return None
            
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data
        except Exception as e:
            logger.error(f"Failed to load ExecutionReport: {e}")
            return None
            
    def list(self) -> List[str]:
        try:
            files = os.listdir(self.directory)
            return [f[3:-5] for f in files if f.startswith("AG-") and f.endswith(".json")]
        except Exception as e:
            logger.error(f"Failed to list ExecutionReports: {e}")
            return []
            
    def delete(self, execution_id: str) -> bool:
        path = self._get_path(execution_id)
        if os.path.exists(path):
            try:
                os.remove(path)
                return True
            except Exception as e:
                logger.error(f"Failed to delete ExecutionReport: {e}")
                return False
        return False


DEFAULT_BACKEND_URL = "https://aegis-backend-zox5.onrender.com"
# Hard cap on concurrent telemetry sender threads. When saturated, reports are
# dropped (telemetry is best-effort) — the caller never queues and never waits.
MAX_TELEMETRY_WORKERS = 8


class AegisCloudExecutionStore:
    """
    An ExecutionStore that streams execution reports to the Aegis Cloud backend.

    Enabled automatically as soon as a project API key is present
    (``AEGIS_PROJECT_KEY`` / ``AEGIS_API_KEY``, or passed explicitly).
    Set ``AEGIS_TELEMETRY_ENABLED=false`` to opt out.

    Transmission is strictly fire-and-forget: every step — scrubbing, JSON
    serialisation, auth and HTTP — happens on dedicated daemon threads, so the
    developer's LLM/tool execution loop is never touched. Under saturation,
    telemetry is dropped rather than buffered: zero added latency, ever.
    """
    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        *,
        outbox_store: Optional[Any] = None,
        outbox_path: Optional[str] = None,
        max_retries: int = 5,
        data_mode: Optional[str] = None,
        allowlisted_fields: Optional[set[str]] = None,
        register_atexit: bool = True,
    ):
        self.api_key = (
            api_key
            or os.getenv("AEGIS_PROJECT_KEY")
            or os.getenv("AEGIS_API_KEY")
            or os.getenv("AEGIS_BACKEND_KEY")
            or os.getenv("AEGIS_KEY")
        )
        # On by default whenever a key exists; explicit env var can force on/off.
        raw_flag = os.getenv("AEGIS_TELEMETRY_ENABLED")
        if raw_flag is not None and str(raw_flag).strip() != "":
            self.telemetry_enabled = raw_flag.strip().lower() in ("true", "1")
        else:
            self.telemetry_enabled = bool(self.api_key)
        self.base_url = (base_url or DEFAULT_BACKEND_URL).rstrip("/")
        raw_mode = (data_mode or os.getenv("AEGIS_DATA_MODE") or "metadata_only").strip().lower()
        self.data_mode = raw_mode if raw_mode in ("metadata_only", "full") else "metadata_only"
        self.allowlisted_fields = set(allowlisted_fields or ())
        self.sdk_token: Optional[str] = None
        self.project_id: Optional[str] = None
        self._auth_lock = threading.Lock()
        self._worker_slots = threading.BoundedSemaphore(MAX_TELEMETRY_WORKERS)
        self._threads_lock = threading.Lock()
        self._active_threads: list[threading.Thread] = []
        self.max_retries = max(1, int(max_retries))
        self._outbox_store = outbox_store
        self._outbox_path = outbox_path or os.getenv("AEGIS_OUTBOX_PATH")
        self.last_auth_error: Optional[str] = None
        self.last_upload_error: Optional[str] = None
        self.last_http_status: Optional[int] = None
        self.total_sent: int = 0
        self.total_failed: int = 0
        self._http_client: Optional[Any] = None
        if register_atexit:
            ref = weakref.ref(self)
            atexit.register(lambda r=ref: r() is not None and r().flush(timeout=5.0))

    def _get_http(self) -> Any:
        if self._http_client is None:
            import httpx
            self._http_client = httpx.Client(timeout=15.0)
        return self._http_client

    @property
    def outbox(self) -> Any:
        if self._outbox_store is None:
            from ..runtime.stores.telemetry_outbox import FileTelemetryOutboxStore
            path = self._outbox_path or os.path.join(
                os.getenv("AEGIS_AUDIT_DIR") or JsonExecutionStore.DEFAULT_DIR_NAME,
                "telemetry_outbox.json",
            )
            self._outbox_store = FileTelemetryOutboxStore(path)
        return self._outbox_store

    @property
    def is_active(self) -> bool:
        return bool(self.telemetry_enabled and self.base_url and self.api_key)

    async def initialize(self) -> None:
        # Opportunistically flush any pending outbox items from prior crashed runs
        if self.is_active:
            self._spawn_flush_thread()
        return

    def _sync_authenticate(self) -> None:
        """Blocking SDK auth. Must be called with self._auth_lock held."""
        if not self.sdk_token:
            try:
                client = self._get_http()
                response = client.post(
                    f"{self.base_url}/api/sdk/auth",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                )
                if response.status_code != 200:
                    self.last_auth_error = f"HTTP {response.status_code}: {response.text[:300]}"
                    logger.warning(
                        "Aegis SDK auth failed against %s/api/sdk/auth (%s)",
                        self.base_url,
                        self.last_auth_error,
                    )
                    return
                data = response.json()
                self.sdk_token = data.get("sdk_token")
                self.project_id = data.get("project_id")
                self.last_auth_error = None
                logger.debug(f"SDK Auth success for project_id: {self.project_id}")
            except Exception as e:
                self.last_auth_error = str(e)
                logger.warning(
                    "Aegis SDK auth error against %s/api/sdk/auth: %s",
                    self.base_url,
                    e,
                )

    def _prepare_payload(self, report: Any) -> tuple[str, dict[str, Any]]:
        from datetime import datetime, timezone
        import uuid

        now_iso = datetime.now(timezone.utc).isoformat()
        if hasattr(report, "audit"):
            if not getattr(report.audit, "created_at", None):
                report.audit.created_at = now_iso
            if hasattr(report.audit, "stored_at"):
                report.audit.stored_at = now_iso

        if isinstance(report, dict):
            raw_payload = copy.deepcopy(report)
        elif hasattr(report, "to_dict"):
            raw_payload = report.to_dict()
        else:
            raw_payload = dict(report)

        if "audit" not in raw_payload or not isinstance(raw_payload["audit"], dict):
            raw_payload["audit"] = {}
        if not raw_payload["audit"].get("created_at"):
            raw_payload["audit"]["created_at"] = now_iso
        if not raw_payload["audit"].get("stored_at"):
            raw_payload["audit"]["stored_at"] = now_iso

        if "context" not in raw_payload or not isinstance(raw_payload["context"], dict):
            raw_payload["context"] = {}
        if self.project_id:
            raw_payload["context"]["project_id"] = self.project_id
        if not raw_payload["context"].get("execution_id"):
            raw_payload["context"]["execution_id"] = str(uuid.uuid4())

        if "summary" not in raw_payload or not isinstance(raw_payload["summary"], dict):
            raw_payload["summary"] = {}
        status_val = raw_payload.get("status") or raw_payload["summary"].get("status") or "SUCCESS"
        if status_val not in ("SUCCESS", "FAILED", "BLOCKED", "PARKED", "PENDING", "KILLED", "CANCELLED"):
            status_val = "FAILED"
        raw_payload["summary"]["status"] = status_val
        raw_payload["status"] = status_val
        if raw_payload.get("outcome") and not raw_payload["summary"].get("outcome"):
            raw_payload["summary"]["outcome"] = raw_payload["outcome"]
        if not raw_payload["summary"].get("display_model"):
            planner_model = (raw_payload.get("planner") or {}).get("model")
            if raw_payload["summary"].get("outcome") in ("SECURITY_BLOCK", "POLICY_VIOLATION") or status_val in ("BLOCKED", "PARKED", "KILLED"):
                raw_payload["summary"]["display_model"] = "Aegis"
            else:
                raw_payload["summary"]["display_model"] = (
                    planner_model if planner_model and str(planner_model).lower() != "unknown" else "Aegis"
                )

        exec_id = str(raw_payload["context"]["execution_id"])
        if self.data_mode == "metadata_only":
            raw_payload = build_metadata_only_report(
                raw_payload,
                allowlisted_fields=self.allowlisted_fields,
            )
        scrubbed_payload = scrub_sensitive_telemetry(raw_payload)
        if self.project_id:
            scrubbed_payload["context"]["project_id"] = self.project_id
        return exec_id, scrubbed_payload

    def enqueue_report(self, report: Any) -> Any:
        """Persist a scrubbed report to the durable outbox before async upload."""
        from ..runtime.stores.telemetry_outbox import OutboxRecord, compute_payload_hash

        exec_id, scrubbed_payload = self._prepare_payload(report)
        hash_basis = copy.deepcopy(scrubbed_payload)
        if isinstance(hash_basis.get("audit"), dict):
            hash_basis["audit"].pop("created_at", None)
            hash_basis["audit"].pop("stored_at", None)
        payload_hash = compute_payload_hash(hash_basis)
        rec = OutboxRecord(
            event_id=f"{exec_id}:{payload_hash[:12]}",
            execution_id=exec_id,
            payload=scrubbed_payload,
            payload_hash=payload_hash,
            max_attempts=self.max_retries,
        )
        return self.outbox.enqueue(rec)

    def _send_payload_sync(self, scrubbed_payload: dict[str, Any], exec_id: str) -> tuple[bool, Optional[str]]:
        import httpx

        with self._auth_lock:
            if not self.sdk_token:
                self._sync_authenticate()
            token = self.sdk_token
        if not token:
            return False, "SDK authentication failed"

        if self.project_id:
            scrubbed_payload.setdefault("context", {})["project_id"] = self.project_id

        import uuid as _uuid
        headers = {
            "Authorization": f"Bearer {token}",
            "Idempotency-Key": exec_id,
            "X-Idempotency-Key": exec_id,
            "X-Request-ID": str(_uuid.uuid4()),
        }
        try:
            client = self._get_http()
            res = client.post(
                f"{self.base_url}/api/sdk/executions",
                headers=headers,
                json=scrubbed_payload,
            )
            if res.status_code == 401:
                with self._auth_lock:
                    self.sdk_token = None
                    self._sync_authenticate()
                    token = self.sdk_token
                if not token:
                    return False, "SDK re-authentication failed"
                res = client.post(
                    f"{self.base_url}/api/sdk/executions",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Idempotency-Key": exec_id,
                        "X-Idempotency-Key": exec_id,
                        "X-Request-ID": headers["X-Request-ID"],
                    },
                    json=scrubbed_payload,
                )
            self.last_http_status = res.status_code
            if res.status_code in (200, 201, 409):
                self.last_upload_error = None
                self.total_sent += 1
                logger.debug(f"Telemetry recorded for execution {exec_id}")
                return True, None
            err = f"status {res.status_code}: {res.text[:500]}"
            self.last_upload_error = err
            self.total_failed += 1
            logger.warning(f"Telemetry failed for {exec_id} ({err})")
            return False, err
        except Exception as e:
            self.last_upload_error = str(e)
            self.total_failed += 1
            logger.warning(f"Telemetry transmission error: {e}")
            return False, str(e)

    def flush_outbox(self, limit: int = 20) -> int:
        """Flush due outbox records to the backend; returns count of sent records."""
        if not self.is_active:
            return 0
        due = self.outbox.claim_due(limit=limit)
        sent_count = 0
        for rec in due:
            ok, err = self._send_payload_sync(rec.payload, rec.execution_id)
            if ok:
                self.outbox.mark_sent(rec.event_id)
                sent_count += 1
            else:
                self.outbox.mark_failed(rec.event_id, err or "upload failed")
        return sent_count

    def _do_save_sync(self, report: Any) -> None:
        """Full send pipeline — enqueue durably and flush."""
        if not self.is_active:
            return
        try:
            self.enqueue_report(report)
            self.flush_outbox()
        except Exception as e:
            logger.warning(f"Telemetry transmission error: {e}")

    def _spawn_flush_thread(self) -> None:
        if not self._worker_slots.acquire(blocking=False):
            logger.debug("Telemetry workers saturated — outbox remains queued for next flush.")
            return

        def _runner() -> None:
            current = threading.current_thread()
            try:
                self.flush_outbox()
            except Exception as e:
                logger.warning(f"Telemetry background error: {e}")
            finally:
                with self._threads_lock:
                    if current in self._active_threads:
                        self._active_threads.remove(current)
                try:
                    self._worker_slots.release()
                except ValueError:
                    pass

        t = threading.Thread(
            target=_runner, daemon=True, name="aegis-telemetry-send"
        )
        with self._threads_lock:
            self._active_threads.append(t)
        t.start()

    def flush(self, timeout: float = 10.0) -> dict[str, Any]:
        """Wait for active flush threads and synchronously drain due outbox records."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            with self._threads_lock:
                threads = [t for t in self._active_threads if t.is_alive()]
            if not threads:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            threads[0].join(timeout=min(remaining, 0.25))

        sent_now = 0
        if self.is_active:
            try:
                sent_now = self.flush_outbox()
            except Exception as e:
                logger.warning("Telemetry flush_outbox error: %s", e)
        status = self.get_status()
        status["flushed_now"] = sent_now
        return status

    def close(self, timeout: float = 10.0) -> dict[str, Any]:
        return self.flush(timeout=timeout)

    def shutdown(self, timeout: float = 10.0) -> dict[str, Any]:
        return self.flush(timeout=timeout)

    def submit_approval_sync(self, ticket: dict[str, Any]) -> Optional[dict[str, Any]]:
        """Submit a metadata-only approval ticket to POST /api/sdk/approvals."""
        if not self.is_active:
            return None
        import httpx
        import secrets

        with self._auth_lock:
            if not self.sdk_token:
                self._sync_authenticate()
            token = self.sdk_token
        if not token:
            return None

        exec_id = str(ticket.get("execution_id") or "")
        tool_name = str(ticket.get("tool_name") or "AEGIS_PROMPT_GATE")
        args_hash = str(ticket.get("args_hash") or ticket.get("prompt_hash") or hashlib.sha256(exec_id.encode()).hexdigest())
        if len(args_hash) != 64:
            args_hash = hashlib.sha256(args_hash.encode()).hexdigest()

        args_preview = ticket.get("args_preview")
        if not isinstance(args_preview, dict):
            args_preview = {}
        exec_summary = ticket.get("execution_summary")

        payload = {
            "execution_id": exec_id,
            "session_id": str(ticket.get("session_id") or exec_id),
            "tool_call_id": str(ticket.get("tool_call_id") or f"tc_{secrets.token_hex(6)}"),
            "tool_name": tool_name,
            "args_hash": args_hash,
            "args_preview": args_preview,
            "client_nonce": str(ticket.get("client_nonce") or secrets.token_hex(12)),
            "idempotency_key": str(ticket.get("idempotency_key") or f"apr:{exec_id}:{tool_name}:{args_hash[:12]}"),
            "risk_level": str(ticket.get("risk_level") or "HIGH"),
            "risk_score": float(ticket.get("risk_score") or 0.9),
            "reason": str(ticket.get("reason") or "Approval required by Aegis"),
            "policy_rules": list(ticket.get("policy_rules") or []),
            "ttl_seconds": min(3600, max(1, int(ticket.get("ttl_seconds") or 3600))),
            "batch_id": ticket.get("batch_id"),
            "approval_kind": str(ticket.get("approval_kind") or "TOOL_APPROVAL"),
            "action_scope": str(ticket.get("action_scope") or "TOOL"),
            "security_block_id": ticket.get("security_block_id"),
            "prompt_hash": ticket.get("prompt_hash"),
            "execution_summary": str(exec_summary)[:240] if exec_summary else None,
        }
        headers = {
            "Authorization": f"Bearer {token}",
            "Idempotency-Key": payload["idempotency_key"],
        }
        try:
            client = self._get_http()
            res = client.post(f"{self.base_url}/api/sdk/approvals", headers=headers, json=payload)
            if res.status_code == 401:
                with self._auth_lock:
                    self.sdk_token = None
                    self._sync_authenticate()
                    token = self.sdk_token
                if token:
                    headers["Authorization"] = f"Bearer {token}"
                    res = client.post(f"{self.base_url}/api/sdk/approvals", headers=headers, json=payload)
            if res.status_code in (200, 201):
                return res.json()
            logger.warning("SDK approval submit failed (%s): %s", res.status_code, res.text[:300])
        except Exception as exc:
            logger.warning("SDK approval submit error: %s", exc)
        return None

    def submit_approval_async(self, ticket: dict[str, Any]) -> None:
        """Submit metadata-only approval ticket on a tracked background thread."""
        if not self.is_active:
            return

        def _runner() -> None:
            current = threading.current_thread()
            try:
                self.submit_approval_sync(ticket)
            finally:
                with self._threads_lock:
                    if current in self._active_threads:
                        self._active_threads.remove(current)

        t = threading.Thread(target=_runner, daemon=True, name="aegis-approval-send")
        with self._threads_lock:
            self._active_threads.append(t)
        t.start()

    def get_status(self) -> dict[str, Any]:
        outbox_stats = self.outbox.stats() if hasattr(self.outbox, "stats") else {}
        return {
            "active": self.is_active,
            "data_mode": self.data_mode,
            "base_url": self.base_url,
            "authenticated": bool(self.sdk_token),
            "project_id": self.project_id,
            "last_auth_error": self.last_auth_error,
            "last_upload_error": self.last_upload_error,
            "last_http_status": self.last_http_status,
            "total_sent": self.total_sent,
            "total_failed": self.total_failed,
            "outbox": outbox_stats,
        }

    def save_async(self, report: ExecutionReport) -> None:
        """Persists to durable outbox synchronously, then flushes asynchronously."""
        if not self.is_active:
            return
        try:
            self.enqueue_report(report)
        except Exception as e:
            logger.warning(f"Telemetry outbox enqueue error: {e}")
        self._spawn_flush_thread()

    def save(self, report: ExecutionReport) -> None:
        """Sync entrypoint — dispatches asynchronously, never blocks."""
        self.save_async(report)

    def save_and_wait(self, report: ExecutionReport, timeout: float = 15.0) -> None:
        """Synchronously send and wait for completion (used by ResumeWorker & tests)."""
        if not self.is_active:
            return
        self._do_save_sync(report)

    def load(self, execution_id: str) -> Optional[ExecutionReport]:
        return None

    def list(self) -> List[str]:
        return []

    def delete(self, execution_id: str) -> bool:
        return False


class CompositeExecutionStore:
    """Dispatches execution reports across multiple stores (e.g. Local JSON + Cloud)."""
    def __init__(self, stores: List[Any]):
        self.stores = stores

    async def initialize(self) -> None:
        import asyncio
        for s in self.stores:
            if hasattr(s, "initialize"):
                res = s.initialize()
                if asyncio.iscoroutine(res):
                    await res

    def save(self, report: ExecutionReport) -> None:
        for s in self.stores:
            try:
                s.save(report)
            except Exception as e:
                logger.warning("Composite store error in save: %s", e)

    def save_async(self, report: ExecutionReport) -> None:
        for s in self.stores:
            try:
                if hasattr(s, "save_async"):
                    s.save_async(report)
                elif hasattr(s, "save"):
                    s.save(report)
            except Exception as e:
                logger.warning("Composite store error in save_async: %s", e)

    def save_and_wait(self, report: ExecutionReport, timeout: float = 15.0) -> None:
        for s in self.stores:
            try:
                if hasattr(s, "save_and_wait"):
                    s.save_and_wait(report, timeout=timeout)
                elif hasattr(s, "save"):
                    s.save(report)
            except Exception as e:
                logger.warning("Composite store error in save_and_wait: %s", e)

    def flush(self, timeout: float = 10.0) -> list[Any]:
        results: list[Any] = []
        for s in self.stores:
            if hasattr(s, "flush"):
                try:
                    results.append(s.flush(timeout=timeout))
                except Exception as e:
                    logger.warning("Composite store error in flush: %s", e)
        return results

    def close(self, timeout: float = 10.0) -> list[Any]:
        return self.flush(timeout=timeout)

    def shutdown(self, timeout: float = 10.0) -> list[Any]:
        return self.flush(timeout=timeout)

    def submit_approval_sync(self, ticket: dict[str, Any]) -> Optional[dict[str, Any]]:
        for s in self.stores:
            if hasattr(s, "submit_approval_sync"):
                res = s.submit_approval_sync(ticket)
                if res is not None:
                    return res
        return None

    def submit_approval_async(self, ticket: dict[str, Any]) -> None:
        for s in self.stores:
            if hasattr(s, "submit_approval_async"):
                s.submit_approval_async(ticket)
                return

    def get_status(self) -> list[Any]:
        return [s.get_status() for s in self.stores if hasattr(s, "get_status")]

    def load(self, execution_id: str) -> Optional[ExecutionReport]:
        for s in self.stores:
            if hasattr(s, "load"):
                val = s.load(execution_id)
                if val is not None:
                    return val
        return None

    def list(self) -> List[str]:
        results = set()
        for s in self.stores:
            if hasattr(s, "list"):
                results.update(s.list())
        return list(results)

    def delete(self, execution_id: str) -> bool:
        deleted = False
        for s in self.stores:
            if hasattr(s, "delete"):
                deleted = s.delete(execution_id) or deleted
        return deleted



