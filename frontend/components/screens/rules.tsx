"use client"

import { Code2Icon, InfoIcon, MoreHorizontalIcon, PencilIcon, PlusIcon, Trash2Icon } from "lucide-react"
import { useId, useMemo, useState } from "react"
import { AnimatePresence, motion } from "motion/react"

import { usePermissions } from "@/components/app/auth-provider"
import { ErrorState } from "@/components/app/bits"
import { PageHeader } from "@/components/app/page-header"
import { ReadingChip } from "@/components/rules/reading-chip"
import { RuleDialog } from "@/components/rules/rule-dialog"
import { ToolScopeCard } from "@/components/rules/tool-scope"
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
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { Switch } from "@/components/ui/switch"
import { toast } from "@/components/ui/toast"
import { errorMessage } from "@/lib/api"
import { usePolicies, usePolicyActions } from "@/lib/queries"
import { BUILT_IN_RULES, describeReading, readRule, sdkRuleText, withPolicySnippet } from "@/lib/rule-reading"
import type { Policy } from "@/lib/types"
import { cn } from "@/lib/utils"

/** sm and up: switch, rule, reading, actions. Shared by the header and rows. */
const COLS = "sm:grid-cols-[2rem_minmax(0,1fr)_8.75rem_2rem]"

/** Keeps the last value on screen while a dialog animates closed. */
function useLast<T>(value: T | null): T | null {
  const [last, setLast] = useState(value)
  if (value && value !== last) setLast(value)
  return value ?? last
}

export function RulesScreen() {
  const perms = usePermissions()
  const policies = usePolicies()
  const list = useMemo(() => policies.data ?? [], [policies.data])
  const onCount = list.filter((p) => p.enabled).length

  const [creating, setCreating] = useState(false)
  const [editing, setEditing] = useState<Policy | null>(null)
  const [deleting, setDeleting] = useState<Policy | null>(null)
  const edited = useLast(editing)

  return (
    <>
      <PageHeader
        title="Rules"
        description="Tell your agents in plain English what they must never do and what needs a person first. Aegis checks each request against every rule that’s on."
        actions={
          perms.canEdit && list.length > 0 ? (
            <Button onClick={() => setCreating(true)}>
              <PlusIcon data-icon="inline-start" aria-hidden="true" />
              Write a rule
            </Button>
          ) : null
        }
      />

      <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-12">
        <div className="flex min-w-0 flex-col gap-4 lg:col-span-8">
          <RulesCard
            policies={policies}
            list={list}
            onCount={onCount}
            canEdit={perms.canEdit}
            isAdmin={perms.isAdmin}
            onCreate={() => setCreating(true)}
            onEdit={setEditing}
            onDelete={setDeleting}
          />
          <ToolScopeCard />
        </div>

        <aside className="flex min-w-0 flex-col gap-4 lg:col-span-4" aria-label="About rules">
          <ReadingGuide />
          <WhereRulesApply />
          <BuiltInRules list={list} ready={policies.isSuccess} anyOn={onCount > 0} canEdit={perms.canEdit} />
        </aside>
      </div>

      {perms.canEdit ? (
        <>
          <RuleDialog open={creating} onOpenChange={setCreating} firstOn={policies.isSuccess && onCount === 0} />
          <RuleDialog
            open={Boolean(editing)}
            onOpenChange={(open) => {
              if (!open) setEditing(null)
            }}
            rule={edited}
          />
        </>
      ) : null}
      {perms.isAdmin ? <DeleteRuleDialog rule={deleting} onClose={() => setDeleting(null)} /> : null}
    </>
  )
}

