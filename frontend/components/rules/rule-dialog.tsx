"use client"

import { useId, useState } from "react"

import { ReadingChip } from "@/components/rules/reading-chip"
import { Button } from "@/components/ui/button"
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Field, FieldDescription, FieldError, FieldGroup, FieldLabel } from "@/components/ui/field"
import { Spinner } from "@/components/ui/spinner"
import { Textarea } from "@/components/ui/textarea"
import { toast } from "@/components/ui/toast"
import { errorMessage } from "@/lib/api"
import { usePolicyActions } from "@/lib/queries"
import { describeReading, oneLine, readRule, sdkRuleText } from "@/lib/rule-reading"
import type { Policy } from "@/lib/types"

/** Fields sit on a dialog surface, so they take the canvas-free control style. */
const CONTROL = "border-hairline-strong bg-surface dark:bg-surface"

/**
 * Write a rule, or reword one, while Aegis's reading of it updates underneath.
 */
export function RuleDialog({
  open,
  onOpenChange,
  rule,
  firstOn = false,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** The rule to reword; leave out to write a new one. */
  rule?: Policy | null
  /** No rule is on yet, so this one takes the built-in rules' place for some agents. */
  firstOn?: boolean
}) {
  const id = useId()
  const { create, update } = usePolicyActions()
  const save = rule ? update : create
  const [name, setName] = useState(rule?.name ?? "")
  const [details, setDetails] = useState(rule?.description ?? "")
  const [nameError, setNameError] = useState<string>()

  // Start from the rule’s current words each time the dialog opens.
  const [wasOpen, setWasOpen] = useState(open)
  if (open !== wasOpen) {
    setWasOpen(open)
    if (open) {
      setName(rule?.name ?? "")
      setDetails(rule?.description ?? "")
      setNameError(undefined)
    }
  }

  const text = sdkRuleText(oneLine(name), oneLine(details))
  const reading = readRule(text)

  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    const n = oneLine(name)
    const d = oneLine(details)
    if (!n) {
      setNameError("Write the rule as one sentence.")
      return
    }
    if (rule) {
      if (n === rule.name && d === rule.description) {
        onOpenChange(false)
        return
      }
      update.mutate(
        { id: rule.id, name: n, description: d },
        {
          onSuccess: () => {
            onOpenChange(false)
            toast.add({ type: "success", title: "Rule saved", description: "Agents pick up the new wording the next time they start." })
          },
        }
      )
      return
    }
    create.mutate(
      { name: n, description: d, scope: "global" },
      {
        onSuccess: () => {
          onOpenChange(false)
          toast.add({ type: "success", title: "Rule added", description: "Agents pick it up the next time they start." })
        },
      }
    )
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!save.isPending) onOpenChange(next)
      }}
      onOpenChangeComplete={(isOpen) => {
        if (!isOpen) save.reset()
      }}
    >
      <DialogContent className="sm:max-w-xl">
        <form onSubmit={submit} noValidate className="grid gap-6">
          <DialogHeader>
            <DialogTitle className="type-title">{rule ? "Edit rule" : "Write a rule"}</DialogTitle>
            <DialogDescription>Say what your agents must never do, or what needs a person first.</DialogDescription>
          </DialogHeader>

          <FieldGroup className="gap-5">
            <Field data-invalid={nameError ? true : undefined}>
              <FieldLabel htmlFor={`${id}-rule`}>Rule</FieldLabel>
              <Textarea
                id={`${id}-rule`}
                value={name}
                onChange={(e) => {
                  setName(e.target.value)
                  if (nameError && e.target.value.trim()) setNameError(undefined)
                }}
                onKeyDown={(e) => {
                  // One sentence: Enter saves rather than starting a new line.
                  if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                    e.preventDefault()
                    e.currentTarget.form?.requestSubmit()
                  }
                }}
                rows={2}
                maxLength={300}
                enterKeyHint="done"
                placeholder="Never refund more than $500 without approval"
                disabled={save.isPending}
                aria-invalid={nameError ? true : undefined}
                aria-describedby={`${id}-rule-help`}
                className={CONTROL}
              />
              {nameError ? (
                <FieldError id={`${id}-rule-help`}>{nameError}</FieldError>
              ) : (
                <FieldDescription id={`${id}-rule-help`}>
                  One sentence. Aegis looks for words like &ldquo;never&rdquo;, &ldquo;block&rdquo; and &ldquo;approval&rdquo;.
                </FieldDescription>
              )}
            </Field>
            <Field>
              <FieldLabel htmlFor={`${id}-details`}>
                Details <span className="font-normal text-muted-ink">(optional)</span>
              </FieldLabel>
              <Textarea
                id={`${id}-details`}
                value={details}
                onChange={(e) => setDetails(e.target.value)}
                rows={2}
                maxLength={500}
                placeholder="Applies to issue_refund. A finance approver decides."
                disabled={save.isPending}
                aria-describedby={`${id}-details-help`}
                className={CONTROL}
              />
              <FieldDescription id={`${id}-details-help`}>Aegis reads these together with the rule.</FieldDescription>
            </Field>
          </FieldGroup>

          <div
            aria-live="polite"
            aria-atomic="true"
            className="flex flex-col gap-2 rounded-[12px] bg-surface-2 p-4 ring-1 ring-hairline"
          >
            <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
              <span className="type-small text-muted-ink">How Aegis reads it</span>
              {text ? <ReadingChip action={reading.action} /> : null}
            </div>
            <p className="type-small text-ink">
              {text ? describeReading(reading) : "Write the rule to see what Aegis will do with it."}
            </p>
            {text && reading.hint ? <p className="type-small text-body">{reading.hint}</p> : null}
          </div>

          {firstOn && !rule ? (
            <p className="type-small text-muted-ink">
              No rule is on yet. Once this one is, agents with no{" "}
              <code className="type-mono text-ink">.with_policy()</code> of their own follow your rules instead of the
              built-in ones.
            </p>
          ) : null}

          {save.error ? (
            <p role="alert" className="rounded-[10px] bg-blocked-tint px-3 py-2 type-small text-blocked-ink">
              {errorMessage(save.error)}
            </p>
          ) : null}

          <DialogFooter>
            <DialogClose render={<Button variant="outline" />} disabled={save.isPending}>
              Cancel
            </DialogClose>
            <Button type="submit" disabled={save.isPending}>
              {save.isPending ? <Spinner data-icon="inline-start" /> : null}
              {rule ? "Save changes" : "Add rule"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
