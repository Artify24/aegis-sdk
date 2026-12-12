#!/bin/bash
# Cron job to ping Aegis backend every 10 minutes
# Add to crontab: */10 * * * * /path/to/cron_health_check.sh

BACKEND_URL="${BACKEND_URL:-https://aegis-backend-zox5.onrender.com}"
TIMEOUT="${TIMEOUT:-30}"
LOG_FILE="/var/log/aegis_health_check.log"

# Function to log with timestamp
log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" >> "$LOG_FILE"
}

# Ping healthz
health_response=$(curl -s -w "%{http_code}" -o /tmp/health_body --max-time "$TIMEOUT" "$BACKEND_URL/healthz" 2>/dev/null)
health_code="${health_response: -3}"
health_body=$(cat /tmp/health_body 2>/dev/null)

# Ping readyz
ready_response=$(curl -s -w "%{http_code}" -o /tmp/ready_body --max-time "$TIMEOUT" "$BACKEND_URL/readyz" 2>/dev/null)
ready_code="${ready_response: -3}"
ready_body=$(cat /tmp/ready_body 2>/dev/null)

# Check results
if [ "$health_code" = "200" ] && [ "$ready_code" = "200" ]; then
    log "✅ HEALTHY | healthz: $health_code | readyz: $ready_code"
else
    log "❌ UNHEALTHY | healthz: $health_code (${health_body:-no response}) | readyz: $ready_code (${ready_body:-no response})"
fi