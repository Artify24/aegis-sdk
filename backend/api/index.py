import sys
from pathlib import Path

# Add backend root to sys.path so `app` module resolves correctly on Vercel
backend_dir = Path(__file__).resolve().parent.parent
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))


# --- CORS wrapper -----------------------------------------------------------
# We inject CORS headers at the raw ASGI level so they are present even if
# FastAPI itself crashes during startup or request handling.
# ---------------------------------------------------------------------------

CORS_HEADERS = [
    (b"access-control-allow-origin", b"*"),
    (b"access-control-allow-credentials", b"true"),
    (b"access-control-allow-methods", b"GET, POST, PUT, PATCH, DELETE, OPTIONS"),
    (b"access-control-allow-headers", b"Authorization, Content-Type, Accept, X-Requested-With"),
]


class CORSWrapper:
    """Minimal ASGI middleware that injects CORS headers on every response
    (including error responses returned by Vercel before FastAPI runs)."""

    def __init__(self, app):
        self._app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            # Handle pre-flight OPTIONS immediately — no need to reach FastAPI
            if scope.get("method") == "OPTIONS":
                await send({
                    "type": "http.response.start",
                    "status": 204,
                    "headers": CORS_HEADERS,
                })
                await send({"type": "http.response.body", "body": b""})
                return

            # Wrap `send` to inject headers on every other response
            async def send_with_cors(message):
                if message["type"] == "http.response.start":
                    headers = list(message.get("headers", []))
                    existing_keys = {k.lower() for k, _ in headers}
                    for key, value in CORS_HEADERS:
                        if key not in existing_keys:
                            headers.append((key, value))
                    message = {**message, "headers": headers}
                await send(message)

            await self._app(scope, receive, send_with_cors)
        else:
            await self._app(scope, receive, send)


# Import and wrap the FastAPI app
try:
    from app.main import app as _app
    app = CORSWrapper(_app)
except Exception as e:
    # If FastAPI fails to import, expose a minimal fallback ASGI app so Vercel
    # still returns a JSON error with CORS headers (not a bare 500).
    import json

    async def app(scope, receive, send):
        if scope["type"] == "http":
            body = json.dumps({"error": "Backend failed to start", "detail": str(e)}).encode()
            await send({
                "type": "http.response.start",
                "status": 500,
                "headers": CORS_HEADERS + [(b"content-type", b"application/json")],
            })
            await send({"type": "http.response.body", "body": body})

__all__ = ["app"]
