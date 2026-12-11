"use client"

import { useState } from "react"
import Link from "next/link"
import { AnimatePresence, motion } from "motion/react"
import { ChevronsUpDownIcon, LockIcon, LogOutIcon, MonitorIcon, MoonIcon, Settings2Icon, SunIcon } from "lucide-react"

import { ROLE_LABEL, computePermissions, useAuth } from "@/components/app/auth-provider"
import { type FeedStatus, useLiveEvents } from "@/components/app/live-events-provider"
import { ThemeToggle } from "@/components/theme-toggle"
import { AegisMark } from "@/components/brand"
import { StatusChip } from "@/components/status-chip"
import { Avatar, AvatarFallback } from "@/components/ui/avatar"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { toast } from "@/components/ui/toast"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { useThemeChange } from "@/lib/theme-transition"
import { cn } from "@/lib/utils"

const FEED: Record<FeedStatus, { label: string; tone: "signal" | "muted"; hint: string }> = {
  live: { label: "Live", tone: "signal", hint: "New calls and approvals appear as they happen." },
  connecting: { label: "Connecting", tone: "muted", hint: "Opening the live feed." },
  polling: {
    label: "Reconnecting",
    tone: "muted",
    hint: "The live feed dropped. Aegis checks for changes every 10 seconds until it’s back.",
  },
  offline: {
    label: "Offline",
    tone: "muted",
    hint: "No live feed. Reload the page to try again.",
  },
}

export function LiveStatus({ className }: { className?: string }) {
  const { feedStatus, lastEventAt } = useLiveEvents()
  const f = FEED[feedStatus]
  // each event that comes in over the feed sends a soft ring out of the chip
  const beat = feedStatus === "live" && lastEventAt !== null ? lastEventAt : null
  return (
    <Tooltip>
      <TooltipTrigger
        render={<span tabIndex={0} className={cn("relative inline-flex rounded-full", className)} />}
        aria-label={`${f.label}. ${f.hint}`}
      >
        {beat !== null ? <span key={`ring-${beat}`} aria-hidden="true" className="live-ping" /> : null}
        <span
          key={beat ?? "idle"}
          data-testid="approvals-feed-status"
          className={cn("inline-flex", beat !== null && "live-bump")}
        >
          <StatusChip tone={f.tone}>{f.label}</StatusChip>
        </span>
      </TooltipTrigger>
      <TooltipContent side="bottom" className="max-w-60">
        {f.hint}
      </TooltipContent>
    </Tooltip>
  )
}

/** The workspace name and role flip on a soft spring that settles. */
const FLIP = { type: "spring", stiffness: 420, damping: 28, mass: 0.8 } as const

function initials(name: string) {
  const parts = name.trim().split(/[\s._-]+/).filter(Boolean)
  const letters = parts.length > 1 ? parts[0][0] + parts[1][0] : name.slice(0, 2)
  return letters.toUpperCase()
}

