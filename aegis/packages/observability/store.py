import json
import os
import logging
from typing import Protocol, List, Optional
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
    def __init__(self, api_key: Optional[str] = None, base_url: Optional[str] = None):
        if not api_key:
            api_key = os.getenv("AEGIS_PROJECT_KEY", "")
        self.api_key = api_key.strip().strip('"\'') if api_key else ""
        if not base_url:
            base_url = os.getenv("AEGIS_BACKEND_URL", "https://aegis-sdk-backend.vercel.app")
        self.base_url = base_url.rstrip("/")
        self.sdk_token: Optional[str] = None
        self.project_id: Optional[str] = None
        
    async def initialize(self) -> None:
        """Async initialization method called during SDK kernel start."""
        await self._authenticate()

    async def _authenticate(self) -> None:
        if not self.api_key:
            logger.warning("[AEGIS SDK] Warning: AEGIS_PROJECT_KEY is empty. Telemetry upload disabled.")
            return
        try:
            import httpx
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.post(
                    f"{self.base_url}/api/sdk/auth",
                    headers={"Authorization": f"Bearer {self.api_key}"}
                )
                if response.status_code != 200:
                    logger.error(f"[AEGIS SDK AUTH FAILED] Status {response.status_code}: {response.text}")
                    return
                data = response.json()
                self.sdk_token = data.get("sdk_token")
                self.project_id = data.get("project_id")
                logger.info(f"[AEGIS SDK AUTH SUCCESS] Authenticated for project_id: {self.project_id}")
        except Exception as e:
            logger.error(f"[AEGIS SDK AUTH ERROR] {e}")

    async def save_async(self, report: ExecutionReport) -> None:
        if not self.sdk_token:
            await self._authenticate()
        if not self.sdk_token:
            logger.warning("[AEGIS SDK] Skipping telemetry upload due to missing auth token or auth failure.")
            return

        from datetime import datetime, timezone
        report.audit.stored_at = datetime.now(timezone.utc).isoformat()
        if self.project_id:
            report.context.project_id = self.project_id

        try:
            import httpx
            async with httpx.AsyncClient(timeout=15) as client:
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
                    logger.error(f"[AEGIS SDK TELEMETRY FAILED] Status {res.status_code}: {res.text}")
                else:
                    logger.info(f"[AEGIS SDK TELEMETRY SUCCESS] Uploaded execution {report.execution_id} to Cloud Dashboard.")
        except Exception as e:
            logger.error(f"[AEGIS SDK TELEMETRY ERROR] {e}")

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

