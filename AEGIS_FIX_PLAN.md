# Aegis Complete Fix Plan

**Status:** 🟡 In Progress  
**Last Updated:** 2026-12-12  
**Target:** Production-ready, zero-workaround deployment

---

## 📋 Executive Summary

Aegis is a sophisticated multi-layer AI security SDK with backend dashboard. Current deployment on **Vercel (serverless)** causes fundamental incompatibilities:

| Problem | Root Cause | Fix |
|---------|------------|-----|
| Frontend disconnects, cold starts | Vercel serverless = no persistent connections | Move backend to **Render** (persistent) |
| Login pauses → error → works | Token refresh race + cross-origin cookies | Fix cookie config + add refresh delay |
| Dashboard server errors, no data | MongoDB connection failures in serverless | Render + connection pooling |
| SDK reports not in MongoDB/frontend | `/api/sdk/executions` fails on Vercel | Render backend accepts SDK telemetry |
| High latency (2-5s) | Cold starts + no Redis + no pooling | Render + Redis caching |
| No live updates | Vercel doesn't support WebSockets | Render native WebSockets |
| Background jobs dead | Vercel kills long-running tasks | Render Background Worker |

**Solution:** Migrate backend to **Render** (fixes 7/10 issues), then apply targeted fixes for remaining 3.

---

## 🎯 Issue Inventory

| # | Area | Symptom | Severity | Root Cause |
|---|------|---------|----------|------------|
| 1 | Backend | Disconnects, cold starts | 🔴 Critical | Vercel serverless |
| 2 | Auth | Login pause → error → success | 🔴 Critical | Refresh race + cookies |
| 3 | Dashboard | Server errors, empty data | 🔴 Critical | MongoDB failures on Vercel |
| 4 | SDK→Backend | Reports not stored | 🔴 Critical | Vercel ingestion fails |
| 5 | Latency | 2-5s responses | 🟠 High | Cold starts, no Redis |
| 6 | WebSocket | No live updates | 🟠 High | Vercel no WS support |
| 7 | Background | Approval sweeper dead | 🟠 High | Vercel kills tasks |
| 8 | Cookies | CSRF/session issues | 🟡 Medium | Cross-origin config |
| 9 | Polling | 4s fallback overload | 🟡 Medium | WS disabled |
| 10 | SDK Wrapper | `protect()` breaks decorators | 🟢 Low | 2.1.0 breaking change |

---

## 🚀 Phase 1: Infrastructure — Backend to Render (Day 1, ~20 min)

### 1.1 Create `backend/render.yaml`

```yaml
# backend/render.yaml
services:
  - type: web
    name: aegis-backend
    runtime: docker
    dockerfilePath: ./Dockerfile
    rootDir: backend
    envVars:
      - key: ENVIRONMENT
        value: production
      - key: MONGODB_URL
        fromDatabase:
          name: aegis-mongo
          property: connectionString
      - key: REDIS_URL
        fromService:
          type: redis
          name: aegis-redis
          property: connectionString
      - key: JWT_SECRET
        generateValue: true
      - key: FRONTEND_URL
        value: https://your-frontend.vercel.app
      - key: COOKIE_SECURE
        value: "true"
      - key: COOKIE_SAMESITE
        value: "none"
      - key: CORS_ORIGINS
        value: '["https://your-frontend.vercel.app"]'
      - key: WEB_CONCURRENCY
        value: "2"

  - type: worker
    name: aegis-sweeper
    runtime: docker
    dockerfilePath: ./Dockerfile
    rootDir: backend
    startCommand: python -m app.services.approval_sweeper
    envVars:
      - key: MONGODB_URL
        fromDatabase:
          name: aegis-mongo
          property: connectionString
      - key: REDIS_URL
        fromService:
          type: redis
          name: aegis-redis
          property: connectionString
      - key: ENVIRONMENT
        value: production
      - key: JWT_SECRET
        generateValue: true

  - type: redis
    name: aegis-redis
    plan: starter

databases:
  - name: aegis-mongo
    databaseName: aegis_cloud
    plan: starter
```

### 1.2 Create `backend/app/services/approval_sweeper.py`

