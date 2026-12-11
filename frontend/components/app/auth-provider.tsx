"use client"

import { createContext, useCallback, useContext, useMemo, useSyncExternalStore } from "react"
import { useQuery, useQueryClient } from "@tanstack/react-query"
import { useRouter } from "next/navigation"

import { ApiError, api, clearCsrf } from "@/lib/api"
import type { User, Workspace } from "@/lib/types"

/* ------------------------------------------------------------------ */
/* Session                                                             */
/* ------------------------------------------------------------------ */

export interface MeResponse {
  user_id: string
  username: string
  email: string
  is_verified?: boolean
  mfa_enabled?: boolean
}

export function mapUser(me: MeResponse): User {
  return {
    id: me.user_id || "unknown",
    email: me.email,
    name: me.username || me.email?.split("@")[0] || "You",
    isVerified: Boolean(me.is_verified),
    mfaEnabled: Boolean(me.mfa_enabled),
  }
}

export const ME_KEY = ["me"] as const
export const WORKSPACES_KEY = ["workspaces"] as const

async function fetchMe(): Promise<User | null> {
  try {
    return mapUser(await api.get<MeResponse>("/auth/me", { quiet: true, noRedirect: true }))
  } catch (err) {
    if (err instanceof ApiError && (err.status === 401 || err.status === 403)) return null
    throw err
  }
}

/* ------------------------------------------------------------------ */
/* Remembered selections (localStorage, shared across tabs)            */
/* ------------------------------------------------------------------ */

const WORKSPACE_STORE_KEY = "aegis_active_workspace"
const PROJECT_STORE_KEY = "aegis_selected_project_id"

const listeners = new Set<() => void>()
function subscribe(listener: () => void) {
  listeners.add(listener)
  const onStorage = (e: StorageEvent) => {
    if (e.key === WORKSPACE_STORE_KEY || e.key === PROJECT_STORE_KEY) listener()
  }
  window.addEventListener("storage", onStorage)
  return () => {
    listeners.delete(listener)
    window.removeEventListener("storage", onStorage)
  }
}

function readStore(key: string): string | null {
  try {
    const raw = window.localStorage.getItem(key)
    if (!raw) return null
    // The old dashboard stored the whole workspace object.
    if (raw.startsWith("{")) return (JSON.parse(raw) as { workspace_id?: string }).workspace_id ?? null
    return raw
  } catch {
    return null
  }
}

function writeStore(key: string, value: string | null) {
  try {
    if (value === null) window.localStorage.removeItem(key)
    else if (key === WORKSPACE_STORE_KEY)
      window.localStorage.setItem(key, JSON.stringify({ workspace_id: value }))
    else window.localStorage.setItem(key, value)
  } catch {
    // storage can be blocked; the selection just won’t persist
  }
  listeners.forEach((l) => l())
}

function useStored(key: string) {
  return useSyncExternalStore(
    subscribe,
    () => readStore(key),
    () => null
  )
}

/* ------------------------------------------------------------------ */
/* Roles                                                               */
/* ------------------------------------------------------------------ */

export type WorkspaceRole = "owner" | "admin" | "approver" | "member" | "viewer"

export interface WorkspacePermissions {
  role: WorkspaceRole
  isOwner: boolean
  isAdmin: boolean
  canDecideApprovals: boolean
  canDecideSecurityOverride: boolean
  canToggleSecurityOverride: boolean
  canEdit: boolean
}

export function computePermissions(raw?: string | null): WorkspacePermissions {
  const norm = String(raw || "member").trim().toLowerCase()
  const role = (["owner", "admin", "approver", "member", "viewer"].includes(norm)
    ? norm
    : "member") as WorkspaceRole
  const isAdmin = role === "owner" || role === "admin"
  return {
    role,
    isOwner: role === "owner",
    isAdmin,
    canDecideApprovals: isAdmin || role === "approver",
    canDecideSecurityOverride: isAdmin,
    canToggleSecurityOverride: isAdmin,
    canEdit: role !== "viewer",
  }
}

export const ROLE_LABEL: Record<WorkspaceRole, string> = {
  owner: "Owner",
  admin: "Admin",
  approver: "Approver",
  member: "Member",
  viewer: "Viewer",
}

/* ------------------------------------------------------------------ */
/* Context                                                             */
/* ------------------------------------------------------------------ */

export type AuthStatus = "loading" | "signed-in" | "signed-out" | "unreachable"

