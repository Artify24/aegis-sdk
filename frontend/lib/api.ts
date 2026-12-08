import axios from "axios";
import { toast } from "sonner";

const API_BASE_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000/api";
const MUTATING_METHODS = new Set(["post", "put", "patch", "delete"]);
const CSRF_STORAGE_KEY = "aegis_csrf_token";
let memoryCsrfToken: string | null = null;

function readCookie(name: string): string | null {
  if (typeof document === "undefined") return null;
  const prefix = `${name}=`;
  for (const part of document.cookie.split(";")) {
    const trimmed = part.trim();
    if (trimmed.startsWith(prefix)) {
      try {
        return decodeURIComponent(trimmed.slice(prefix.length));
      } catch {
        return trimmed.slice(prefix.length);
      }
    }
  }
  return null;
}

function getCsrfToken(): string | null {
  const fromCookie = readCookie("aegis_csrf_token");
  if (fromCookie) {
    memoryCsrfToken = fromCookie;
    return fromCookie;
  }
  if (memoryCsrfToken) return memoryCsrfToken;
  if (typeof window !== "undefined") {
    try {
      const stored = window.sessionStorage.getItem(CSRF_STORAGE_KEY);
      if (stored) {
        memoryCsrfToken = stored;
        return stored;
      }
    } catch {
      // ignore storage errors
    }
  }
  return null;
}

function captureCsrfFromHeaders(headers: unknown): void {
  if (!headers || typeof headers !== "object") return;
  const record = headers as Record<string, unknown>;
  const raw = record["x-csrf-token"] ?? record["X-CSRF-Token"];
  if (typeof raw === "string" && raw.trim()) {
    memoryCsrfToken = raw.trim();
    if (typeof window !== "undefined") {
      try {
        window.sessionStorage.setItem(CSRF_STORAGE_KEY, memoryCsrfToken);
      } catch {
        // ignore storage errors
      }
    }
  }
}

function clearCachedCsrfToken(): void {
  memoryCsrfToken = null;
  if (typeof window !== "undefined") {
    try {
      window.sessionStorage.removeItem(CSRF_STORAGE_KEY);
    } catch {
      // ignore storage errors
    }
  }
}

export const api = axios.create({
  baseURL: API_BASE_URL,
  timeout: 15000,
  withCredentials: true,
  headers: {
    "Content-Type": "application/json",
  },
});

let refreshInFlight: Promise<boolean> | null = null;

/**
 * Refresh the HttpOnly session cookies once using a shared single-flight lock
 * so concurrent 401 HTTP responses and WebSocket 4401 closes do not race.
 */
export async function refreshAccessToken(): Promise<boolean> {
  if (typeof window === "undefined") {
    return false;
  }
  if (refreshInFlight) {
    return refreshInFlight;
  }

  refreshInFlight = (async () => {
    try {
      const csrfToken = getCsrfToken();
      const res = await axios.post(`${API_BASE_URL}/auth/refresh`, null, {
        withCredentials: true,
        headers: {
          "X-Auth-Transport": "cookie",
          ...(csrfToken ? { "X-CSRF-Token": csrfToken } : {}),
        },
      });
      captureCsrfFromHeaders(res.headers);
      return true;
    } catch {
      return false;
    } finally {
      refreshInFlight = null;
    }
  })();

  return refreshInFlight;
}

api.interceptors.request.use(
  (config) => {
    const method = (config.method || "get").toLowerCase();
    if (MUTATING_METHODS.has(method) && config.headers) {
      const csrfToken = getCsrfToken();
      if (csrfToken) {
        config.headers["X-CSRF-Token"] = csrfToken;
      }
    }
    return config;
  },
  (error) => {
    return Promise.reject(error);
  }
);

api.interceptors.response.use(
  (response) => {
    captureCsrfFromHeaders(response.headers);
    if (String(response.config?.url || "").includes("/auth/logout")) {
      clearCachedCsrfToken();
    }
    return response;
  },
  async (error) => {
    const originalRequest = error.config;
    const reqUrl = String(originalRequest?.url || "");
    const skipRefresh =
      reqUrl.includes("/auth/login") ||
      reqUrl.includes("/auth/register") ||
      reqUrl.includes("/auth/refresh") ||
      reqUrl.includes("/auth/logout");

    if (
      error.response?.status === 401 &&
      originalRequest &&
      !originalRequest._retry &&
      !skipRefresh
    ) {
      originalRequest._retry = true;
      if (typeof window !== "undefined") {
        const refreshed = await refreshAccessToken();
        if (refreshed) {
          return api(originalRequest);
        }
        localStorage.removeItem("aegis_user");
        localStorage.removeItem("aegis_workspaces");
        localStorage.removeItem("aegis_active_workspace");
        if (!window.location.pathname.startsWith("/login")) {
          window.location.href = "/login";
        }
      }
    } else if (error.response?.status >= 500) {
      toast.error("Internal Server Error. Please try again later.");
    } else if (error.message === "Network Error") {
      toast.error("Network Error. Please check your connection to the server.");
    }

    return Promise.reject(error);
  }
);