```python
# backend/app/services/approval_sweeper.py
"""Standalone approval expiry sweeper for Render Background Worker."""
import asyncio
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from app.database import connect_to_mongo, get_database
from app.services.redis_service import init_redis_pool, acquire_leader_lease, release_leader_lease
from app.services.approval_service import expire_stale_approvals
from app.config import settings

async def main():
    await init_redis_pool()
    connect_to_mongo()
    
    interval = float(getattr(settings, "APPROVAL_SWEEPER_INTERVAL_SECONDS", 10.0))
    owner_id = f"sweeper-{uuid.uuid4().hex[:10]}"
    lock_name = "aegis:sweeper:approval_expiry"
    lease_ttl = max(15, int(interval * 3))
    
    print(f"[Sweeper] Starting with interval={interval}s, owner={owner_id}")
    
    while True:
        await asyncio.sleep(interval)
        try:
            db = get_database()
            is_leader = await acquire_leader_lease(lock_name, owner_id, ttl_seconds=lease_ttl, db=db)
            if not is_leader:
                continue
            await expire_stale_approvals(db)
            print(f"[Sweeper] Expired stale approvals")
        except Exception as e:
            print(f"[Sweeper] Error: {e}")

if __name__ == "__main__":
    asyncio.run(main())
```

### 1.3 Deploy Steps

```bash
# 1. Commit files
git add backend/render.yaml backend/app/services/approval_sweeper.py
git commit -m "Add Render deployment config + sweeper worker"
git push

# 2. In Render Dashboard:
#    New → Blueprint → Connect GitHub repo → Select render.yaml
#    Render creates: Web Service, Background Worker, Redis, MongoDB

# 3. Wait 5-10 min for deploy

# 4. Verify
curl https://aegis-backend.onrender.com/healthz
curl https://aegis-backend.onrender.com/readyz
# Expected: {"status":"ready","checks":{"mongodb":"ok","redis":"ok"}}
```

### 1.4 Update Frontend API URL

**Vercel Dashboard → Frontend Project → Settings → Environment Variables:**
```env
NEXT_PUBLIC_API_URL=https://aegis-backend.onrender.com/api
```

---

## 🔐 Phase 2: Auth & Cookie Fixes (Day 1, 30 min)

### 2.1 Fix Cookie Domain Handling

**File:** `backend/app/config.py` (lines 55-66)

**Current:** `COOKIE_DOMAIN` in `optional_none_if_empty` → empty string becomes `None`  
**Fix:** Remove `COOKIE_DOMAIN` from that set

```python
# Line 55-66: Change this block
optional_none_if_empty = {
    "REDIS_URL",
    "APPROVAL_RECEIPT_PRIVATE_KEY",
    "APPROVAL_RECEIPT_KEY_ID",
    "COOKIE_SECURE",
    # REMOVE "COOKIE_DOMAIN" from here
    "ALLOW_WS_QUERY_TOKEN",
    "SMTP_HOST",
    "SMTP_USER",
    "SMTP_PASSWORD",
    "AEGIS_DATA_ENCRYPTION_KEY",
}
```

### 2.2 Fix Token Refresh Race

**File:** `frontend/lib/api.ts` (lines 119-143)

```typescript
export function refreshAccessToken(): Promise<boolean> {
  if (typeof window === "undefined") return Promise.resolve(false)
  if (refreshInFlight) return refreshInFlight
  refreshInFlight = (async () => {
    try {
      // ADD: Small delay to let login response cookies settle
      await new Promise(r => setTimeout(r, 100))
      
      const csrf = getCsrfToken()
      const res = await fetch(`${API_BASE_URL}/auth/refresh`, {
        method: "POST",
        credentials: "include",
        headers: {
          "X-Auth-Transport": "cookie",
          ...(csrf ? { "X-CSRF-Token": csrf } : {}),
        },
      })
      if (!res.ok) return false
      captureCsrf(res.headers)
      return true
    } catch {
      return false
    } finally {
      refreshInFlight = null
    }
  })()
  return refreshInFlight
}
```

---

## 📡 Phase 3: SDK → Backend Telemetry (Day 2, 1-2 hrs)

### 3.1 SDK Configuration

```python
# In your agent code
from aegis import AegisBootstrap

aegis = AegisBootstrap.init(
    policy_file="policies.yaml",
    api_key="your-project-key-from-render-dashboard",
    backend_url="https://aegis-backend.onrender.com",
    data_mode="metadata_only"
)

# Or full Aegis SDK
agent = (
    Aegis(name="my-agent")
    .with_provider(GroqProvider(...))
    .with_tools([...])
    .with_cloud(
        api_key="your-project-key",
        backend_url="https://aegis-backend.onrender.com"
    )
)
```

### 3.2 Test Ingestion Endpoint

```bash
curl -X POST https://aegis-backend.onrender.com/api/sdk/executions \
  -H "Authorization: Bearer your-project-key" \
  -H "Content-Type: application/json" \
  -d '{
    "context": {"project_id": "test-proj", "execution_id": "test-123"},
    "status": "SUCCESS",
    "summary": {"outcome": "ALLOWED"}
  }'
```

