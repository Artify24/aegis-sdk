"use client"

import { useQuery } from "@tanstack/react-query"
import Link from "next/link"
import { useRouter } from "next/navigation"
import { ChevronLeftIcon, PencilIcon, Trash2Icon } from "lucide-react"
import { useId, useState } from "react"

import { useAuth, usePermissions } from "@/components/app/auth-provider"
import { CopyButton, ErrorState, Fact, TimeAgo } from "@/components/app/bits"
import { ApiKeysCard } from "@/components/projects/api-keys"
import { ConnectAgent } from "@/components/projects/connect-agent"
import { ProjectFields, projectInputOf, type ProjectInput } from "@/components/projects/project-form"
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Field, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { Switch } from "@/components/ui/switch"
import { toast } from "@/components/ui/toast"
import { ApiError, errorMessage } from "@/lib/api"
import { formatCount, formatTimestamp } from "@/lib/format"
import { environmentLabel } from "@/lib/projects"
import { executionsQueryOptions, useApiKeys, useApprovals, useDeleteProject, useProject, useUpdateProject } from "@/lib/queries"
import type { Project } from "@/lib/types"

export function ProjectDetailScreen({ id }: { id: string }) {
  const perms = usePermissions()
  const q = useProject(id)
  // Keeps the last good copy on screen while a delete navigates away.
  const [kept, setKept] = useState(q.data)
  if (q.data && q.data !== kept) setKept(q.data)
  const p = q.data ?? (kept?.id === id ? kept : undefined)

  const runs = useQuery(executionsQueryOptions({ projectId: id, limit: 1 }))
  const pending = useApprovals({ status: "PENDING", projectId: id, limit: 1 })
  const keys = useApiKeys(id)
  const [editing, setEditing] = useState(false)
  const [deleting, setDeleting] = useState(false)

  if (!p) {
    if (q.error) {
      const missing = q.error instanceof ApiError && q.error.status === 404
      return (
        <div className="pt-6">
          <BackLink />
          {missing ? (
            <Empty className="mt-6 border border-hairline bg-surface">
              <EmptyHeader>
                <EmptyTitle className="type-title">This project isn’t here</EmptyTitle>
                <EmptyDescription>It may have been deleted, or it belongs to another workspace.</EmptyDescription>
              </EmptyHeader>
              <EmptyContent>
                <Button variant="outline" nativeButton={false} render={<Link href="/dashboard/projects" />}>
                  Show all projects
                </Button>
              </EmptyContent>
            </Empty>
          ) : (
            <ErrorState className="mt-6" error={q.error} onRetry={() => void q.refetch()} title="Couldn’t load this project" />
          )}
        </div>
      )
    }
    return <DetailSkeleton />
  }

  const total = runs.data?.total ?? 0
  const lastAt = runs.data?.data[0]?.createdAt
  const waiting = pending.data?.meta.total ?? 0
  const activeKeys = keys.data?.filter((k) => k.active).length ?? 0

  const keysCard = <ApiKeysCard project={p} canManage={perms.isAdmin} />
  const connect = <ConnectAgent project={p} hasRequests={total > 0} />

  return (
    <>
      <header className="flex flex-col gap-5 pt-4 pb-6 sm:pt-6 sm:pb-8">
        <BackLink />
        <div className="flex flex-wrap items-end justify-between gap-x-6 gap-y-4">
          <div className="flex min-w-0 max-w-[62ch] flex-col gap-2">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
              <h1 className="min-w-0 break-words type-display-md text-ink">{p.name}</h1>
              <Badge variant="muted" size="md">
                {environmentLabel(p.environment)}
              </Badge>
            </div>
            <p className="type-body text-muted-ink">{p.description || "No description yet."}</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {perms.isAdmin ? (
              <Button variant="outline" onClick={() => setEditing(true)}>
                <PencilIcon data-icon="inline-start" aria-hidden="true" />
                Edit details
              </Button>
            ) : null}
            <Button
              variant="outline"
              nativeButton={false}
              render={<Link href={`/dashboard/requests?project=${encodeURIComponent(p.id)}`} />}
            >
              View requests
            </Button>
          </div>
        </div>

        <dl className="flex flex-wrap gap-x-10 gap-y-4">
          <Stat label="Requests">
            {runs.isPending ? <Skeleton className="mt-1 h-5 w-12 rounded-full" /> : formatCount(total)}
          </Stat>
          <Stat label="Latest request">
            {runs.isPending ? (
              <Skeleton className="mt-1 h-5 w-16 rounded-full" />
            ) : lastAt ? (
              <TimeAgo value={lastAt} className="text-[0.875rem] text-ink" />
            ) : (
              <span className="text-muted-ink">None yet</span>
            )}
          </Stat>
          <Stat label="Waiting for a person">
            {pending.isPending ? (
              <Skeleton className="mt-1 h-5 w-6 rounded-full" />
            ) : waiting > 0 ? (
              <Link
                href={`/dashboard/approvals?project=${encodeURIComponent(p.id)}`}
                className="rounded-[6px] text-held-ink underline decoration-held/50 underline-offset-4 hover:decoration-held-ink"
              >
                {formatCount(waiting)}
              </Link>
            ) : (
              <span className="text-muted-ink">0</span>
            )}
          </Stat>
          <Stat label="Active keys">
            {keys.isPending ? (
              <Skeleton className="mt-1 h-5 w-14 rounded-full" />
            ) : (
              <>
                {activeKeys}
                <span className="font-normal text-muted-ink"> of {keys.data?.length ?? 0}</span>
              </>
            )}
          </Stat>
        </dl>
      </header>

      <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-12">
        <div className="flex min-w-0 flex-col gap-4 lg:col-span-8">
          {runs.isPending ? (
            <>
              <Skeleton className="h-64 rounded-[16px]" />
              <Skeleton className="h-96 rounded-[16px]" />
            </>
          ) : total > 0 ? (
            <>
              {keysCard}
              {connect}
            </>
          ) : (
            // Nothing has arrived yet, so setup comes first.
            <>
              {connect}
              {keysCard}
            </>
          )}
        </div>

        <aside className="flex min-w-0 flex-col gap-4 lg:col-span-4" aria-label="Project settings">
          <DetailsCard project={p} />
          <OverrideCard project={p} canToggle={perms.canToggleSecurityOverride} />
          {perms.isAdmin ? <DeleteCard onDelete={() => setDeleting(true)} /> : null}
        </aside>
      </div>

      {perms.isAdmin ? (
        <>
          <EditProjectDialog project={p} open={editing} onOpenChange={setEditing} />
          <DeleteProjectDialog project={p} open={deleting} onOpenChange={setDeleting} />
        </>
      ) : null}
    </>
  )
}

