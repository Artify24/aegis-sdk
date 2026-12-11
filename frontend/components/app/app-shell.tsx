"use client"

import { useEffect, useState } from "react"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { MotionConfig } from "motion/react"
import { usePathname, useRouter } from "next/navigation"
import { ServerOffIcon } from "lucide-react"

import { WORKSPACES_KEY, useAuth } from "@/components/app/auth-provider"
import { IconRail, MobileDock } from "@/components/app/icon-rail"
import { LiveEventsProvider } from "@/components/app/live-events-provider"
import { TopBar } from "@/components/app/top-bar"
import { Button } from "@/components/ui/button"
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Input } from "@/components/ui/input"
import { Skeleton } from "@/components/ui/skeleton"
import { API_BASE_URL, api, errorMessage } from "@/lib/api"

function Frame({ children, bar, animate = true }: { children: React.ReactNode; bar?: React.ReactNode; animate?: boolean }) {
  const pathname = usePathname()
  // switching workspace replays the page entrance, so the change reads as a new place
  const { workspace } = useAuth()
  return (
    <>
      <a
        href="#main"
        className="sr-only z-50 rounded-full bg-ink px-4 py-2 text-sm text-canvas focus:not-sr-only focus:fixed focus:top-3 focus:left-3"
      >
        Skip to content
      </a>
      <IconRail />
      <div className="min-h-svh px-5 pb-32 sm:px-8 lg:pb-14 lg:pl-28">
        <div className="mx-auto w-full max-w-[1400px]">
          {bar}
          <main id="main" tabIndex={-1} className="outline-none">
            {/* Each page’s sections rise in one after another (globals.css, .page-in). */}
            <div key={`${pathname}:${workspace?.workspace_id ?? ""}`} className={animate ? "page-in" : undefined}>
              {children}
            </div>
          </main>
        </div>
      </div>
      <MobileDock />
    </>
  )
}

function ShellSkeleton() {
  return (
    <Frame bar={<div className="h-16" />} animate={false}>
      <div aria-busy="true" aria-label="Loading the dashboard" className="flex flex-col gap-6 pt-6">
        <Skeleton className="h-9 w-56 rounded-full" />
        <div className="grid gap-4 lg:grid-cols-12">
          <Skeleton className="h-72 rounded-[16px] lg:col-span-8" />
          <Skeleton className="h-72 rounded-[16px] lg:col-span-4" />
        </div>
        <Skeleton className="h-28 rounded-[16px]" />
      </div>
    </Frame>
  )
}

function ServerDown({ onRetry }: { onRetry: () => void }) {
  return (
    <div className="grid min-h-svh place-items-center px-5">
      <Empty className="max-w-md">
        <EmptyHeader>
          <EmptyMedia variant="icon">
            <ServerOffIcon />
          </EmptyMedia>
          <EmptyTitle className="type-title">Can’t reach the Aegis server</EmptyTitle>
          <EmptyDescription>
            The dashboard reads from the API at <span className="type-mono text-ink">{API_BASE_URL}</span>. Start
            the backend, then try again.
          </EmptyDescription>
        </EmptyHeader>
        <EmptyContent>
          <Button onClick={onRetry}>Try again</Button>
        </EmptyContent>
      </Empty>
    </div>
  )
}

function NoWorkspace() {
  const qc = useQueryClient()
  const [name, setName] = useState("")
  const create = useMutation({
    mutationFn: () => api.post("/workspaces", { name: name.trim() }, { quiet: true }),
    onSuccess: () => qc.invalidateQueries({ queryKey: WORKSPACES_KEY }),
  })
  return (
    <Empty className="mt-10 border border-hairline bg-surface">
      <EmptyHeader>
        <EmptyTitle className="type-title">Create a workspace to start</EmptyTitle>
        <EmptyDescription>
          A workspace holds your projects, API keys, rules and the people who approve calls.
        </EmptyDescription>
      </EmptyHeader>
      <EmptyContent>
        <form
          className="flex w-full flex-col gap-2 sm:flex-row"
          onSubmit={(e) => {
            e.preventDefault()
            if (name.trim()) create.mutate()
          }}
        >
          <Input
            aria-label="Workspace name"
            placeholder="Acme support agents"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
          <Button type="submit" disabled={!name.trim() || create.isPending}>
            Create workspace
          </Button>
        </form>
        {create.isError ? (
          <p role="alert" className="type-small text-blocked-ink">
            {errorMessage(create.error)}
          </p>
        ) : null}
      </EmptyContent>
    </Empty>
  )
}

/** Signed-in frame for every dashboard page: rail, top bar, live feed. */
export function AppShell({ children }: { children: React.ReactNode }) {
  const { status, retry, workspace, workspaces, workspacesLoading } = useAuth()
  const router = useRouter()
  const pathname = usePathname()

  useEffect(() => {
    if (status !== "signed-out") return
    const next = `${pathname}${window.location.search}`
    router.replace(`/login?next=${encodeURIComponent(next)}`)
  }, [status, pathname, router])

  if (status === "unreachable") return <ServerDown onRetry={retry} />
  if (status !== "signed-in") return <ShellSkeleton />

  return (
    // Motion follows the system's reduced-motion setting everywhere in the app.
    <MotionConfig reducedMotion="user">
      <LiveEventsProvider>
        <Frame bar={<TopBar />} animate={!workspacesLoading}>
          {!workspacesLoading && workspaces.length === 0 ? <NoWorkspace /> : workspace ? children : <ShellBody />}
        </Frame>
      </LiveEventsProvider>
    </MotionConfig>
  )
}

function ShellBody() {
  return (
    <div aria-busy="true" className="flex flex-col gap-6 pt-6">
      <Skeleton className="h-9 w-56 rounded-full" />
      <Skeleton className="h-72 rounded-[16px]" />
    </div>
  )
}
