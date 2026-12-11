import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { api, clearCsrf } from "@/lib/api"

describe("Phase 1 browser cookie + CSRF client config", () => {
  beforeEach(() => {
    clearCsrf()
    localStorage.clear()
    sessionStorage.clear()
    Object.defineProperty(document, "cookie", {
      writable: true,
      value: "",
    })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it("uses credentials: 'include' and does not persist JWTs in localStorage", async () => {
    const fetchSpy = vi.fn(async () =>
      new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      })
    )
    vi.stubGlobal("fetch", fetchSpy)

    await api.get("/auth/me", { quiet: true, noRedirect: true })

    expect(fetchSpy).toHaveBeenCalledTimes(1)
    const [, init] = fetchSpy.mock.calls[0] as unknown as [string, RequestInit]
    expect(init.credentials).toBe("include")
    expect(localStorage.getItem("aegis_access_token")).toBeNull()
    expect(localStorage.getItem("aegis_refresh_token")).toBeNull()
  })

  it("attaches X-CSRF-Token from cookie on mutating requests", async () => {
    Object.defineProperty(document, "cookie", {
      writable: true,
      value: "aegis_csrf_token=csrf-secret-xyz; other=1",
    })

    const fetchSpy = vi.fn(async () =>
      new Response(JSON.stringify({ ticket: "t1", expires_in: 30 }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      })
    )
    vi.stubGlobal("fetch", fetchSpy)

    await api.post("/auth/ws-ticket", { scope: "workspace", resource_id: "ws-1" }, { quiet: true, noRedirect: true })

    expect(fetchSpy).toHaveBeenCalledTimes(1)
    const [, init] = fetchSpy.mock.calls[0] as unknown as [string, RequestInit]
    const headers = init.headers as Record<string, string>
    expect(headers["X-CSRF-Token"]).toBe("csrf-secret-xyz")
    expect(init.credentials).toBe("include")
  })

  it("performs single-flight cookie refresh on 401 and retries", async () => {
    Object.defineProperty(document, "cookie", {
      writable: true,
      value: "aegis_csrf_token=csrf-123",
    })

    const calls: string[] = []
    const fetchSpy = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      calls.push(url)
      if (url.endsWith("/auth/refresh")) {
        return new Response(JSON.stringify({ token_type: "cookie" }), {
          status: 200,
          headers: { "Content-Type": "application/json", "X-CSRF-Token": "csrf-456" },
        })
      }
      if (calls.filter((u) => u.endsWith("/projects")).length === 1) {
        return new Response(JSON.stringify({ detail: "Expired" }), {
          status: 401,
          headers: { "Content-Type": "application/json" },
        })
      }
      return new Response(JSON.stringify([]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      })
    })
    vi.stubGlobal("fetch", fetchSpy)

    const result = await api.get<unknown[]>("/projects", { quiet: true, noRedirect: true })
    expect(result).toEqual([])
    expect(calls.filter((u) => u.endsWith("/auth/refresh"))).toHaveLength(1)
    expect(calls.filter((u) => u.endsWith("/projects"))).toHaveLength(2)
  })
})