function BackLink() {
  return (
    <Link
      href="/dashboard/projects"
      className="inline-flex w-fit items-center gap-1 rounded-[8px] type-small text-muted-ink hover:text-ink"
    >
      <ChevronLeftIcon aria-hidden="true" className="size-4" />
      Projects
    </Link>
  )
}

function Stat({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <dt className="type-small text-muted-ink">{label}</dt>
      <dd className="text-[1.0625rem] leading-7 font-medium text-ink tabular-nums">{children}</dd>
    </div>
  )
}

function DetailSkeleton() {
  return (
    <div className="flex flex-col gap-4 pt-6" aria-busy="true">
      <Skeleton className="h-4 w-20 rounded-full" />
      <Skeleton className="h-9 w-64 max-w-full rounded-[10px]" />
      <Skeleton className="h-5 w-96 max-w-full rounded-full" />
      <div className="mt-6 grid gap-4 lg:grid-cols-12">
        <Skeleton className="h-[420px] rounded-[16px] lg:col-span-8" />
        <Skeleton className="h-[320px] rounded-[16px] lg:col-span-4" />
      </div>
    </div>
  )
}

function DetailsCard({ project }: { project: Project }) {
  const headingId = useId()
  return (
    <section aria-labelledby={headingId} className="card-live flex flex-col gap-2 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-6">
      <h2 id={headingId} className="type-title text-ink">
        Details
      </h2>
      <dl className="flex flex-col divide-y divide-hairline">
        <Fact label="Project ID" mono>
          <span className="flex items-center gap-1">
            <span className="truncate">{project.id}</span>
            <CopyButton value={project.id} label="Copy project ID" className="-my-1 shrink-0" />
          </span>
        </Fact>
        <Fact label="Environment">{environmentLabel(project.environment)}</Fact>
        <Fact label="Model provider">{project.provider}</Fact>
        <Fact label="Created" mono>
          {formatTimestamp(project.createdAt)}
        </Fact>
      </dl>
    </section>
  )
}

