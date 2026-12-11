"use client"

import { useId } from "react"

import { Field, FieldDescription, FieldError, FieldGroup, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Textarea } from "@/components/ui/textarea"
import { ENVIRONMENTS, PROVIDERS, providerOf } from "@/lib/projects"
import type { Project } from "@/lib/types"
import { cn } from "@/lib/utils"

export interface ProjectInput {
  name: string
  description: string
  environment: string
  provider: string
}

export const EMPTY_PROJECT: ProjectInput = { name: "", description: "", environment: "development", provider: "OpenAI" }

export function projectInputOf(p: Project): ProjectInput {
  const env = ENVIRONMENTS.some((e) => e.value === p.environment) ? p.environment : "development"
  return { name: p.name, description: p.description, environment: env, provider: providerOf(p.provider).value }
}

/** Fields sit on a dialog surface, so they take the canvas-free control style. */
const CONTROL = "h-9 border-hairline-strong bg-surface dark:bg-surface data-[size=default]:h-9"

const ENV_ITEMS = ENVIRONMENTS.map((e) => ({ value: e.value as string, label: e.label as string }))
const PROVIDER_ITEMS = PROVIDERS.map((p) => ({ value: p.value as string, label: p.value as string }))

/** Name, purpose, environment and model provider: shared by create and edit. */
export function ProjectFields({
  value,
  onChange,
  disabled = false,
  nameError,
}: {
  value: ProjectInput
  onChange: (next: ProjectInput) => void
  disabled?: boolean
  /** Shown under the name, which is then marked invalid. */
  nameError?: string
}) {
  const id = useId()
  const set = (patch: Partial<ProjectInput>) => onChange({ ...value, ...patch })
  return (
    <FieldGroup className="gap-5">
      <Field data-invalid={nameError ? true : undefined}>
        <FieldLabel htmlFor={`${id}-name`}>Name</FieldLabel>
        <Input
          id={`${id}-name`}
          value={value.name}
          onChange={(e) => set({ name: e.target.value })}
          maxLength={64}
          autoComplete="off"
          spellCheck={false}
          placeholder="support-agent"
          disabled={disabled}
          aria-invalid={nameError ? true : undefined}
          aria-describedby={`${id}-name-help`}
          className={CONTROL}
        />
        {nameError ? (
          <FieldError id={`${id}-name-help`}>{nameError}</FieldError>
        ) : (
          <FieldDescription id={`${id}-name-help`}>
            Use the agent’s name. It labels every request the agent sends.
          </FieldDescription>
        )}
      </Field>
      <Field>
        <FieldLabel htmlFor={`${id}-description`}>
          What it does <span className="font-normal text-muted-ink">(optional)</span>
        </FieldLabel>
        <Textarea
          id={`${id}-description`}
          value={value.description}
          onChange={(e) => set({ description: e.target.value })}
          rows={2}
          maxLength={200}
          placeholder="Answers support tickets and issues refunds."
          disabled={disabled}
          className="border-hairline-strong bg-surface dark:bg-surface"
        />
      </Field>
      <div className="grid gap-5 sm:grid-cols-2">
        <Field>
          <FieldLabel htmlFor={`${id}-environment`}>Environment</FieldLabel>
          <Select
            items={ENV_ITEMS}
            value={value.environment}
            onValueChange={(v) => v && set({ environment: String(v) })}
            disabled={disabled}
          >
            <SelectTrigger id={`${id}-environment`} className={cn(CONTROL, "w-full")}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {ENV_ITEMS.map((e) => (
                <SelectItem key={e.value} value={e.value}>
                  {e.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
        <Field>
          <FieldLabel htmlFor={`${id}-provider`}>Model provider</FieldLabel>
          <Select
            items={PROVIDER_ITEMS}
            value={value.provider}
            onValueChange={(v) => v && set({ provider: String(v) })}
            disabled={disabled}
          >
            <SelectTrigger id={`${id}-provider`} className={cn(CONTROL, "w-full")}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {PROVIDER_ITEMS.map((p) => (
                <SelectItem key={p.value} value={p.value}>
                  {p.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
      </div>
    </FieldGroup>
  )
}
