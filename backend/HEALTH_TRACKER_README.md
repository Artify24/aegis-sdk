# Aegis Backend Health Tracker

Prevents Render free tier from spinning down by pinging the backend every 10 minutes.

## Problem
Render free tier spins down services after **15 minutes of inactivity**. This causes cold starts (~30-60s) on the next request.

## Solution
Run a health tracker that pings `/healthz` and `/readyz` every 10 minutes to keep the service warm.

---

## Option 1: Python Service (Recommended)

### Run directly
```bash
cd backend
export BACKEND_URL=https://your-backend.onrender.com
export PING_INTERVAL_SECONDS=600  # 10 minutes
python health_tracker.py
```

### Run as systemd service (Linux)
```bash
sudo cp health_tracker.service /etc/systemd/system/aegis-health-tracker.service
sudo systemctl daemon-reload
sudo systemctl enable aegis-health-tracker
sudo systemctl start aegis-health-tracker

# Check status
sudo systemctl status aegis-health-tracker
sudo journalctl -u aegis-health-tracker -f
```

---

## Option 2: Cron Job (Simple)

### Install
```bash
# Make executable
chmod +x cron_health_check.sh

# Test it
./cron_health_check.sh

# Add to crontab (every 10 minutes)
crontab -e
# Add this line:
*/10 * * * * /path/to/backend/cron_health_check.sh
```

### View logs
```bash
tail -f /var/log/aegis_health_check.log
```

---

## Option 3: Docker Compose Sidecar

```bash
# Run with health tracker sidecar
docker-compose -f docker-compose.yml -f docker-compose.health.yml up -d
```

This runs the health tracker as a sidecar container that pings the backend service internally.

---

## Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `BACKEND_URL` | `https://aegis-backend-zox5.onrender.com` | Your backend URL |
| `PING_INTERVAL_SECONDS` | `600` | Ping interval (10 min = 600s) |
| `TIMEOUT_SECONDS` | `30` | Request timeout |

---

## Endpoints Checked

| Endpoint | Purpose |
|----------|---------|
| `/healthz` | Basic health check |
| `/readyz` | Readiness check (MongoDB + Redis) |

Both must return `200 OK` for the service to be considered healthy.

---

## Monitoring

The tracker logs to stdout/stderr. Example output:

```
2026-12-12 10:00:00 | 🚀 Health tracker started - pinging https://aegis-backend-zox5.onrender.com every 10 minutes
2026-12-12 10:00:00 | 2026-12-12T10:00:00.123456 | ✅ HEALTHY | healthz: ✅ (45ms) | readyz: ✅ (52ms)
2026-12-12 10:10:00 | 2026-12-12T10:10:00.123456 | ✅ HEALTHY | healthz: ✅ (42ms) | readyz: ✅ (48ms)
2026-12-12 10:20:00 | 2026-12-12T10:20:00.123456 | ❌ UNHEALTHY | healthz: ✅ (40ms) | readyz: ❌ (timeout)
```

---

## Render Deployment

### Option A: Separate Worker Service
Create a separate **Background Worker** on Render:
- Build command: `pip install -r requirements.txt`
- Start command: `python health_tracker.py`
- Environment variables: `BACKEND_URL`, `PING_INTERVAL_SECONDS=600`

### Option B: Cron Job on Render
Use Render's **Cron Job** feature:
- Schedule: `*/10 * * * *`
- Command: `./cron_health_check.sh`

---

## Verification

Check if it's working:
```bash
# Manual test
curl -s https://your-backend.onrender.com/healthz
curl -s https://your-backend.onrender.com/readyz

# Check logs
journalctl -u aegis-health-tracker -f
# or
tail -f /var/log/aegis_health_check.log
```