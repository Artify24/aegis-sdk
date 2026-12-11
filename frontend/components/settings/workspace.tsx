"use client"

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useId, useState } from "react"

import { ROLE_LABEL, WORKSPACES_KEY, useAuth } from "@/components/app/auth-provider"
import { ErrorState, Fact } from "@/components/app/bits"
import { StatusChip } from "@/components/status-chip"
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog"
import { Button } from "@/components/ui/button"
import { Field, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { Switch } from "@/components/ui/switch"
import { toast } from "@/components/ui/toast"
import { api, errorMessage } from "@/lib/api"
import type { Workspace } from "@/lib/types"

const CONTROL = "border-hairline-strong bg-surface dark:bg-surface"
const CARD = "card-live flex min-w-0 flex-col gap-5 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-6"

/** Name, address and plan of the open workspace; admins rename it, the owner deletes it. */
export function WorkspaceCard({ workspace }: { workspace: Workspace }) {
  const { permissions } = useAuth()
  const queryClient = useQueryClient()
  const id = useId()
  const [name, setName] = useState(workspace.name)
  const [deleting, setDeleting] = useState(false)

  // Follow the workspace when the person switches to another one.
  const [seen, setSeen] = useState(workspace.workspace_id + workspace.name)
  if (seen !== workspace.workspace_id + workspace.name) {
    setSeen(workspace.workspace_id + workspace.name)
    setName(workspace.name)
  }

  const rename = useMutation({
    mutationFn: (next: string) => api.put(`/workspaces/${workspace.workspace_id}`, { name: next }, { quiet: true }),
    onSuccess: async (_d, next) => {
      await queryClient.invalidateQueries({ queryKey: WORKSPACES_KEY })
      toast.add({ type: "success", title: "Workspace renamed", description: `It is now ${next}.` })
    },
    onError: (err) => toast.add({ type: "error", title: "Couldn’t rename the workspace", description: errorMessage(err) }),
  })

  const trimmed = name.trim()
  const changed = trimmed !== workspace.name && trimmed.length > 0

  return (
    <section aria-labelledby={`${id}-title`} className={CARD}>
      <h2 id={`${id}-title`} className="type-title text-ink">
        Workspace
      </h2>

      <dl className="divide-y divide-hairline">
        <Fact label="Address" mono>
          {workspace.slug}
        </Fact>
        <Fact label="Plan">{workspace.plan || "free"}</Fact>
        <Fact label="Your role">{ROLE_LABEL[permissions.role]}</Fact>
      </dl>

      {permissions.isAdmin ? (
        <form
          onSubmit={(e) => {
            e.preventDefault()
            if (changed && !rename.isPending) rename.mutate(trimmed)
          }}
          className="flex flex-col gap-2 sm:max-w-md"
        >
          <Field>
            <FieldLabel htmlFor={`${id}-name`}>Workspace name</FieldLabel>
            <div className="flex gap-2">
              <Input
                id={`${id}-name`}
                value={name}
                maxLength={80}
                onChange={(e) => setName(e.target.value)}
                className={CONTROL}
              />
              <Button type="submit" disabled={!changed || rename.isPending}>
                {rename.isPending ? <Spinner data-icon="inline-start" /> : null}
                Save name
              </Button>
            </div>
          </Field>
        </form>
      ) : (
        <p className="rounded-[12px] bg-surface-2 p-4 type-small text-muted-ink">
          Only an admin can rename the workspace.
        </p>
      )}

      {permissions.isOwner ? (
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-hairline pt-5">
          <p className="max-w-[48ch] type-small text-muted-ink">
            Deleting the workspace removes it from every member&rsquo;s dashboard. Its projects stop accepting requests.
          </p>
          <Button variant="destructive" onClick={() => setDeleting(true)}>
            Delete workspace
          </Button>
        </div>
      ) : (
        <p className="border-t border-hairline pt-5 type-small text-muted-ink">Only the owner can delete the workspace.</p>
      )}

      {permissions.isOwner ? <DeleteWorkspaceDialog workspace={workspace} open={deleting} onOpenChange={setDeleting} /> : null}
    </section>
  )
}

function DeleteWorkspaceDialog({
  workspace,
  open,
  onOpenChange,
}: {
  workspace: Workspace
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const id = useId()
  const queryClient = useQueryClient()
  const { workspaces, setWorkspace } = useAuth()
  const [typed, setTyped] = useState("")
  const matches = typed.trim() === workspace.name

  const del = useMutation({
    mutationFn: () => api.delete(`/workspaces/${workspace.workspace_id}`, { quiet: true }),
    onSuccess: async () => {
      const other = workspaces.find((w) => w.workspace_id !== workspace.workspace_id)
      onOpenChange(false)
      if (other) setWorkspace(other.workspace_id)
      await queryClient.invalidateQueries({ queryKey: WORKSPACES_KEY })
      toast.add({ type: "success", title: "Workspace deleted", description: `${workspace.name} is gone.` })
    },
  })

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
        <form
          onSubmit={(e) => {
            e.preventDefault()
            if (matches && !del.isPending) del.mutate()
          }}
          className="grid gap-6"
        >
          <AlertDialogHeader>
            <AlertDialogTitle className="type-title">Delete {workspace.name}?</AlertDialogTitle>
            <AlertDialogDescription>
              Everyone loses access. Its projects and API keys stop working right away.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <Field>
            <FieldLabel htmlFor={`${id}-confirm`} className="font-normal">
              <span>
                Type <span className="type-mono font-medium text-ink">{workspace.name}</span> to confirm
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
            <AlertDialogCancel disabled={del.isPending}>Keep the workspace</AlertDialogCancel>
            <Button type="submit" variant="destructive" disabled={!matches || del.isPending}>
              {del.isPending ? <Spinner data-icon="inline-start" /> : null}
              Delete workspace
            </Button>
          </AlertDialogFooter>
        </form>
      </AlertDialogContent>
    </AlertDialog>
  )
}

/* ------------------------------------------------------------------ */
/* Single sign-on                                                      */
/* ------------------------------------------------------------------ */

interface SsoConfig {
  domain: string
  protocol: string
  issuer: string
  client_id: string
  jit_default_role: string
  enforced: boolean
}

const JOIN_ROLES = [
  { value: "viewer", label: "Viewer" },
  { value: "member", label: "Member" },
  { value: "approver", label: "Approver" },
  { value: "admin", label: "Admin" },
]

/** Let people with a company email join with your identity provider. Admins only. */
export function SsoCard({ workspaceId }: { workspaceId: string }) {
  const id = useId()
  const queryClient = useQueryClient()
  const key = ["sso", workspaceId]
  const configs = useQuery({
    queryKey: key,
    queryFn: () => api.get<SsoConfig[]>("/auth/sso/configs", { query: { workspace_id: workspaceId }, quiet: true }),
  })
  const list = configs.data ?? []

  const [form, setForm] = useState({ domain: "", issuer: "", client_id: "", client_secret: "", role: "member", enforced: false })
  const set = (patch: Partial<typeof form>) => setForm((f) => ({ ...f, ...patch }))
  const ready = form.domain.includes(".") && form.issuer && form.client_id && form.client_secret

  const save = useMutation({
    mutationFn: () =>
      api.post(
        "/auth/sso/configs",
        {
          workspace_id: workspaceId,
          domain: form.domain.trim(),
          protocol: "oidc",
          issuer: form.issuer.trim(),
          client_id: form.client_id.trim(),
          client_secret: form.client_secret,
          jit_default_role: form.role,
          enforced: form.enforced,
        },
        { quiet: true }
      ),
    onSuccess: async () => {
      setForm({ domain: "", issuer: "", client_id: "", client_secret: "", role: "member", enforced: false })
      await queryClient.invalidateQueries({ queryKey: key })
      toast.add({ type: "success", title: "Single sign-on saved", description: "People with that email domain can now sign in with it." })
    },
  })

  const remove = useMutation({
    mutationFn: (domain: string) =>
      api.delete(`/auth/sso/configs/${encodeURIComponent(domain)}`, { query: { workspace_id: workspaceId }, quiet: true }),
    onSuccess: async (_d, domain) => {
      await queryClient.invalidateQueries({ queryKey: key })
      toast.add({ type: "success", title: "Single sign-on removed", description: `${domain} signs in with a password again.` })
    },
    onError: (err) => toast.add({ type: "error", title: "Couldn’t remove it", description: errorMessage(err) }),
  })

  return (
    <section aria-labelledby={`${id}-title`} className={CARD}>
      <div className="flex max-w-[60ch] flex-col gap-1">
        <h2 id={`${id}-title`} className="type-title text-ink">
          Single sign-on
        </h2>
        <p className="type-small text-muted-ink">
          Let people with your company email sign in through your identity provider (OpenID Connect). Aegis adds them to
          this workspace the first time they do. Members aren&rsquo;t listed here yet, so check who joined in your
          provider.
        </p>
      </div>

      {configs.isPending ? (
        <Skeleton className="h-16 rounded-[12px]" aria-busy="true" />
      ) : configs.isError ? (
        <ErrorState error={configs.error} onRetry={() => void configs.refetch()} title="Couldn’t load single sign-on" />
      ) : list.length > 0 ? (
        <ul className="flex flex-col gap-2">
          {list.map((c) => (
            <li key={c.domain} className="flex flex-wrap items-center justify-between gap-3 rounded-[12px] bg-surface-2 p-3 ring-1 ring-hairline">
              <div className="flex min-w-0 flex-col gap-0.5">
                <span className="flex items-center gap-2">
                  <span className="type-mono text-ink">{c.domain}</span>
                  {c.enforced ? <StatusChip tone="held">Password sign-in off</StatusChip> : null}
                </span>
                <span className="type-small text-muted-ink">
                  New people join as {c.jit_default_role}. Provider: <span className="type-mono">{c.issuer}</span>
                </span>
              </div>
              <Button variant="outline" size="sm" disabled={remove.isPending} onClick={() => remove.mutate(c.domain)}>
                Remove {c.domain}
              </Button>
            </li>
          ))}
        </ul>
      ) : null}

      <form
        onSubmit={(e) => {
          e.preventDefault()
          if (ready && !save.isPending) save.mutate()
        }}
        className="grid gap-4 border-t border-hairline pt-5 sm:grid-cols-2"
      >
        <Field>
          <FieldLabel htmlFor={`${id}-domain`}>Company email domain</FieldLabel>
          <Input id={`${id}-domain`} placeholder="acme.com" value={form.domain} onChange={(e) => set({ domain: e.target.value })} className={CONTROL} />
        </Field>
        <Field>
          <FieldLabel htmlFor={`${id}-issuer`}>Issuer URL</FieldLabel>
          <Input id={`${id}-issuer`} placeholder="https://login.acme.com" value={form.issuer} onChange={(e) => set({ issuer: e.target.value })} className={CONTROL} />
        </Field>
        <Field>
          <FieldLabel htmlFor={`${id}-client`}>Client ID</FieldLabel>
          <Input id={`${id}-client`} autoComplete="off" value={form.client_id} onChange={(e) => set({ client_id: e.target.value })} className={CONTROL} />
        </Field>
        <Field>
          <FieldLabel htmlFor={`${id}-secret`}>Client secret</FieldLabel>
          <Input id={`${id}-secret`} type="password" autoComplete="off" value={form.client_secret} onChange={(e) => set({ client_secret: e.target.value })} className={CONTROL} />
        </Field>
        <Field>
          <FieldLabel htmlFor={`${id}-role`}>New people join as</FieldLabel>
          <Select items={JOIN_ROLES} value={form.role} onValueChange={(v) => v && set({ role: String(v) })}>
            <SelectTrigger id={`${id}-role`} className={`${CONTROL} w-full`}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {JOIN_ROLES.map((r) => (
                <SelectItem key={r.value} value={r.value}>
                  {r.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
        <div className="flex items-center gap-3 self-end pb-2">
          <Switch id={`${id}-enforce`} checked={form.enforced} onCheckedChange={(v) => set({ enforced: v })} />
          <label htmlFor={`${id}-enforce`} className="type-small text-ink">
            Turn off password sign-in for this domain
          </label>
        </div>
        {save.error ? (
          <p role="alert" className="rounded-[10px] bg-blocked-tint px-3 py-2 type-small text-blocked-ink sm:col-span-2">
            {errorMessage(save.error)}
          </p>
        ) : null}
        <div className="sm:col-span-2">
          <Button type="submit" disabled={!ready || save.isPending}>
            {save.isPending ? <Spinner data-icon="inline-start" /> : null}
            Save single sign-on
          </Button>
        </div>
      </form>
    </section>
  )
}
