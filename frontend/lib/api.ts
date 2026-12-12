/**
 * HTTP client for the Aegis backend.
 *
 * Ported from the old frontend's axios client, keeping its security behaviour:
 * - HttpOnly session cookies (credentials: "include"), never tokens in storage
 * - CSRF: the token from the readable `aegis_csrf_token` cookie or the
 *   `X-CSRF-Token` response header is sent on every mutating request
 * - one shared ("single-flight") refresh when a request comes back 401, so
 *   parallel requests and WebSocket 4401 closes don't race each other
 */

import { toast } from "@/components/ui/toast"

export const API_BASE_URL = (
  process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000/api"
).replace(/\/$/, "")

const CSRF_COOKIE = "aegis_csrf_token"
const CSRF_STORAGE_KEY = "aegis_csrf_token"
const TIMEOUT_MS = 15_000
const MUTATING = new Set(["POST", "PUT", "PATCH", "DELETE"])
/** A 401 from these means a wrong password or code, not an expired session. */
const NO_REFRESH = [
  "/auth/login",
  "/auth/register",
  "/auth/refresh",
  "/auth/logout",
  "/auth/mfa/challenge",
  "/auth/mfa/disable",
]

let memoryCsrf: string | null = null

function readCookie(name: string): string | null {
  if (typeof document === "undefined") return null
  const prefix = `${name}=`
  for (const part of document.cookie.split(";")) {
    const trimmed = part.trim()
    if (trimmed.startsWith(prefix)) {
      const raw = trimmed.slice(prefix.length)
      try {
        return decodeURIComponent(raw)
      } catch {
        return raw
      }
    }
  }
  return null
}

function getCsrfToken(): string | null {
  const fromCookie = readCookie(CSRF_COOKIE)
  if (fromCookie) {
    memoryCsrf = fromCookie
    return fromCookie
  }
  if (memoryCsrf) return memoryCsrf
  if (typeof window !== "undefined") {
    try {
      const stored = window.sessionStorage.getItem(CSRF_STORAGE_KEY)
      if (stored) {
        memoryCsrf = stored
        return stored
      }
    } catch {
      // storage can be blocked; the cookie path still works
    }
  }
  return null
}

function captureCsrf(headers: Headers) {
  const value = headers.get("x-csrf-token")?.trim()
  if (!value) return
  memoryCsrf = value
  try {
    window.sessionStorage.setItem(CSRF_STORAGE_KEY, value)
  } catch {
    // ignore storage errors
  }
}

export function clearCsrf() {
  memoryCsrf = null
  try {
    window.sessionStorage.removeItem(CSRF_STORAGE_KEY)
  } catch {
    // ignore storage errors
  }
}

/** An HTTP error from the backend, with its FastAPI `detail` when present. */
export class ApiError extends Error {
  status: number
  detail: unknown

  constructor(status: number, message: string, detail?: unknown) {
    super(message)
    this.name = "ApiError"
    this.status = status
    this.detail = detail
  }
}

function messageFrom(status: number, body: unknown): string {
  if (body && typeof body === "object") {
    const b = body as { detail?: unknown; message?: unknown }
    if (typeof b.detail === "string") return b.detail
    if (typeof b.message === "string") return b.message
    if (Array.isArray(b.detail) && b.detail[0]?.msg) return String(b.detail[0].msg)
  }
  if (status === 0) return "Can't reach the Aegis server."
  return `Request failed (${status}).`
}

let refreshInFlight: Promise<boolean> | null = null

/** Refresh the session cookies once, shared by every caller that hit a 401. */
export function refreshAccessToken(): Promise<boolean> {
  if (typeof window === "undefined") return Promise.resolve(false)
  if (refreshInFlight) return refreshInFlight
  refreshInFlight = (async () => {
    try {
      // Small delay to let login response cookies settle before refresh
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

type Query = Record<string, string | number | boolean | null | undefined>

export interface RequestOptions {
  query?: Query
  body?: unknown
  headers?: Record<string, string>
  /** Don't toast on server or network errors; the caller shows them. */
  quiet?: boolean
  /** Don't send the browser to /login when the session can't be refreshed. */
  noRedirect?: boolean
  signal?: AbortSignal
}

function buildUrl(path: string, query?: Query) {
  const url = new URL(`${API_BASE_URL}${path.startsWith("/") ? path : `/${path}`}`)
  if (query) {
    for (const [k, v] of Object.entries(query)) {
      if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, String(v))
    }
  }
  return url.toString()
}

let redirecting = false

/** Pages that work signed out; a failed refresh never redirects from them. */
export const PUBLIC_PATHS = [
  "/login",
  "/register",
  "/forgot-password",
  "/reset-password",
  "/verify-email",
]

function sendToLogin() {
  if (typeof window === "undefined" || redirecting) return
  const path = window.location.pathname
  if (path === "/" || PUBLIC_PATHS.some((p) => path.startsWith(p))) return
  redirecting = true
  const next = encodeURIComponent(path + window.location.search)
  window.location.href = `/login?next=${next}`
}

async function request<T>(
  method: string,
  path: string,
  opts: RequestOptions = {},
  retried = false
): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json", ...opts.headers }
  if (opts.body !== undefined) headers["Content-Type"] = "application/json"
  if (MUTATING.has(method)) {
    const csrf = getCsrfToken()
    if (csrf) headers["X-CSRF-Token"] = csrf
  }

  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), TIMEOUT_MS)
  opts.signal?.addEventListener("abort", () => controller.abort(), { once: true })

  let res: Response
  try {
    res = await fetch(buildUrl(path, opts.query), {
      method,
      credentials: "include",
      headers,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      signal: controller.signal,
    })
  } catch (err) {
    clearTimeout(timer)
    if (opts.signal?.aborted) throw err
    if (!opts.quiet) {
      toast.add({
        type: "error",
        title: "Can't reach the Aegis server",
        description: "Check that the backend is running, then try again.",
      })
    }
    throw new ApiError(0, messageFrom(0, null))
  }
  clearTimeout(timer)

  captureCsrf(res.headers)
  if (path.includes("/auth/logout")) clearCsrf()

  if (res.status === 401 && !retried && !NO_REFRESH.some((p) => path.includes(p))) {
    if (await refreshAccessToken()) return request<T>(method, path, opts, true)
    if (!opts.noRedirect) sendToLogin()
  }

  const text = await res.text()
  let body: unknown = null
  if (text) {
    try {
      body = JSON.parse(text)
    } catch {
      body = text
    }
  }

  if (!res.ok) {
    const message = messageFrom(res.status, body)
    if (res.status >= 500 && !opts.quiet) {
      toast.add({ type: "error", title: "The server hit an error", description: message })
    }
    throw new ApiError(res.status, message, body)
  }
  return body as T
}

export const api = {
  get: <T>(path: string, opts?: RequestOptions) => request<T>("GET", path, opts),
  post: <T>(path: string, body?: unknown, opts?: RequestOptions) =>
    request<T>("POST", path, { ...opts, body }),
  put: <T>(path: string, body?: unknown, opts?: RequestOptions) =>
    request<T>("PUT", path, { ...opts, body }),
  delete: <T>(path: string, opts?: RequestOptions) => request<T>("DELETE", path, opts),
}

/** Human-readable message for any thrown value. */
export function errorMessage(err: unknown, fallback = "Something went wrong."): string {
  if (err instanceof ApiError) return err.message
  if (err instanceof Error && err.message) return err.message
  return fallback
}
