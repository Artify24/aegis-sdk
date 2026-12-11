"use client"

import { MoreHorizontalIcon, PlusIcon, PowerIcon, PowerOffIcon, RefreshCwIcon, Trash2Icon } from "lucide-react"
import { useId, useState } from "react"

import { ErrorState, TimeAgo } from "@/components/app/bits"
import { KeyReveal } from "@/components/projects/key-reveal"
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
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { toast } from "@/components/ui/toast"
import { errorMessage } from "@/lib/api"
import { parseTime } from "@/lib/format"
import { useApiKeys, useKeyActions } from "@/lib/queries"
import type { ApiKey, Project } from "@/lib/types"
import { cn } from "@/lib/utils"

type KeyActions = ReturnType<typeof useKeyActions>

/** sm and up: key, last used, created, actions. Shared by the header and rows. */
const COLS = "sm:grid-cols-[minmax(0,1fr)_7.5rem_7.5rem_2rem]"

/**
 * The project’s API keys. Admins create, rotate, turn off and delete them;
 * everyone else sees which keys exist and when each was last used.
 */
export function ApiKeysCard({ project, canManage, className }: { project: Project; canManage: boolean; className?: string }) {
  const headingId = useId()
  const keys = useApiKeys(project.id)
  const actions = useKeyActions(project.id)
  const [creating, setCreating] = useState(false)
  const [rotating, setRotating] = useState<ApiKey | null>(null)
  const [deleting, setDeleting] = useState<ApiKey | null>(null)

  // Working keys first, then newest.
  const list = [...(keys.data ?? [])].sort(
    (a, b) => Number(b.active) - Number(a.active) || parseTime(b.createdAt) - parseTime(a.createdAt)
  )
  const allOff = list.length > 0 && list.every((k) => !k.active)

  const toggle = (k: ApiKey) =>
    actions.setActive.mutate(
      { keyId: k.id, active: !k.active },
      {
        onSuccess: () =>
          toast.add({
            type: "success",
            title: k.active ? "Key turned off" : "Key turned on",
            description: k.active
              ? `Requests that send ${k.name} are refused until you turn it back on.`
              : `${k.name} works again.`,
          }),
        onError: (err) =>
          toast.add({
            type: "error",
            title: k.active ? "Couldn’t turn the key off" : "Couldn’t turn the key on",
            description: errorMessage(err),
          }),
      }
    )

  return (
    <section
      aria-labelledby={headingId}
      className={cn("card-live flex min-w-0 flex-col rounded-[16px] bg-surface ring-1 ring-hairline", className)}
    >
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-3 p-5 sm:p-6">
        <div className="flex min-w-0 max-w-[56ch] flex-col gap-1">
          <h2 id={headingId} className="type-title text-ink">
            API keys
          </h2>
          <p className="type-small text-muted-ink">
            Your agent sends one with every request. Give each place it runs its own key, so you can turn one off
            without stopping the rest.
          </p>
        </div>
        {canManage ? (
          <Button variant="outline" size="sm" onClick={() => setCreating(true)}>
            <PlusIcon data-icon="inline-start" aria-hidden="true" />
            Create a key
          </Button>
        ) : null}
      </div>

      {keys.isPending ? (
        <div className="flex flex-col gap-2 px-5 pb-5 sm:px-6 sm:pb-6" aria-busy="true">
          <Skeleton className="h-12 rounded-[10px]" />
          <Skeleton className="h-12 rounded-[10px]" />
        </div>
      ) : keys.error ? (
        <div className="px-5 pb-5 sm:px-6 sm:pb-6">
          <ErrorState error={keys.error} onRetry={() => void keys.refetch()} title="Couldn’t load the keys" />
        </div>
      ) : list.length === 0 ? (
        <div className="mx-5 mb-5 flex flex-col items-start gap-3 rounded-[12px] bg-surface-2 p-4 sm:mx-6 sm:mb-6">
          <p className="type-small text-ink">
            This project has no keys, so it can’t accept requests.
            {canManage ? " Create one for your agent." : " Ask an admin to create one."}
          </p>
        </div>
      ) : (
        <>
          <div
            aria-hidden="true"
            className={cn(
              "hidden items-center gap-x-4 border-y border-hairline bg-surface-2 px-6 py-2 type-small text-muted-ink sm:grid",
              COLS
            )}
          >
            <span>Key</span>
            <span>Last used</span>
            <span>Created</span>
            <span />
          </div>
          <ul className="flex flex-col divide-y divide-hairline border-t border-hairline sm:border-t-0">
            {list.map((k) => (
              <KeyRow
                key={k.id}
                k={k}
                canManage={canManage}
                busy={actions.setActive.isPending && actions.setActive.variables?.keyId === k.id}
                onRotate={() => setRotating(k)}
                onToggle={() => toggle(k)}
                onDelete={() => setDeleting(k)}
              />
            ))}
          </ul>
        </>
      )}

      {allOff ? (
        <p className="mx-5 mb-5 rounded-[10px] bg-blocked-tint px-3 py-2 type-small text-blocked-ink sm:mx-6">
          Every key is off, so Aegis refuses all requests from this project.
        </p>
      ) : null}
      {!canManage ? (
        <p className="border-t border-hairline px-5 py-3.5 type-small text-muted-ink sm:px-6">
          Only an admin can create, rotate or turn off keys.
        </p>
      ) : null}

      {canManage ? (
        <>
          <CreateKeyDialog open={creating} onOpenChange={setCreating} create={actions.create} />
          <RotateKeyDialog apiKey={rotating} onClose={() => setRotating(null)} rotate={actions.rotate} />
          <DeleteKeyDialog apiKey={deleting} onClose={() => setDeleting(null)} remove={actions.remove} />
        </>
      ) : null}
    </section>
  )
}

