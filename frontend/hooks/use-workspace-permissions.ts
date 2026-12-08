"use client";

import { useMemo } from "react";
import { useAuth } from "@/contexts/auth-context";

export type WorkspaceRole = "owner" | "admin" | "approver" | "member" | "viewer";

export interface WorkspacePermissions {
  role: WorkspaceRole;
  isOwner: boolean;
  isAdmin: boolean;
  canDecideApprovals: boolean;
  canDecideSecurityOverride: boolean;
  canToggleSecurityOverride: boolean;
}

export function normalizeWorkspaceRole(raw?: string | null): WorkspaceRole {
  const norm = String(raw || "member").trim().toLowerCase();
  if (
    norm === "owner" ||
    norm === "admin" ||
    norm === "approver" ||
    norm === "member" ||
    norm === "viewer"
  ) {
    return norm;
  }
  return "member";
}

export function computeWorkspacePermissions(rawRole?: string | null): WorkspacePermissions {
  const role = normalizeWorkspaceRole(rawRole);
  const isOwner = role === "owner";
  const isAdmin = role === "owner" || role === "admin";
  const canDecideApprovals = isAdmin || role === "approver";
  return {
    role,
    isOwner,
    isAdmin,
    canDecideApprovals,
    canDecideSecurityOverride: isAdmin,
    canToggleSecurityOverride: isAdmin,
  };
}

export function useWorkspacePermissions(): WorkspacePermissions {
  const { activeWorkspace } = useAuth();
  const role = activeWorkspace?.role;
  return useMemo(() => computeWorkspacePermissions(role), [role]);
}
