"use client"

import { useRouter } from "next/navigation"
import { useState } from "react"

import { KeyReveal } from "@/components/projects/key-reveal"
import { EMPTY_PROJECT, ProjectFields, type ProjectInput } from "@/components/projects/project-form"
import { Button } from "@/components/ui/button"
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Spinner } from "@/components/ui/spinner"
import { errorMessage } from "@/lib/api"
import { useCreateProject } from "@/lib/queries"
import type { Project } from "@/lib/types"

/**
 * Two steps in one dialog: the project’s details, then its first API key,
 * shown once. Outside presses can’t close the key step, so a stray click
 * never loses the key.
 */
export function CreateProjectDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const router = useRouter()
  const create = useCreateProject()
  const [input, setInput] = useState<ProjectInput>(EMPTY_PROJECT)
  const [nameError, setNameError] = useState<string>()
  const [created, setCreated] = useState<{ project: Project; key: string } | null>(null)

  const reset = () => {
    setInput(EMPTY_PROJECT)
    setNameError(undefined)
    setCreated(null)
    create.reset()
  }

  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    const name = input.name.trim()
    if (!name) {
      setNameError("Give the project a name.")
      return
    }
    setNameError(undefined)
    create.mutate(
      { name, description: input.description.trim(), environment: input.environment, provider: input.provider },
      { onSuccess: ({ project, defaultKey }) => setCreated({ project, key: defaultKey }) }
    )
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!create.isPending) onOpenChange(next)
      }}
      onOpenChangeComplete={(isOpen) => {
        if (!isOpen) reset()
      }}
      disablePointerDismissal={Boolean(created) || create.isPending}
    >
      {/* xl, so a 43-character key fits on one line beside its copy button */}
      <DialogContent className="gap-6 sm:max-w-xl" showCloseButton={!created}>
        {created ? (
          <>
            <DialogHeader>
              <DialogTitle className="type-title">{created.project.name} is ready</DialogTitle>
              <DialogDescription>
                {created.key
                  ? "Here is its API key. Your agent sends it with every request, so Aegis knows which project the request belongs to."
                  : "Open the project to create its API key. Your agent sends the key with every request."}
              </DialogDescription>
            </DialogHeader>
            {created.key ? <KeyReveal rawKey={created.key} /> : null}
            <DialogFooter>
              <DialogClose render={<Button variant="outline" />}>Done</DialogClose>
              <Button
                onClick={() => {
                  onOpenChange(false)
                  router.push(`/dashboard/projects/${encodeURIComponent(created.project.id)}`)
                }}
              >
                Open the project
              </Button>
            </DialogFooter>
          </>
        ) : (
          <form onSubmit={submit} noValidate className="grid gap-6">
            <DialogHeader>
              <DialogTitle className="type-title">Create a project</DialogTitle>
              <DialogDescription>
                A project is one agent. You get an API key for it on the next step.
              </DialogDescription>
            </DialogHeader>
            <ProjectFields
              value={input}
              onChange={(next) => {
                setInput(next)
                if (nameError && next.name.trim()) setNameError(undefined)
              }}
              disabled={create.isPending}
              nameError={nameError}
            />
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
                Create project
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  )
}