/** Whether an admin may let a prompt through after a security check blocked it. */
function OverrideCard({ project, canToggle }: { project: Project; canToggle: boolean }) {
  const id = useId()
  const update = useUpdateProject(project.id)
  // Show the new position while the change saves.
  const on = update.isPending ? Boolean(update.variables?.security_override_enabled) : project.securityOverrideEnabled

  return (
    <section aria-labelledby={`${id}-title`} className="card-live flex flex-col gap-2 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-6">
      <div className="flex items-center justify-between gap-4">
        <h2 id={`${id}-title`} className="type-title text-ink">
          Security overrides
        </h2>
        <Switch
          checked={on}
          disabled={!canToggle || update.isPending}
          aria-labelledby={`${id}-title`}
          aria-describedby={`${id}-desc`}
          onCheckedChange={(next) =>
            update.mutate(
              { security_override_enabled: next },
              {
                onSuccess: () =>
                  toast.add({
                    type: "success",
                    title: next ? "Security overrides on" : "Security overrides off",
                    description: next
                      ? "An admin can now let a blocked prompt through from Approvals."
                      : "Prompts that fail a security check are now always blocked.",
                  }),
                onError: (err) =>
                  toast.add({ type: "error", title: "Couldn’t change security overrides", description: errorMessage(err) }),
              }
            )
          }
        />
      </div>
      <p id={`${id}-desc`} className="type-small text-muted-ink">
        {on
          ? "When a security check blocks a prompt, an admin can let it through from Approvals, with a reason on record."
          : "Prompts that fail a security check are always blocked. Nobody can let one through."}
      </p>
      {!canToggle ? <p className="type-small text-muted-ink">Only an admin can change this.</p> : null}
    </section>
  )
}

function DeleteCard({ onDelete }: { onDelete: () => void }) {
  const headingId = useId()
  return (
    <section
      aria-labelledby={headingId}
      className="card-live flex flex-col items-start gap-3 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-6"
    >
      <div className="flex flex-col gap-1">
        <h2 id={headingId} className="type-title text-ink">
          Delete this project
        </h2>
        <p className="type-small text-muted-ink">Its API keys stop working right away, and it leaves your dashboard.</p>
      </div>
      <Button variant="destructive" onClick={onDelete}>
        <Trash2Icon data-icon="inline-start" aria-hidden="true" />
        Delete project
      </Button>
    </section>
  )
}