function KeyRow({
  k,
  canManage,
  busy,
  onRotate,
  onToggle,
  onDelete,
}: {
  k: ApiKey
  canManage: boolean
  busy: boolean
  onRotate: () => void
  onToggle: () => void
  onDelete: () => void
}) {
  return (
    <li
      className={cn(
        "grid grid-cols-[minmax(0,1fr)_2rem] items-center gap-x-4 gap-y-1 px-5 py-3.5 transition-opacity sm:px-6",
        COLS,
        busy && "opacity-60"
      )}
    >
      <div className="flex min-w-0 flex-col gap-0.5">
        <div className="flex min-w-0 items-center gap-2">
          <span className={cn("truncate type-small font-medium", k.active ? "text-ink" : "text-muted-ink")}>{k.name}</span>
          <StatusChip tone={k.active ? "neutral" : "muted"} className="shrink-0">
            {k.active ? "Active" : "Off"}
          </StatusChip>
        </div>
        <span className="truncate type-mono text-muted-ink" title="The start of the key. The rest is never shown again.">
          {k.prefix ? `${k.prefix}…` : "Hidden"}
        </span>
        {/* phones: when, under the key */}
        <span className="type-small text-muted-ink sm:hidden">
          {k.lastUsedAt ? (
            <>
              Last used <TimeAgo value={k.lastUsedAt} />
            </>
          ) : (
            "Never used"
          )}
        </span>
      </div>
      <span className="hidden sm:block">
        {k.lastUsedAt ? <TimeAgo value={k.lastUsedAt} /> : <span className="type-small text-muted-ink">Never</span>}
      </span>
      <span className="hidden sm:block">
        <TimeAgo value={k.createdAt} />
      </span>
      <span className="col-start-2 row-span-1 row-start-1 flex justify-end sm:col-start-auto sm:row-start-auto">
        {canManage ? (
          <DropdownMenu>
            <DropdownMenuTrigger
              // Stays focusable while it saves, so focus returns here from the menu.
              render={<Button variant="ghost" size="icon-sm" aria-label={`Manage ${k.name}`} disabled={busy} focusableWhenDisabled />}
            >
              {busy ? <Spinner /> : <MoreHorizontalIcon aria-hidden="true" />}
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-44">
              <DropdownMenuGroup>
                <DropdownMenuItem onClick={onRotate}>
                  <RefreshCwIcon aria-hidden="true" />
                  Rotate key
                </DropdownMenuItem>
                <DropdownMenuItem onClick={onToggle}>
                  {k.active ? <PowerOffIcon aria-hidden="true" /> : <PowerIcon aria-hidden="true" />}
                  {k.active ? "Turn key off" : "Turn key on"}
                </DropdownMenuItem>
              </DropdownMenuGroup>
              <DropdownMenuSeparator />
              <DropdownMenuGroup>
                <DropdownMenuItem variant="destructive" onClick={onDelete}>
                  <Trash2Icon aria-hidden="true" />
                  Delete key
                </DropdownMenuItem>
              </DropdownMenuGroup>
            </DropdownMenuContent>
          </DropdownMenu>
        ) : null}
      </span>
    </li>
  )
}

