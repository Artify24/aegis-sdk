"""Vercel Python serverless ASGI entrypoint for the Aegis Cloud FastAPI backend."""

from __future__ import annotations

import json
import sys
from pathlib import Path

backend_dir = Path(__file__).resolve().parent.parent
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

try:
    from app.main import app  # noqa: E402
except Exception as _import_error:
    _err_body = json.dumps(
        {
            "error": "Backend failed to start",
            "detail": str(_import_error),
        }
    ).encode("utf-8")

    async def app(scope, receive, send):  # type: ignore[no-redef]
        if scope["type"] == "http":
            await send(
                {
                    "type": "http.response.start",
                    "status": 500,
                    "headers": [(b"content-type", b"application/json")],
                }
            )
            await send({"type": "http.response.body", "body": _err_body})
