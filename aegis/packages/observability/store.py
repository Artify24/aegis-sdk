import json
import os
import logging
from typing import Any,Protocol, List, Optional
from .models import ExecutionReport

logger = logging.getLogger(__name__)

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
    A temporary ExecutionStore that serializes reports to local JSON files.
    This fulfills the requirement of an abstract store that can later be 
    swapped out for a MongoExecutionStore.
    """
    def __init__(self, directory: Optional[str] = None):
        if directory is None:
            import tempfile, pathlib
            directory = str(pathlib.Path(tempfile.gettempdir()) / "aegis_reports")
        self.directory = directory
        os.makedirs(self.directory, exist_ok=True)
        
    def _get_path(self, execution_id: str) -> str:
        return os.path.join(self.directory, f"AG-{execution_id}.json")
        
    def save(self, report: ExecutionReport) -> None:
        from datetime import datetime, timezone
        report.audit.stored_at = datetime.now(timezone.utc).isoformat()
        path = self._get_path(report.context.execution_id)
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(report.to_dict(), f, indent=2, ensure_ascii=False)
            logger.info(f"Saved ExecutionReport to {path}")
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


class AegisCloudExecutionStore:
    """
    An ExecutionStore that streams telemetry securely to an Aegis Cloud backend.
    """
    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
    ):
        from ..layers.layer1.keys import get_aegis_backend_url
        self.api_key = (
            api_key
            or os.getenv("AEGIS_PROJECT_KEY")
            or os.getenv("AEGIS_API_KEY")
            or os.getenv("AEGIS_BACKEND_KEY")
            or os.getenv("AEGIS_KEY")
        )
        if not base_url:
            base_url = get_aegis_backend_url()
        self.base_url = base_url.rstrip("/")
        self.sdk_token: Optional[str] = None
        self.project_id: Optional[str] = None
        self._client: Optional[Any] = None
        
    def _get_client(self):
        import httpx
        if self._client is None or getattr(self._client, "is_closed", True):
            self._client = httpx.AsyncClient(timeout=15)
        return self._client

    async def initialize(self) -> None:
        """Async initialization method called during SDK kernel start."""
        if not self.sdk_token:
            await self._authenticate()

    async def _authenticate(self) -> None:
        if not self.api_key:
            logger.debug("AEGIS_PROJECT_KEY is empty. Telemetry upload disabled.")
            return
        try:
            client = self._get_client()
            response = await client.post(
                f"{self.base_url}/api/sdk/auth",
                headers={"Authorization": f"Bearer {self.api_key}"}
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

    async def save_async(self, report: ExecutionReport) -> None:
        if not self.sdk_token:
            await self._authenticate()
        if not self.sdk_token:
            return

        from datetime import datetime, timezone
        report.audit.stored_at = datetime.now(timezone.utc).isoformat()
        if self.project_id:
            report.context.project_id = self.project_id

        try:
            exec_id = getattr(report, "execution_id", "") or (report.context.execution_id if hasattr(report, "context") else "unknown")
            client = self._get_client()
            res = await client.post(
                f"{self.base_url}/api/sdk/executions",
                headers={"Authorization": f"Bearer {self.sdk_token}"},
                json=report.to_dict()
            )
            if res.status_code == 401:
                await self._authenticate()
                if self.sdk_token:
                    res = await client.post(
                        f"{self.base_url}/api/sdk/executions",
                        headers={"Authorization": f"Bearer {self.sdk_token}"},
                        json=report.to_dict()
                    )
            if res.status_code not in (200, 201):
                logger.debug(f"Telemetry upload returned status {res.status_code}")
            else:
                logger.debug(f"Telemetry recorded for execution {exec_id}")
        except Exception as e:
            logger.debug(f"Telemetry network error: {e}")

    def save(self, report: ExecutionReport) -> None:
        import asyncio
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                loop.create_task(self.save_async(report))
            else:
                asyncio.run(self.save_async(report))
        except Exception:
            asyncio.run(self.save_async(report))


    def load(self, execution_id: str) -> Optional[ExecutionReport]:
        return None

    def list(self) -> List[str]:
        return []

    def delete(self, execution_id: str) -> bool:
        return False