function RulesCard({
  policies,
  list,
  onCount,
  canEdit,
  isAdmin,
  onCreate,
  onEdit,
  onDelete,
}: {
  policies: ReturnType<typeof usePolicies>
  list: Policy[]
  onCount: number
  canEdit: boolean
  isAdmin: boolean
  onCreate: () => void
  onEdit: (p: Policy) => void
  onDelete: (p: Policy) => void
}) {
  const headingId = useId()
  const { update } = usePolicyActions()

  const toggle = (p: Policy, on: boolean) =>
    update.mutate(
      { id: p.id, enabled: on },
      {
        onSuccess: () =>
          toast.add({
            type: "success",
            title: on ? "Rule turned on" : "Rule turned off",
            description: on ? "Agents pick it up the next time they start." : "Agents drop it the next time they start.",
          }),
        onError: (err) =>
          toast.add({
            type: "error",
            title: on ? "Couldn’t turn the rule on" : "Couldn’t turn the rule off",
            description: errorMessage(err),
          }),
      }
    )

  const copyAsCode = async (p: Policy) => {
    try {
      await navigator.clipboard.writeText(withPolicySnippet(sdkRuleText(p.name, p.description)))
      toast.add({
        type: "success",
        title: "Copied as code",
        description: "Add it to one agent’s setup to give that agent this rule.",
      })
    } catch {
      toast.add({ type: "error", title: "Couldn’t copy the rule", description: "The browser blocked the clipboard." })
    }
  }

  return (
    <section aria-labelledby={headingId} className="card-live flex min-w-0 flex-col rounded-[16px] bg-surface ring-1 ring-hairline">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 p-5 sm:p-6">
        <h2 id={headingId} className="type-title text-ink">
          Workspace rules
        </h2>
        {list.length > 0 ? (
          <p className="type-small text-muted-ink tabular-nums">
            {onCount} of {list.length} on
          </p>
        ) : null}
      </div>

      {policies.isPending ? (
        <div className="flex flex-col gap-2 px-5 pb-5 sm:px-6 sm:pb-6" aria-busy="true">
          {Array.from({ length: 4 }, (_, i) => (
            <Skeleton key={i} className="h-14 rounded-[10px]" />
          ))}
        </div>
      ) : policies.error ? (
        <div className="px-5 pb-5 sm:px-6 sm:pb-6">
          <ErrorState error={policies.error} onRetry={() => void policies.refetch()} title="Couldn’t load the rules" />
        </div>
      ) : list.length === 0 ? (
        <Empty className="rounded-none border-t border-solid border-hairline">
          <EmptyHeader>
            <EmptyTitle className="type-title">No rules yet</EmptyTitle>
            <EmptyDescription>
              Write what your agents must never do, or what needs a person first. Until a rule is on, agents use the
              built-in rules.
            </EmptyDescription>
          </EmptyHeader>
          <EmptyContent>
            {canEdit ? (
              <Button onClick={onCreate}>
                <PlusIcon data-icon="inline-start" aria-hidden="true" />
                Write a rule
              </Button>
            ) : (
              <p className="type-small text-muted-ink">Your role can read rules. Ask a member or an admin to write one.</p>
            )}
          </EmptyContent>
        </Empty>
      ) : (
        <>
          <div
            aria-hidden="true"
            className={cn(
              "hidden items-center gap-x-4 border-y border-hairline bg-surface-2 px-6 py-2 type-small text-muted-ink sm:grid",
              COLS
            )}
          >
            <span>On</span>
            <span>Rule</span>
            <span>Reads as</span>
            <span />
          </div>
          <ul className="flex flex-col divide-y divide-hairline border-t border-hairline sm:border-t-0">
            <AnimatePresence initial={false} mode="popLayout">
            {list.map((p) => (
              <RuleRow
                key={p.id}
                rule={p}
                canEdit={canEdit}
                isAdmin={isAdmin}
                busy={update.isPending && update.variables?.id === p.id}
                onToggle={(on) => toggle(p, on)}
                onEdit={() => onEdit(p)}
                onCopy={() => void copyAsCode(p)}
                onDelete={() => onDelete(p)}
              />
            ))}
            </AnimatePresence>
          </ul>
        </>
      )}

      {!canEdit && list.length > 0 ? (
        <p className="border-t border-hairline px-5 py-3.5 type-small text-muted-ink sm:px-6">
          Your role can read rules. Ask a member or an admin to change them.
        </p>
      ) : canEdit && !isAdmin && list.length > 0 ? (
        <p className="border-t border-hairline px-5 py-3.5 type-small text-muted-ink sm:px-6">
          Only an admin can delete a rule. To stop one, turn it off.
        </p>
      ) : null}
    </section>
  )
}