/** Name the key, then show it once. */
function CreateKeyDialog({
  open,
  onOpenChange,
  create,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  create: KeyActions["create"]
}) {
  const id = useId()
  const [name, setName] = useState("")
  const [nameError, setNameError] = useState<string>()
  const [made, setMade] = useState<{ name: string; raw: string } | null>(null)

  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    const value = name.trim()
    if (!value) {
      setNameError("Name the key after where your agent runs.")
      return
    }
    create.mutate(value, { onSuccess: (k) => setMade({ name: k.name, raw: k.rawKey ?? "" }) })
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!create.isPending) onOpenChange(next)
      }}
      onOpenChangeComplete={(isOpen) => {
        if (isOpen) return
        setName("")
        setNameError(undefined)
        setMade(null)
        create.reset()
      }}
      disablePointerDismissal={Boolean(made) || create.isPending}
    >
      <DialogContent className="sm:max-w-xl" showCloseButton={!made}>
        {made ? (
          <>
            <DialogHeader>
              <DialogTitle className="type-title">Copy the key for {made.name}</DialogTitle>
              <DialogDescription>The key works now.</DialogDescription>
            </DialogHeader>
            {made.raw ? (
              <KeyReveal rawKey={made.raw} />
            ) : (
              <p className="type-small text-ink">
                The key was created, but the server didn’t return it. Rotate it to get one you can copy.
              </p>
            )}
            <DialogFooter>
              <DialogClose render={<Button />}>Done</DialogClose>
            </DialogFooter>
          </>
        ) : (
          <form onSubmit={submit} noValidate className="grid gap-6">
            <DialogHeader>
              <DialogTitle className="type-title">Create a key</DialogTitle>
              <DialogDescription>You see the full key once, on the next step.</DialogDescription>
            </DialogHeader>
            <Field data-invalid={nameError ? true : undefined}>
              <FieldLabel htmlFor={`${id}-name`}>Key name</FieldLabel>
              <Input
                id={`${id}-name`}
                value={name}
                onChange={(e) => {
                  setName(e.target.value)
                  if (nameError && e.target.value.trim()) setNameError(undefined)
                }}
                maxLength={64}
                autoComplete="off"
                placeholder="Production server"
                disabled={create.isPending}
                aria-invalid={nameError ? true : undefined}
                aria-describedby={`${id}-help`}
                className="h-9 border-hairline-strong bg-surface dark:bg-surface"
              />
              {nameError ? (
                <FieldError id={`${id}-help`}>{nameError}</FieldError>
              ) : (
                <FieldDescription id={`${id}-help`}>Name it after where your agent runs.</FieldDescription>
              )}
            </Field>
            {create.error ? (
              <p role="alert" className="rounded-[10px] bg-blocked-tint px-3 py-2 type-small text-blocked-ink">
                {errorMessage(create.error)}
              </p>
            ) : null}
            <DialogFooter>
              <DialogClose render={<Button variant="outline" />} disabled={create.isPending}>
                Cancel
              </DialogClose>
              <Button type="submit" disabled={create.isPending}>
                {create.isPending ? <Spinner data-icon="inline-start" /> : null}
                Create key
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  )
}

/** Keeps the last key on screen while the dialog animates closed. */
function useLastKey(apiKey: ApiKey | null) {
  const [last, setLast] = useState(apiKey)
  if (apiKey && apiKey !== last) setLast(apiKey)
  return apiKey ?? last
}

