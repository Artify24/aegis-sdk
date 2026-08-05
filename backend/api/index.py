import sys
import json
from pathlib import Path

# Add backend root to sys.path so `app` module resolves correctly on Vercel
backend_dir = Path(__file__).resolve().parent.parent
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

# CORS headers injected at raw ASGI level — present even if FastAPI crashes
_CORS_HEADERS = [
    (b"access-control-allow-origin", b"*"),
    (b"access-control-allow-credentials", b"true"),
    (b"access-control-allow-methods", b"GET, POST, PUT, PATCH, DELETE, OPTIONS"),
    (b"access-control-allow-headers", b"Authorization, Content-Type, Accept, X-Requested-With"),
]


class CORSWrapper:
    """Raw ASGI middleware: injects CORS headers on every response so they are
    present even when FastAPI errors before setting any headers."""

    def __init__(self, inner):
        self._inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self._inner(scope, receive, send)
            return

        # Respond to OPTIONS pre-flight immediately without touching FastAPI
        if scope.get("method") == "OPTIONS":
            await send({"type": "http.response.start", "status": 204, "headers": _CORS_HEADERS})
            await send({"type": "http.response.body", "body": b""})
            return

        async def send_with_cors(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                existing = {k.lower() for k, _ in headers}
                for k, v in _CORS_HEADERS:
                    if k not in existing:
                        headers.append((k, v))
                message = {**message, "headers": headers}
            await send(message)

        await self._inner(scope, receive, send_with_cors)


# --- Build the top-level `app` that Vercel looks for -------------------------

try:
    from app.main import app as _fastapi_app
    _inner = _fastapi_app
except Exception as _import_error:
    # Fallback: a minimal ASGI app that returns the import error as JSON
    # so the frontend can see what went wrong instead of a blank CORS failure.
    _err_body = json.dumps({
        "error": "Backend failed to start",
        "detail": str(_import_error),
    }).encode()

    async def _inner(scope, receive, send):  # type: ignore[misc]
        if scope["type"] == "http":
            await send({
                "type": "http.response.start",
                "status": 500,
                "headers": _CORS_HEADERS + [(b"content-type", b"application/json")],
            })
            await send({"type": "http.response.body", "body": _err_body})

# Top-level `app` — Vercel detects this name at build time
app = CORSWrapper(_inner)