interface AuthContextValue {
  status: AuthStatus
  user: User | null
  workspaces: Workspace[]
  workspace: Workspace | null
  workspacesLoading: boolean
  permissions: WorkspacePermissions
  setWorkspace: (id: string) => void
  selectedProjectId: string | null
  setSelectedProjectId: (id: string | null) => void
  /** Store the signed-in user returned by login, MFA or register. */
  setSession: (me: MeResponse) => void
  refreshUser: () => Promise<void>
  retry: () => void
  signOut: () => Promise<void>
}

const AuthContext = createContext<AuthContextValue | null>(null)

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const queryClient = useQueryClient()
  const router = useRouter()

  const me = useQuery({
    queryKey: ME_KEY,
    queryFn: fetchMe,
    staleTime: 5 * 60_000,
    retry: 1,
  })
  const user = me.data ?? null

  const ws = useQuery({
    queryKey: WORKSPACES_KEY,
    queryFn: () => api.get<Workspace[]>("/workspaces", { quiet: true }),
    enabled: Boolean(user),
    staleTime: 5 * 60_000,
  })
  const workspaces = useMemo(() => (Array.isArray(ws.data) ? ws.data : []), [ws.data])

  const storedWorkspaceId = useStored(WORKSPACE_STORE_KEY)
  const selectedProjectId = useStored(PROJECT_STORE_KEY)

  const workspace = useMemo(
    () => workspaces.find((w) => w.workspace_id === storedWorkspaceId) ?? workspaces[0] ?? null,
    [workspaces, storedWorkspaceId]
  )
  const permissions = useMemo(() => computePermissions(workspace?.role), [workspace?.role])

  let status: AuthStatus = "loading"
  if (me.isPending) status = "loading"
  else if (me.isError && !me.data) status = "unreachable"
  else status = user ? "signed-in" : "signed-out"

  const setWorkspace = useCallback(
    (id: string) => {
      writeStore(WORKSPACE_STORE_KEY, id)
      writeStore(PROJECT_STORE_KEY, null)
      // Everything below the workspace changes with it.
      queryClient.removeQueries({
        predicate: (q) => !["me", "workspaces"].includes(String(q.queryKey[0])),
      })
    },
    [queryClient]
  )

  const setSelectedProjectId = useCallback((id: string | null) => {
    writeStore(PROJECT_STORE_KEY, id)
  }, [])

  const setSession = useCallback(
    (payload: MeResponse) => {
      queryClient.setQueryData(ME_KEY, mapUser(payload))
      void queryClient.invalidateQueries({ queryKey: WORKSPACES_KEY })
    },
    [queryClient]
  )

  const refreshUser = useCallback(async () => {
    await queryClient.invalidateQueries({ queryKey: ME_KEY })
  }, [queryClient])

  const retry = useCallback(() => {
    void me.refetch()
  }, [me])

  const signOut = useCallback(async () => {
    try {
      await api.post("/auth/logout", undefined, { quiet: true, noRedirect: true })
    } catch {
      // the local session is cleared either way
    }
    clearCsrf()
    writeStore(PROJECT_STORE_KEY, null)
    queryClient.setQueryData(ME_KEY, null)
    queryClient.removeQueries({ predicate: (q) => q.queryKey[0] !== "me" })
    router.replace("/login")
  }, [queryClient, router])

  const value = useMemo<AuthContextValue>(
    () => ({
      status,
      user,
      workspaces,
      workspace,
      workspacesLoading: ws.isPending && Boolean(user),
      permissions,
      setWorkspace,
      selectedProjectId,
      setSelectedProjectId,
      setSession,
      refreshUser,
      retry,
      signOut,
    }),
    [
      status,
      user,
      workspaces,
      workspace,
      ws.isPending,
      permissions,
      setWorkspace,
      selectedProjectId,
      setSelectedProjectId,
      setSession,
      refreshUser,
      retry,
      signOut,
    ]
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error("useAuth must be used inside <AuthProvider>")
  return ctx
}

export function useWorkspaceId(): string | undefined {
  return useAuth().workspace?.workspace_id
}

export function usePermissions(): WorkspacePermissions {
  return useAuth().permissions
}

/** Only same-site paths are allowed as a post-login destination. */
export function safeNext(raw: string | null | undefined, fallback = "/dashboard"): string {
  if (!raw) return fallback
  if (!raw.startsWith("/") || raw.startsWith("//") || raw.startsWith("/\\")) return fallback
  return raw
}