/** Confirm, rotate, then show the replacement once. */
function RotateKeyDialog({
  apiKey,
  onClose,
  rotate,
}: {
  apiKey: ApiKey | null
  onClose: () => void
  rotate: KeyActions["rotate"]
}) {
  const k = useLastKey(apiKey)
  const [raw, setRaw] = useState<string | null>(null)

  return (
    <AlertDialog
      open={Boolean(apiKey)}
      onOpenChange={(next) => {
        if (!next && !rotate.isPending) onClose()
      }}
      onOpenChangeComplete={(isOpen) => {
        if (isOpen) return
        setRaw(null)
        rotate.reset()
      }}
    >
      <AlertDialogContent className="data-[size=default]:sm:max-w-xl">
        {raw !== null ? (
          <>
            <AlertDialogHeader>
              <AlertDialogTitle className="type-title">Copy the replacement key</AlertDialogTitle>
              <AlertDialogDescription>
                {k?.name} has a new value, and the old one stopped working. Put this one where your agent runs.
              </AlertDialogDescription>
            </AlertDialogHeader>
            {raw ? (
              <KeyReveal rawKey={raw} />
            ) : (
              <p className="type-small text-ink">The server didn’t return the new key. Rotate it again to get one you can copy.</p>
            )}
            <AlertDialogFooter>
              <AlertDialogCancel variant="default">Done</AlertDialogCancel>
            </AlertDialogFooter>
          </>
        ) : (
          <>
            <AlertDialogHeader>
              <AlertDialogTitle className="type-title">Rotate {k?.name}?</AlertDialogTitle>
              <AlertDialogDescription>
                Aegis creates a new key and deletes this one. Agents still sending{" "}
                <span className="type-mono text-ink">{k?.prefix}…</span> are refused right away, so have the new key ready
                to put in place.
              </AlertDialogDescription>
            </AlertDialogHeader>
            {rotate.error ? (
              <p role="alert" className="rounded-[10px] bg-blocked-tint px-3 py-2 type-small text-blocked-ink">
                {errorMessage(rotate.error)}
              </p>
            ) : null}
            <AlertDialogFooter>
              <AlertDialogCancel disabled={rotate.isPending}>Keep this key</AlertDialogCancel>
              <Button
                disabled={rotate.isPending || !k}
                onClick={() => k && rotate.mutate(k.id, { onSuccess: (next) => setRaw(next.rawKey ?? "") })}
              >
                {rotate.isPending ? <Spinner data-icon="inline-start" /> : null}
                Rotate key
              </Button>
            </AlertDialogFooter>
          </>
        )}
      </AlertDialogContent>
    </AlertDialog>
  )
}

function DeleteKeyDialog({
  apiKey,
  onClose,
  remove,
}: {
  apiKey: ApiKey | null
  onClose: () => void
  remove: KeyActions["remove"]
}) {
  const k = useLastKey(apiKey)
  return (
    <AlertDialog
      open={Boolean(apiKey)}
      onOpenChange={(next) => {
        if (!next && !remove.isPending) onClose()
      }}
      onOpenChangeComplete={(isOpen) => {
        if (!isOpen) remove.reset()
      }}
    >
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle className="type-title">Delete {k?.name}?</AlertDialogTitle>
          <AlertDialogDescription>
            Agents that send this key are refused from now on, and it can’t be brought back. To pause a key instead,
            turn it off.
          </AlertDialogDescription>
        </AlertDialogHeader>
        {remove.error ? (
          <p role="alert" className="rounded-[10px] bg-blocked-tint px-3 py-2 type-small text-blocked-ink">
            {errorMessage(remove.error)}
          </p>
        ) : null}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={remove.isPending}>Keep the key</AlertDialogCancel>
          <Button
            variant="destructive"
            disabled={remove.isPending || !k}
            onClick={() =>
              k &&
              remove.mutate(k.id, {
                onSuccess: () => {
                  onClose()
                  toast.add({ type: "success", title: "Key deleted", description: `${k.name} no longer works.` })
                },
              })
            }
          >
            {remove.isPending ? <Spinner data-icon="inline-start" /> : null}
            Delete key
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
