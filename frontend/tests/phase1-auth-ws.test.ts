import { describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";

describe("Phase 1 browser cookie + CSRF client config", () => {
  it("enables withCredentials and does not persist JWTs in localStorage", () => {
    expect(api.defaults.withCredentials).toBe(true);
    expect(localStorage.getItem("aegis_access_token")).toBeNull();
    expect(localStorage.getItem("aegis_refresh_token")).toBeNull();
  });

  it("attaches X-CSRF-Token from cookie on mutating requests", async () => {
    Object.defineProperty(document, "cookie", {
      writable: true,
      value: "aegis_csrf_token=csrf-secret-xyz; other=1",
    });

    const adapterSpy = vi.fn(async (config) => ({
      data: { ok: true },
      status: 200,
      statusText: "OK",
      headers: {},
      config,
    }));

    await api.post("/auth/ws-ticket", { scope: "workspace", resource_id: "ws-1" }, {
      adapter: adapterSpy,
    });

    expect(adapterSpy).toHaveBeenCalledTimes(1);
    const sentConfig = adapterSpy.mock.calls[0][0];
    expect(sentConfig.headers["X-CSRF-Token"]).toBe("csrf-secret-xyz");
  });
});
