#!/usr/bin/env python3
"""
Aegis Backend Health Tracker
Prevents Render free tier from spinning down by pinging the backend every 10 minutes.
Run as a background service or cron job.
"""

import os
import sys
import time
import signal
import logging
import requests
from datetime import datetime
from typing import Optional

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
logger = logging.getLogger(__name__)

class HealthTracker:
    def __init__(
        self,
        backend_url: str,
        interval_seconds: int = 600,  # 10 minutes
        timeout_seconds: int = 30,
        health_endpoint: str = "/healthz",
        ready_endpoint: str = "/readyz"
    ):
        self.backend_url = backend_url.rstrip("/")
        self.interval = interval_seconds
        self.timeout = timeout_seconds
        self.health_endpoint = health_endpoint
        self.ready_endpoint = ready_endpoint
        self.running = False
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "Aegis-HealthTracker/1.0"})

    def ping(self, endpoint: str) -> tuple[bool, float, str]:
        """Ping a single endpoint. Returns (success, latency_ms, details)."""
        url = f"{self.backend_url}{endpoint}"
        start = time.time()
        try:
            resp = self.session.get(url, timeout=self.timeout)
            latency = (time.time() - start) * 1000
            if resp.status_code == 200:
                return True, latency, f"HTTP {resp.status_code} - {resp.text[:100]}"
            else:
                return False, latency, f"HTTP {resp.status_code} - {resp.text[:200]}"
        except requests.exceptions.Timeout:
            return False, self.timeout * 1000, f"Timeout after {self.timeout}s"
        except requests.exceptions.ConnectionError as e:
            return False, 0, f"Connection error: {e}"
        except Exception as e:
            return False, 0, f"Error: {type(e).__name__}: {e}"

    def check_health(self) -> dict:
        """Check both health and ready endpoints."""
        results = {}
        
        # Health check
        success, latency, details = self.ping(self.health_endpoint)
        results["health"] = {"success": success, "latency_ms": round(latency, 2), "details": details}
        
        # Ready check
        success, latency, details = self.ping(self.ready_endpoint)
        results["ready"] = {"success": success, "latency_ms": round(latency, 2), "details": details}
        
        results["timestamp"] = datetime.now().isoformat()
        results["overall"] = results["health"]["success"] and results["ready"]["success"]
        return results

    def log_result(self, result: dict):
        """Log the health check result."""
        ts = result["timestamp"]
        overall = "✅ HEALTHY" if result["overall"] else "❌ UNHEALTHY"
        health = result["health"]
        ready = result["ready"]
        
        logger.info(
            f"{ts} | {overall} | "
            f"healthz: {'✅' if health['success'] else '❌'} ({health['latency_ms']:.0f}ms) | "
            f"readyz: {'✅' if ready['success'] else '❌'} ({ready['latency_ms']:.0f}ms)"
        )
        
        if not health["success"]:
            logger.warning(f"  healthz failed: {health['details']}")
        if not ready["success"]:
            logger.warning(f"  readyz failed: {ready['details']}")

    def run_once(self) -> bool:
        """Run a single health check. Returns True if healthy."""
        result = self.check_health()
        self.log_result(result)
        return result["overall"]

    def run_forever(self):
        """Run health checks every interval until stopped."""
        self.running = True
        logger.info(f"🚀 Health tracker started - pinging {self.backend_url} every {self.interval//60} minutes")
        
        # Run immediately on start
        self.run_once()
        
        while self.running:
            time.sleep(self.interval)
            if self.running:  # Check again after sleep
                self.run_once()

    def stop(self):
        """Stop the health tracker."""
        self.running = False
        logger.info("🛑 Health tracker stopped")


def main():
    # Configuration from environment
    backend_url = os.getenv("BACKEND_URL", "https://aegis-backend-zox5.onrender.com")
    interval = int(os.getenv("PING_INTERVAL_SECONDS", "600"))  # 10 minutes
    timeout = int(os.getenv("TIMEOUT_SECONDS", "30"))
    
    logger.info(f"Backend URL: {backend_url}")
    logger.info(f"Ping interval: {interval}s ({interval//60} minutes)")
    
    # Handle shutdown signals
    tracker = HealthTracker(backend_url, interval, timeout)
    
    def signal_handler(signum, frame):
        logger.info(f"Received signal {signum}, shutting down...")
        tracker.stop()
        sys.exit(0)
    
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    
    # Run forever
    try:
        tracker.run_forever()
    except KeyboardInterrupt:
        tracker.stop()
    except Exception as e:
        logger.error(f"Fatal error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()