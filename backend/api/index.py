"""Vercel Python serverless ASGI entrypoint for the Aegis Cloud FastAPI backend."""

from __future__ import annotations

import json
import sys
from pathlib import Path

backend_dir = Path(__file__).resolve().parent.parent
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))


def _load_app():
    try:
        from app.main import app as fastapi_app

        return fastapi_app
    except Exception as import_error:
        err_body = json.dumps(
            {
                "error": "Backend failed to start",
                "detail": str(import_error),
            }
        ).encode("utf-8")

        async def fallback_app(scope, receive, send):
            if scope["type"] == "http":
                await send(
                    {
                        "type": "http.response.start",
                        "status": 500,
                        "headers": [(b"content-type", b"application/json")],
                    }
                )
                await send({"type": "http.response.body", "body": err_body})

        return fallback_app


app = _load_app()
