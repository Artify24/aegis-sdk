"use client";

import React, { createContext, useContext, useState, useEffect } from "react";
import { useRouter, usePathname } from "next/navigation";
import { api } from "@/lib/api";

interface User {
  id: string;
  email: string;
  name: string;
  is_verified?: boolean;
  mfa_enabled?: boolean;
  avatar?: string;
}

export interface Workspace {
  workspace_id: string;
  name: string;
  slug: string;
  plan: string;
  role?: string;
}

interface AuthContextType {
  user: User | null;
  isLoading: boolean;
  workspaces: Workspace[];
  activeWorkspace: Workspace | null;
  setActiveWorkspace: (ws: Workspace) => void;
  login: (user: User) => void;
  logout: () => Promise<void>;
  refreshUser: () => Promise<void>;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

const PUBLIC_AUTH_PREFIXES = [
  "/login",
  "/register",
  "/forgot-password",
  "/reset-password",
  "/verify-email",
];

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [activeWorkspace, setActiveWorkspace] = useState<Workspace | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const router = useRouter();
  const pathname = usePathname();

  useEffect(() => {
    let active = true;
    // Purge legacy localStorage JWT keys if present from pre-cookie builds.
    if (typeof window !== "undefined") {
      localStorage.removeItem("aegis_access_token");
      localStorage.removeItem("aegis_refresh_token");
    }

    const hydrateSession = async () => {
      try {
        const res = await api.get("/auth/me");
        if (!active) return;
        const me = res.data;
        const hydratedUser: User = {
          id: me.user_id || "unknown",
          email: me.email,
          name: me.username,
          is_verified: Boolean(me.is_verified),
          mfa_enabled: Boolean(me.mfa_enabled),
        };
        setUser(hydratedUser);
        localStorage.setItem("aegis_user", JSON.stringify(hydratedUser));
      } catch {
        if (!active) return;
        localStorage.removeItem("aegis_user");
        localStorage.removeItem("aegis_workspaces");
        localStorage.removeItem("aegis_active_workspace");
        setUser(null);
      } finally {
        if (active) {
          setIsLoading(false);
        }
      }
    };

    void hydrateSession();
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!user) return;
    let active = true;
    api
      .get("/workspaces")
      .then((res) => {
        if (!active) return;
        const data = res.data || [];
        setWorkspaces(data);
        localStorage.setItem("aegis_workspaces", JSON.stringify(data));

        if (data.length > 0) {
          setActiveWorkspace((prev) => {
            const freshMatch = prev
              ? data.find((w: Workspace) => w.workspace_id === prev.workspace_id)
              : undefined;
            if (!freshMatch && typeof window !== "undefined") {
              try {
                const storedActive = localStorage.getItem("aegis_active_workspace");
                if (storedActive) {
                  const parsed = JSON.parse(storedActive) as Workspace;
                  const fromStorage = data.find(
                    (w: Workspace) => w.workspace_id === parsed.workspace_id
                  );
                  if (fromStorage) {
                    localStorage.setItem("aegis_active_workspace", JSON.stringify(fromStorage));
                    return fromStorage;
                  }
                }
              } catch {
                // ignore invalid localStorage cache
              }
            }
            const selected = freshMatch || data[0];
            localStorage.setItem("aegis_active_workspace", JSON.stringify(selected));
            return selected;
          });
        }
      })
      .catch((err) => {
        console.error("Failed to fetch workspaces", err);
      });
    return () => {
      active = false;
    };
  }, [user]);

  const handleSetActiveWorkspace = (ws: Workspace) => {
    setActiveWorkspace(ws);
    localStorage.setItem("aegis_active_workspace", JSON.stringify(ws));
  };

  const login = (nextUser: User) => {
    localStorage.setItem("aegis_user", JSON.stringify(nextUser));
    setUser(nextUser);
  };

  const refreshUser = async () => {
    try {
      const res = await api.get("/auth/me");
      const me = res.data;
      const hydratedUser: User = {
        id: me.user_id || "unknown",
        email: me.email,
        name: me.username,
        is_verified: Boolean(me.is_verified),
        mfa_enabled: Boolean(me.mfa_enabled),
      };
      setUser(hydratedUser);
      localStorage.setItem("aegis_user", JSON.stringify(hydratedUser));
    } catch {
      // ignore transient refresh failure
    }
  };

  const logout = async () => {
    try {
      await api.post("/auth/logout");
    } catch {
      // always clear local session state even if network call fails
    }
    localStorage.removeItem("aegis_access_token");
    localStorage.removeItem("aegis_refresh_token");
    localStorage.removeItem("aegis_user");
    localStorage.removeItem("aegis_workspaces");
    localStorage.removeItem("aegis_active_workspace");
    setUser(null);
    setWorkspaces([]);
    setActiveWorkspace(null);
    router.push("/login");
  };

  useEffect(() => {
    if (!isLoading) {
      const isAuthRoute = PUBLIC_AUTH_PREFIXES.some((prefix) =>
        pathname?.startsWith(prefix)
      );
      const isProtectedRoute = pathname?.startsWith("/dashboard");

      if (isProtectedRoute && !user) {
        router.push("/login");
      } else if (isAuthRoute && user) {
        router.push("/dashboard");
      }
    }
  }, [user, isLoading, pathname, router]);

  return (
    <AuthContext.Provider
      value={{
        user,
        isLoading,
        workspaces,
        activeWorkspace,
        setActiveWorkspace: handleSetActiveWorkspace,
        login,
        logout,
        refreshUser,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (context === undefined) {
    throw new Error("useAuth must be used within an AuthProvider");
  }
  return context;
}