export function WorkspaceSwitcher() {
  const { workspaces, workspace, setWorkspace, workspacesLoading } = useAuth()
  const [sweep, setSweep] = useState(0)

  if (workspacesLoading && !workspace) {
    return <div className="h-9 w-44 animate-pulse rounded-full bg-wash" aria-hidden="true" />
  }
  if (!workspace) return null

  const perms = computePermissions(workspace.role)
  const role = ROLE_LABEL[perms.role]
  const viewOnly = perms.role === "viewer"

  const choose = (id: string) => {
    if (id === workspace.workspace_id) return
    const next = workspaces.find((w) => w.workspace_id === id)
    setWorkspace(id)
    setSweep((n) => n + 1)
    if (!next) return
    const nextRole = computePermissions(next.role).role
    const label = ROLE_LABEL[nextRole]
    toast.add({
      type: nextRole === "viewer" ? "lock" : "unlock",
      title: `You’re in ${next.name}`,
      description:
        nextRole === "viewer"
          ? `You’re a ${label} here: you can look at everything, but not change it.`
          : `You’re ${label === "Admin" ? "an" : "a"} ${label} here.`,
    })
  }

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger
          render={
            <Button
              variant="ghost"
              className="h-9 max-w-[38vw] gap-2.5 overflow-hidden pr-2.5 pl-1.5 text-ink sm:max-w-[min(20rem,60vw)]"
              aria-label={`Workspace: ${workspace.name}, ${role}. Switch workspace`}
            />
          }
        >
          {/* the letter, name and role flip over to the new workspace */}
          <AnimatePresence mode="popLayout" initial={false}>
            <motion.span
              key={workspace.workspace_id}
              aria-hidden="true"
              className="grid size-6 shrink-0 place-items-center rounded-full bg-ink text-[0.7rem] font-semibold text-canvas"
              initial={{ rotateY: -90, scale: 0.6 }}
              animate={{ rotateY: 0, scale: 1 }}
              exit={{ rotateY: 90, scale: 0.6, opacity: 0 }}
              transition={FLIP}
            >
              {workspace.name.slice(0, 1).toUpperCase()}
            </motion.span>
          </AnimatePresence>
          <span className="relative flex min-w-0 items-baseline gap-2.5 overflow-hidden">
            <AnimatePresence mode="popLayout" initial={false}>
              <motion.span
                key={workspace.workspace_id}
                className="flex min-w-0 items-baseline gap-2.5"
                initial={{ y: "110%", opacity: 0, filter: "blur(4px)" }}
                animate={{ y: 0, opacity: 1, filter: "blur(0px)" }}
                exit={{ y: "-110%", opacity: 0, filter: "blur(4px)" }}
                transition={FLIP}
              >
                <span className="truncate font-medium">{workspace.name}</span>
                <span className="hidden text-muted-ink sm:inline">{role}</span>
              </motion.span>
            </AnimatePresence>
          </span>
          <ChevronsUpDownIcon className="text-muted-ink" aria-hidden="true" />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" className="w-64">
          <DropdownMenuGroup>
            <DropdownMenuLabel>Workspaces</DropdownMenuLabel>
            <DropdownMenuRadioGroup value={workspace.workspace_id} onValueChange={(v) => choose(String(v))}>
            {workspaces.map((w) => (
              <DropdownMenuRadioItem key={w.workspace_id} value={w.workspace_id} closeOnClick>
                <span className="flex min-w-0 flex-col">
                  <span className="truncate text-ink">{w.name}</span>
                  <span className="text-xs text-muted-ink">
                    {ROLE_LABEL[computePermissions(w.role).role]}, {w.plan || "free"} plan
                  </span>
                </span>
              </DropdownMenuRadioItem>
            ))}
            </DropdownMenuRadioGroup>
          </DropdownMenuGroup>
        </DropdownMenuContent>
      </DropdownMenu>
      {/* a viewer sees a lock chip pop in: actions they can't take are not offered */}
      <AnimatePresence initial={false}>
        {viewOnly ? (
          <motion.span
            key="view-only"
            className="hidden items-center gap-1.5 rounded-full bg-wash px-2.5 py-1 text-xs font-medium text-body sm:inline-flex"
            initial={{ scale: 0.4, opacity: 0, x: -8 }}
            animate={{ scale: 1, opacity: 1, x: 0 }}
            exit={{ scale: 0.6, opacity: 0 }}
            transition={{ type: "spring", stiffness: 520, damping: 16, delay: 0.25 }}
          >
            <LockIcon aria-hidden="true" className="size-3" />
            View only
          </motion.span>
        ) : null}
      </AnimatePresence>
      {sweep ? <span key={sweep} aria-hidden="true" className="ws-sweep" /> : null}
    </>
  )
}

export function UserMenu() {
  const { user, signOut } = useAuth()
  const { theme, change } = useThemeChange()
  if (!user) return null

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        render={
          <Button variant="ghost" size="icon-lg" className="rounded-full" aria-label={`Account: ${user.name}`} />
        }
      >
        <Avatar>
          <AvatarFallback className="bg-wash text-xs font-semibold text-ink">{initials(user.name)}</AvatarFallback>
        </Avatar>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-64">
        <DropdownMenuGroup>
          <DropdownMenuLabel className="flex flex-col gap-0.5 py-2">
            <span className="text-sm font-medium text-ink">{user.name}</span>
            <span className="truncate text-xs text-muted-ink">{user.email}</span>
          </DropdownMenuLabel>
        </DropdownMenuGroup>
        <DropdownMenuSeparator />
        <DropdownMenuGroup>
          <DropdownMenuItem render={<Link href="/dashboard/settings" />}>
            <Settings2Icon aria-hidden="true" />
            Settings
          </DropdownMenuItem>
        </DropdownMenuGroup>
        <DropdownMenuSeparator />
        <DropdownMenuGroup>
          <DropdownMenuLabel>Theme</DropdownMenuLabel>
          <DropdownMenuRadioGroup value={theme ?? "system"} onValueChange={(v) => change(String(v))}>
            <DropdownMenuRadioItem value="light">
              <SunIcon aria-hidden="true" />
              Light
            </DropdownMenuRadioItem>
            <DropdownMenuRadioItem value="dark">
              <MoonIcon aria-hidden="true" />
              Dark
            </DropdownMenuRadioItem>
            <DropdownMenuRadioItem value="system">
              <MonitorIcon aria-hidden="true" />
              Match the system
            </DropdownMenuRadioItem>
          </DropdownMenuRadioGroup>
        </DropdownMenuGroup>
        <DropdownMenuSeparator />
        <DropdownMenuGroup>
          <DropdownMenuItem onClick={() => void signOut()}>
            <LogOutIcon aria-hidden="true" />
            Sign out
          </DropdownMenuItem>
        </DropdownMenuGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

export function TopBar() {
  return (
    <header className="sticky top-0 z-30 -mx-5 flex h-16 items-center gap-3 bg-canvas/85 px-5 backdrop-blur-md sm:-mx-8 sm:px-8">
      <Link href="/" aria-label="Aegis home" className="rounded-[7px] lg:hidden">
        <AegisMark className="size-7" />
      </Link>
      <WorkspaceSwitcher />
      <div className="ml-auto flex shrink-0 items-center gap-1 sm:gap-2">
        <LiveStatus />
        <ThemeToggle className="max-sm:size-9" />
        <UserMenu />
      </div>
    </header>
  )
}