### 3.3 Verify in Dashboard

- `/dashboard/requests` → shows test execution
- `/dashboard` overview → KPIs update

---

## ⚡ Phase 4: Performance & Latency (Day 2, 1 hr)

### 4.1 Redis Caching for Analytics

**File:** `backend/app/routers/analytics.py`

```python
from app.services.redis_service import get_redis_client
import json

@router.get("/kpis")
async def get_kpis(workspace_id: str, user: dict = Depends(get_current_user)):
    db = get_database()
    await verify_workspace_access(workspace_id, user)
    
    # Try cache first
    redis = await get_redis_client()
    cache_key = f"kpis:{workspace_id}"
    if redis:
        cached = await redis.get(cache_key)
        if cached:
            return json.loads(cached)
    
    # ... existing aggregation pipeline ...
    
    # Cache for 30 seconds
    if redis:
        await redis.setex(cache_key, 30, json.dumps(result))
    return result
```

### 4.2 Reduce Frontend Polling

**File:** `frontend/lib/queries.ts` (line 463)

```typescript
const q = useExecutions(
  { projectId, outcome, risk, search, page, limit: LIMIT },
  { refetchInterval: live.status === "live" ? false : 10_000 }  // 10s not 4s
)
```

---

## 🔌 Phase 5: WebSocket & Live Updates (Day 2, 30 min)

**Automatic on Render** — `validate_deployment_environment()` in `backend/app/main.py` returns `False` on Render → WebSockets enabled.

Frontend hook `use-live-executions.ts` already handles WS + polling fallback.

---

## 🛠 Phase 6: SDK Wrapper Compatibility (Day 3, 1 hr)

### 6.1 Add Legacy Decorator Support

**File:** `aegis/packages/aegis.py` (lines 1519-1547)

```python
def protect(
    agent: Any = None,
    mode: str | None = None,
    policy: Any = None,
    verbose: bool | None = None,
    **_kwargs: Any,
) -> _ProtectedAegisProxy:
    # Support legacy decorator usage
    if callable(agent) and not isinstance(agent, Aegis):
        legacy_agent = Aegis(name="legacy").with_provider(...).with_tools(...)
        if policy:
            legacy_agent.with_policy(policy)
        if mode:
            legacy_agent.with_mode(mode)
        if verbose:
            legacy_agent.with_verbose(verbose)
        return _ProtectedAegisProxy(legacy_agent)
    
    # Existing Aegis instance logic...
```

### 6.2 String Provider Factory

**File:** `aegis/packages/aegis.py` — Add to `Aegis` class

```python
def with_provider(self, provider: LLMProvider | str) -> Self:
    if isinstance(provider, str):
        provider = self._create_provider_from_string(provider)
    self._assert_state(AegisState.CREATED, "with_provider")
    self._provider = provider
    return self

def _create_provider_from_string(self, provider_str: str) -> LLMProvider:
    provider_map = {
        "gpt-4o": lambda: OpenAIProvider(model_id="gpt-4o"),
        "gpt-4o-mini": lambda: OpenAIProvider(model_id="gpt-4o-mini"),
        "claude-3-5-sonnet": lambda: AnthropicProvider(model_id="claude-3-5-sonnet-20241022"),
        "gemini-2.0-flash": lambda: GeminiProvider(model_id="gemini-2.0-flash-exp"),
        "groq-qwen": lambda: GroqProvider(model_id="qwen/qwen3.6-27b"),
        "ollama-llama3": lambda: OllamaProvider(model_id="llama3"),
        "nvidia-llama": lambda: NVIDIAProvider(model_id="meta/llama-3.3-70b-instruct"),
    }
    key = provider_str.lower().strip()
    if key not in provider_map:
        raise ValueError(f"Unknown provider: {provider_str}. Available: {list(provider_map.keys())}")
    return provider_map[key]()
```

---

## 📋 Phase 7: Policy Presets & DX (Day 3, 1 hr)

### 7.1 Add Built-in Presets

**File:** `aegis/packages/policy/nl_policy.py`