function EditProjectDialog({
  project,
  open,
  onOpenChange,
}: {
  project: Project
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const update = useUpdateProject(project.id)
  const [input, setInput] = useState<ProjectInput>(() => projectInputOf(project))
  const [nameError, setNameError] = useState<string>()
  // Start from the project’s current values each time the dialog opens.
  const [wasOpen, setWasOpen] = useState(open)
  if (open !== wasOpen) {
    setWasOpen(open)
    if (open) {
      setInput(projectInputOf(project))
      setNameError(undefined)
    }
  }

  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    const name = input.name.trim()
    if (!name) {
      setNameError("Give the project a name.")
      return
    }
    const base = projectInputOf(project)
    const patch: Record<string, string> = {}
    if (name !== base.name) patch.name = name
    if (input.description.trim() !== base.description) patch.description = input.description.trim()
    if (input.environment !== base.environment) patch.environment = input.environment
    if (input.provider !== base.provider) patch.provider = input.provider
    if (Object.keys(patch).length === 0) {
      onOpenChange(false)
      return
    }
    update.mutate(patch, {
      onSuccess: () => {
        onOpenChange(false)
        toast.add({ type: "success", title: "Changes saved" })
      },
    })
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!update.isPending) onOpenChange(next)
      }}
      onOpenChangeComplete={(isOpen) => {
        if (!isOpen) update.reset()
      }}
    >
      <DialogContent className="sm:max-w-lg">
        <form onSubmit={submit} noValidate className="grid gap-6">
          <DialogHeader>
            <DialogTitle className="type-title">Edit details</DialogTitle>
            <DialogDescription>The project ID and its API keys stay the same.</DialogDescription>
          </DialogHeader>
          <ProjectFields
            value={input}
            onChange={(next) => {
              setInput(next)
              if (nameError && next.name.trim()) setNameError(undefined)
            }}
            disabled={update.isPending}
            nameError={nameError}
          />
          {update.error ? (
            <p role="alert" className="rounded-[10px] bg-blocked-tint px-3 py-2 type-small text-blocked-ink">
              {errorMessage(update.error)}
            </p>
          ) : null}
          <DialogFooter>
            <DialogClose render={<Button variant="outline" />} disabled={update.isPending}>
              Cancel
            </DialogClose>
            <Button type="submit" disabled={update.isPending}>
              {update.isPending ? <Spinner data-icon="inline-start" /> : null}
              Save changes
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

/** Type the name to confirm; the project and its keys stop working at once. */
function DeleteProjectDialog({
  project,
  open,
  onOpenChange,
}: {
  project: Project
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const id = useId()
  const router = useRouter()
  const { selectedProjectId, setSelectedProjectId } = useAuth()
  const del = useDeleteProject(project.id)
  const [typed, setTyped] = useState("")
  const matches = typed.trim() === project.name

  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    if (!matches || del.isPending) return
    del.mutate(undefined, {
      onSuccess: () => {
        if (selectedProjectId === project.id) setSelectedProjectId(null)
        onOpenChange(false)
        toast.add({ type: "success", title: "Project deleted", description: `${project.name} no longer accepts requests.` })
        router.push("/dashboard/projects")
      },
    })
  }

  return (
    <AlertDialog
      open={open}
      onOpenChange={(next) => {
        if (!del.isPending) onOpenChange(next)
      }}
      onOpenChangeComplete={(isOpen) => {
        if (isOpen) return
        setTyped("")
        del.reset()
      }}
    >
      <AlertDialogContent>
        <form onSubmit={submit} className="grid gap-6">
          <AlertDialogHeader>
            <AlertDialogTitle className="type-title">Delete {project.name}?</AlertDialogTitle>
            <AlertDialogDescription>
              Its API keys stop working right away, so requests from its agent are refused. The project leaves your
              dashboard.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <Field>
            <FieldLabel htmlFor={`${id}-confirm`} className="font-normal">
              <span>
                Type <span className="type-mono font-medium text-ink">{project.name}</span> to confirm
              </span>
            </FieldLabel>
            <Input
              id={`${id}-confirm`}
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
              autoComplete="off"
              spellCheck={false}
              disabled={del.isPending}
              className="h-9 border-hairline-strong bg-surface dark:bg-surface"
            />
          </Field>
          {del.error ? (
            <p role="alert" className="rounded-[10px] bg-blocked-tint px-3 py-2 type-small text-blocked-ink">
              {errorMessage(del.error)}
            </p>
          ) : null}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={del.isPending}>Keep the project</AlertDialogCancel>
            <Button type="submit" variant="destructive" disabled={!matches || del.isPending}>
              {del.isPending ? <Spinner data-icon="inline-start" /> : null}
              Delete project
            </Button>
          </AlertDialogFooter>
        </form>
      </AlertDialogContent>
    </AlertDialog>
  )
}
