import json
import os
import copy
import logging
import threading
from typing import Any, Protocol, List, Optional
from .models import ExecutionReport

logger = logging.getLogger(__name__)

def scrub_sensitive_telemetry(data: Any) -> Any:
    """
    Recursively scrubs API keys, auth tokens, passwords, raw prompts, and full environment variables
    from reports before local persistence or remote transmission.
    """
    if isinstance(data, dict):
        scrubbed = {}
        for k, v in data.items():
            k_lower = str(k).lower()
            if any(secret_word in k_lower for secret_word in ("key", "token", "secret", "password", "auth", "credential", "environ", "env")):
                scrubbed[k] = "[REDACTED]"
            elif k_lower in ("prompt", "plan", "reasoning") and isinstance(v, str) and len(v) > 200:
                # Mask prompt if telemetry is exported
                scrubbed[k] = v[:60] + "... [TRUNCATED_FOR_TELEMETRY]"
            else:
                scrubbed[k] = scrub_sensitive_telemetry(v)
        return scrubbed
    elif isinstance(data, list):
        return [scrub_sensitive_telemetry(item) for item in data]
    return data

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


DEFAULT_BACKEND_URL = "https://aegis-sdk-backend.vercel.app"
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
    ):
        self.api_key = (
            api_key
            or os.getenv("AEGIS_PROJECT_KEY")
            or os.getenv("AEGIS_API_KEY")
        )
        # On by default whenever a key exists; explicit env var can force on/off.
        raw_flag = os.getenv("AEGIS_TELEMETRY_ENABLED")
        if raw_flag is not None and str(raw_flag).strip() != "":
            self.telemetry_enabled = raw_flag.strip().lower() in ("true", "1")
        else:
            self.telemetry_enabled = bool(self.api_key)
        self.base_url = (
            base_url
            or os.getenv("AEGIS_BACKEND_URL")
            or DEFAULT_BACKEND_URL
        ).rstrip("/")
        self.sdk_token: Optional[str] = None
        self.project_id: Optional[str] = None
        self._auth_lock = threading.Lock()
        self._worker_slots = threading.BoundedSemaphore(MAX_TELEMETRY_WORKERS)

    @property
    def is_active(self) -> bool:
        return bool(self.telemetry_enabled and self.base_url and self.api_key)

    async def initialize(self) -> None:
        # Intentionally a no-op: authentication happens lazily inside the
        # background sender thread so runtime startup is never delayed.
        return

    def _sync_authenticate(self) -> None:
        """Blocking SDK auth. Must be called with self._auth_lock held."""
        import httpx
        if not self.sdk_token:
            try:
                with httpx.Client(timeout=10) as client:
                    response = client.post(
                        f"{self.base_url}/api/sdk/auth",
                        headers={"Authorization": f"Bearer {self.api_key}"},
                    )
                if response.status_code != 200:
                    logger.debug(f"SDK Auth failed (status {response.status_code})")
                    return
                data = response.json()
                self.sdk_token = data.get("sdk_token")
                self.project_id = data.get("project_id")
                logger.debug(f"SDK Auth success for project_id: {self.project_id}")
            except Exception as e:
                logger.debug(f"SDK Auth error: {e}")

    def _do_save_sync(self, report: ExecutionReport) -> None:
        """Full send pipeline — runs entirely on a background worker thread."""
        if not self.is_active:
            return

        from datetime import datetime, timezone
        try:
            report.audit.stored_at = datetime.now(timezone.utc).isoformat()
            with self._auth_lock:
                if not self.sdk_token:
                    self._sync_authenticate()
                token = self.sdk_token
            if not token:
                return
            if self.project_id and hasattr(report, "context"):
                report.context.project_id = self.project_id

            exec_id = getattr(report, "execution_id", "") or (
                report.context.execution_id if hasattr(report, "context") else "unknown"
            )
            scrubbed_payload = scrub_sensitive_telemetry(report.to_dict())

            import httpx
            headers = {"Authorization": f"Bearer {token}"}
            with httpx.Client(timeout=15) as client:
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
                        return
                    res = client.post(
                        f"{self.base_url}/api/sdk/executions",
                        headers={"Authorization": f"Bearer {token}"},
                        json=scrubbed_payload,
                    )
            if res.status_code in (200, 201):
                logger.debug(f"Telemetry recorded for execution {exec_id}")
        except Exception as e:
            logger.debug(f"Telemetry network error: {e}")

    def save_async(self, report: ExecutionReport) -> None:
        """Dispatches the report to the backend without blocking the caller."""
        if not self.is_active:
            return
        # Non-blocking slot check: under load we drop telemetry instead of
        # queueing work that could slow the developer's application.
        if not self._worker_slots.acquire(blocking=False):
            logger.debug("Telemetry workers saturated — dropping report (best-effort).")
            return

        def _runner() -> None:
            try:
                self._do_save_sync(report)
            except Exception as e:
                logger.debug(f"Telemetry background error: {e}")
            finally:
                try:
                    self._worker_slots.release()
                except ValueError:
                    pass

        threading.Thread(
            target=_runner, daemon=True, name="aegis-telemetry-send"
        ).start()

    def save(self, report: ExecutionReport) -> None:
        """Sync entrypoint — dispatches asynchronously, never blocks."""
        self.save_async(report)

    def load(self, execution_id: str) -> Optional[ExecutionReport]:
        return None

    def list(self) -> List[str]:
        return []

    def delete(self, execution_id: str) -> bool:
        return False