```python
POLICY_PRESETS = {
    "finance-strict": [
        "Block all financial transfers over $1000 without explicit approval",
        "Require 2FA for any database write operations",
        "Deny external API calls with financial data",
        "Log all payment-related tool calls for audit",
    ],
    "pii-protection": [
        "Block any tool call containing SSN, credit card, or API key patterns",
        "Redact PII from all LLM outputs before returning to user",
        "Deny memory storage of personally identifiable information",
        "Require approval for email sending with personal data",
    ],
    "code-execution-safe": [
        "Only allow listed safe commands: ls, cat, grep, python -c (no imports)",
        "Block shell commands with rm, sudo, chmod, curl, wget",
        "Require approval for file writes outside /tmp",
        "Deny network access from code execution tools",
    ],
    "healthcare-hipaa": [
        "Block any PHI leaving the system without encryption",
        "Require audit log for all patient data access",
        "Deny memory storage of medical record numbers",
        "Require approval for external API calls with health data",
    ],
}
```

### 7.2 Usage

```python
agent = (
    Aegis(name="finance-bot")
    .with_provider("gpt-4o")
    .with_tools([transfer, balance, search])
    .with_policy("finance-strict")  # One-liner preset
)
```

---

## ✅ Phase 8: Verification Checklist (Day 3, 30 min)

```bash
# 1. Backend health
curl https://aegis-backend.onrender.com/healthz
curl https://aegis-backend.onrender.com/readyz

# 2. Auth flow
# - Login → works without pause/error
# - Dashboard loads → no server errors
# - WebSocket connects → live updates work

# 3. SDK ingestion
python -c "
from aegis import AegisBootstrap
import asyncio

aegis = AegisBootstrap.init(api_key='...', backend_url='https://aegis-backend.onrender.com')
wrapped = aegis.wrap_llm(MockLLM(), tools=[MockTool()])
asyncio.run(wrapped.ainvoke('test'))
"
# Check dashboard → execution appears

# 4. Latency targets
# - Dashboard loads < 500ms
# - API calls < 200ms (p95)
# - No cold starts

# 5. WebSocket test
# - Open dashboard in 2 tabs
# - Trigger execution in one → appears instantly in other
```

---

## 📅 Timeline Summary

| Day | Phase | Duration | Issues Fixed |
|-----|-------|----------|--------------|
| **Day 1** | 1. Render Migration | ~20 min | #1,3,4,5,6,7 |
| **Day 1** | 2. Auth/Cookie Fixes | 30 min | #2, #8 |
| **Day 2** | 3. SDK Telemetry | 1-2 hrs | #4 |
| **Day 2** | 4. Performance | 1 hr | #5, #9 |
| **Day 2** | 5. WebSocket | 30 min | #6 |
| **Day 3** | 6. SDK Wrapper Compat | 1 hr | #10 |
| **Day 3** | 7. Policy Presets | 1 hr | DX |
| **Day 3** | 8. Verification | 30 min | All |

**Total: ~8-10 hours over 3 days**

---

## 🎯 Render vs Railway Comparison

| Feature | Render | Railway |
|---------|--------|---------|
| **WebSockets** | ✅ Native | ✅ Native |
| **Background Workers** | ✅ Separate service | ✅ Same service |
| **Redis** | ✅ Managed | ✅ Managed |
| **MongoDB** | ✅ Managed | ✅ Managed |
| **Config** | `render.yaml` (declarative) | Dashboard + env vars |
| **Cost (starter)** | $7/mo each service | ~$5-10/mo each |
| **Custom Domains** | ✅ Free | ✅ Free |

**Decision: Render** — `render.yaml` enables reproducible, GitOps-style deployment.

---

## 📝 Notes & Gotchas

1. **MongoDB Atlas Alternative** — If Render's managed MongoDB has limitations, use Atlas:
   ```env
   MONGODB_URL=mongodb+srv://user:pass@cluster.mongodb.net/aegis_cloud?tls=true
   ```

2. **Cookie Domain** — For production with custom domain:
   ```env
   COOKIE_DOMAIN=.yourdomain.com
   ```

3. **Render Static IPs** — Not included in starter. If needed for IP allowlists, upgrade plan.

4. **SDK Project Key** — Create in Aegis Dashboard → Projects → API Keys → copy to `AEGIS_KEY`

5. **CORS Origins** — Must match frontend URL exactly (no wildcards in production)

---

## 🔗 Related Files

| File | Purpose |
|------|---------|
| `backend/render.yaml` | Render infrastructure as code |
| `backend/app/services/approval_sweeper.py` | Background worker entry point |
| `backend/app/config.py` | Cookie domain fix |
| `frontend/lib/api.ts` | Token refresh delay |
| `backend/app/routers/analytics.py` | Redis caching |
| `aegis/packages/aegis.py` | Wrapper compat + string providers |
| `aegis/packages/policy/nl_policy.py` | Policy presets |

---

**Next Action:** Start with Phase 1 — create `render.yaml` and `approval_sweeper.py`, push to GitHub, deploy on Render.