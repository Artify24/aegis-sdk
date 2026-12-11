import time
import uuid
from starlette.middleware.base import BaseHTTPMiddleware

from app.services.logging_service import reset_log_correlation, set_log_correlation
from app.services.metrics_service import record_latency, record_metric


class RequestIDMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))
        request.state.request_id = request_id
        token = set_log_correlation(request_id=request_id)
        start = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            duration_ms = (time.perf_counter() - start) * 1000.0
            path = getattr(request.url, "path", "/")
            record_metric("http_requests_total", 1, {"method": request.method, "status": str(status_code)})
            record_latency("http_request_duration_ms", duration_ms, {"path": path})
            if status_code >= 500:
                record_metric("http_errors_total", 1, {"status": str(status_code)})
            reset_log_correlation(token)