function RuleRow({
  rule,
  canEdit,
  isAdmin,
  busy,
  onToggle,
  onEdit,
  onCopy,
  onDelete,
}: {
  rule: Policy
  canEdit: boolean
  isAdmin: boolean
  busy: boolean
  onToggle: (on: boolean) => void
  onEdit: () => void
  onCopy: () => void
  onDelete: () => void
}) {
  const nameId = useId()
  const reading = useMemo(() => readRule(sdkRuleText(rule.name, rule.description)), [rule.name, rule.description])
  const off = !rule.enabled

  return (
    // a new rule drops in, a deleted one fades out and the rows below close up; off rules dim
    <motion.li
      layout="position"
      initial={{ opacity: 0, y: -8 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, transition: { duration: 0.18 } }}
      transition={{ duration: 0.45, ease: [0.16, 1, 0.3, 1] }}
      className={cn("grid grid-cols-[2rem_minmax(0,1fr)_2rem] items-start gap-x-4 gap-y-2 px-5 py-4 sm:px-6", COLS)}
    >
      <div className="col-start-1 row-start-1 flex h-6 items-center">
        <Switch
          checked={rule.enabled}
          disabled={!canEdit || busy}
          onCheckedChange={(next) => onToggle(next)}
          aria-labelledby={nameId}
        />
      </div>

      <div className="col-start-2 row-start-1 flex min-w-0 flex-col gap-1">
        <p id={nameId} className={cn("type-body font-medium break-words", off ? "text-muted-ink" : "text-ink")}>
          {rule.name}
        </p>
        {rule.description ? <p className="type-small break-words text-muted-ink">{rule.description}</p> : null}
      </div>

      <div className="col-start-2 row-start-2 sm:col-start-3 sm:row-start-1 sm:pt-0.5">
        <ReadingChip action={reading.action} off={off} title={describeReading(reading)} />
      </div>

      {reading.hint ? (
        <p className="col-start-2 row-start-3 flex items-start gap-2 rounded-[10px] bg-surface-2 px-3 py-2 type-small text-body sm:row-start-2">
          <InfoIcon aria-hidden="true" className="mt-0.5 size-3.5 shrink-0 text-muted-ink" />
          <span>{reading.hint}</span>
        </p>
      ) : null}

      <div className="col-start-3 row-start-1 flex justify-end sm:col-start-4">
        <DropdownMenu>
          <DropdownMenuTrigger
            render={
              <Button
                variant="ghost"
                size="icon-sm"
                aria-label="Rule options"
                aria-describedby={nameId}
                disabled={busy}
                focusableWhenDisabled
              />
            }
          >
            {busy ? <Spinner /> : <MoreHorizontalIcon aria-hidden="true" />}
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-44">
            <DropdownMenuGroup>
              {canEdit ? (
                <DropdownMenuItem onClick={onEdit}>
                  <PencilIcon aria-hidden="true" />
                  Edit rule
                </DropdownMenuItem>
              ) : null}
              <DropdownMenuItem onClick={onCopy}>
                <Code2Icon aria-hidden="true" />
                Copy as code
              </DropdownMenuItem>
            </DropdownMenuGroup>
            {isAdmin ? (
              <>
                <DropdownMenuSeparator />
                <DropdownMenuGroup>
                  <DropdownMenuItem variant="destructive" onClick={onDelete}>
                    <Trash2Icon aria-hidden="true" />
                    Delete rule
                  </DropdownMenuItem>
                </DropdownMenuGroup>
              </>
            ) : null}
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
    </motion.li>
  )
}

/** The words Aegis looks for, beside the chips they produce. */
function ReadingGuide() {
  const headingId = useId()
  return (
    <section aria-labelledby={headingId} className="card-live flex flex-col gap-4 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-6">
      <div className="flex flex-col gap-1">
        <h2 id={headingId} className="type-title text-ink">
          How Aegis reads a rule
        </h2>
        <p className="type-small text-muted-ink">It looks for a few words, not the meaning of the whole sentence.</p>
      </div>
      <dl className="flex flex-col gap-4">
        <div className="flex flex-col items-start gap-1.5">
          <dt>
            <ReadingChip action="block" />
          </dt>
          <dd className="type-small text-body">
            &ldquo;Never&rdquo;, &ldquo;block&rdquo;, &ldquo;must not&rdquo; or &ldquo;do not allow&rdquo;. Matching calls
            are refused.
          </dd>
        </div>
        <div className="flex flex-col items-start gap-1.5">
          <dt>
            <ReadingChip action="hold" />
          </dt>
          <dd className="type-small text-body">
            &ldquo;Approval&rdquo;, &ldquo;review&rdquo; or &ldquo;confirm&rdquo;. Matching calls wait in Approvals until
            a person decides.
          </dd>
        </div>
        <div className="flex flex-col items-start gap-1.5">
          <dt>
            <ReadingChip action="unclear" />
          </dt>
          <dd className="type-small text-body">
            Neither. Phrases like &ldquo;ask first&rdquo; or &ldquo;don&rsquo;t&rdquo; aren&rsquo;t enough on their own.
          </dd>
        </div>
        <div className="flex flex-col items-start gap-1.5">
          <dt className="type-small font-medium text-ink">An amount</dt>
          <dd className="type-small text-body">
            &ldquo;Over $500&rdquo; or &ldquo;more than 100&rdquo; makes the rule a money limit. It then checks only
            calls that move more than that.
          </dd>
        </div>
      </dl>
    </section>
  )
}

function WhereRulesApply() {
  const headingId = useId()
  return (
    <section aria-labelledby={headingId} className="card-live flex flex-col gap-3 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-6">
      <h2 id={headingId} className="type-title text-ink">
        Where rules apply
      </h2>
      <p className="type-small text-body">
        Every rule that’s on reaches each agent in this workspace set up with{" "}
        <code className="type-mono break-words text-ink">.with_hitl(&quot;dashboard&quot;)</code>, as in a project’s
        quickstart.
      </p>
      <p className="type-small text-body">An agent loads the rules when it starts, so restart it after a change.</p>
      <p className="type-small text-muted-ink">
        To give a single agent a rule, copy the rule as code and add it to that agent.
      </p>
    </section>
  )
}

/**
 * The SDK’s own rules, used by an agent with no rules in its code until a
 * workspace rule is on. Each can be kept by adding it here.
 */
function BuiltInRules({
  list,
  ready,
  anyOn,
  canEdit,
}: {
  list: Policy[]
  ready: boolean
  anyOn: boolean
  canEdit: boolean
}) {
  const headingId = useId()
  const { create } = usePolicyActions()
  const have = useMemo(
    () => new Set(list.map((p) => sdkRuleText(p.name, p.description).toLowerCase())),
    [list]
  )

  const add = (text: string) =>
    create.mutate(
      { name: text, description: "", scope: "global" },
      {
        onSuccess: () =>
          toast.add({ type: "success", title: "Rule added", description: "Agents pick it up the next time they start." }),
        onError: (err) => toast.add({ type: "error", title: "Couldn’t add the rule", description: errorMessage(err) }),
      }
    )

  return (
    <section aria-labelledby={headingId} className="card-live flex flex-col gap-4 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-6">
      <div className="flex flex-col gap-1">
        <h2 id={headingId} className="type-title text-ink">
          Built-in rules
        </h2>
        <p className="type-small text-muted-ink">
          {anyOn ? (
            <>
              Your rules replace these for agents with no <code className="type-mono text-ink">.with_policy()</code> of
              their own. Add any you want to keep.
            </>
          ) : (
            <>
              Agents with no <code className="type-mono text-ink">.with_policy()</code> of their own follow these until
              a rule here is on.
            </>
          )}
        </p>
      </div>
      <ul className="flex flex-col divide-y divide-hairline">
        {BUILT_IN_RULES.map((text) => {
          const added = have.has(text.toLowerCase())
          const adding = create.isPending && create.variables?.name === text
          return (
            <li key={text} className="flex flex-col gap-2.5 py-3.5 first:pt-0 last:pb-0">
              <p className="type-small text-ink">{text}</p>
              <div className="flex min-h-8 items-center justify-between gap-3">
                <ReadingChip action={readRule(text).action} />
                {added ? (
                  <span className="type-small text-muted-ink">In your rules</span>
                ) : canEdit && ready ? (
                  <Button variant="outline" size="sm" disabled={adding} onClick={() => add(text)}>
                    {adding ? <Spinner data-icon="inline-start" /> : <PlusIcon data-icon="inline-start" aria-hidden="true" />}
                    Add rule
                  </Button>
                ) : null}
              </div>
            </li>
          )
        })}
      </ul>
    </section>
  )
}

function DeleteRuleDialog({ rule, onClose }: { rule: Policy | null; onClose: () => void }) {
  const r = useLast(rule)
  const { remove } = usePolicyActions()
  return (
    <AlertDialog
      open={Boolean(rule)}
      onOpenChange={(next) => {
        if (!next && !remove.isPending) onClose()
      }}
      onOpenChangeComplete={(isOpen) => {
        if (!isOpen) remove.reset()
      }}
    >
      <AlertDialogContent className="data-[size=default]:sm:max-w-lg">
        <AlertDialogHeader>
          <AlertDialogTitle className="type-title">Delete this rule?</AlertDialogTitle>
          <AlertDialogDescription>
            Agents drop it the next time they start, and it can’t be brought back. To pause it instead, turn it off.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <p className="rounded-[12px] bg-surface-2 px-4 py-3 type-small break-words text-ink ring-1 ring-hairline">
          {r?.name}
        </p>
        {remove.error ? (
          <p role="alert" className="rounded-[10px] bg-blocked-tint px-3 py-2 type-small text-blocked-ink">
            {errorMessage(remove.error)}
          </p>
        ) : null}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={remove.isPending}>Keep the rule</AlertDialogCancel>
          <Button
            variant="destructive"
            disabled={remove.isPending || !r}
            onClick={() =>
              r &&
              remove.mutate(r.id, {
                onSuccess: () => {
                  onClose()
                  toast.add({ type: "success", title: "Rule deleted", description: "Agents drop it the next time they start." })
                },
              })
            }
          >
            {remove.isPending ? <Spinner data-icon="inline-start" /> : null}
            Delete rule
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
