"use client"

import { useMutation } from "@tanstack/react-query"
import { LogOutIcon, MonitorIcon, MoonIcon, SunIcon } from "lucide-react"
import { useId, useSyncExternalStore } from "react"

import { useAuth } from "@/components/app/auth-provider"
import { Fact } from "@/components/app/bits"
import { PageHeader } from "@/components/app/page-header"
import { Segmented } from "@/components/app/segmented"
import { SsoCard, WorkspaceCard } from "@/components/settings/workspace"
import { TwoStepCard } from "@/components/settings/two-step"
import { StatusChip } from "@/components/status-chip"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { toast } from "@/components/ui/toast"
import { api, errorMessage } from "@/lib/api"
import { useThemeChange } from "@/lib/theme-transition"

const CARD = "card-live flex min-w-0 flex-col gap-5 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-6"

export function SettingsScreen() {
  const { workspace, permissions } = useAuth()

  return (
    <>
      <PageHeader title="Settings" description="Your account, how you sign in, and the workspace you have open." />
      <div className="flex max-w-3xl flex-col gap-4 pb-10">
        <ProfileCard />
        <TwoStepCard />
        {workspace ? <WorkspaceCard workspace={workspace} /> : null}
        {workspace && permissions.isAdmin ? <SsoCard workspaceId={workspace.workspace_id} /> : null}
        <AppearanceCard />
        <SignOutCard />
      </div>
    </>
  )
}

function ProfileCard() {
  const { user } = useAuth()
  const id = useId()

  const resend = useMutation({
    mutationFn: () => api.post("/auth/resend-verification", { email: user?.email }, { quiet: true }),
    onSuccess: () => toast.add({ type: "success", title: "Check your inbox", description: `We sent a new link to ${user?.email}.` }),
    onError: (err) => toast.add({ type: "error", title: "Couldn’t send the email", description: errorMessage(err) }),
  })
  const reset = useMutation({
    mutationFn: () => api.post("/auth/forgot-password", { email: user?.email }, { quiet: true }),
    onSuccess: () => toast.add({ type: "success", title: "Check your inbox", description: "We sent a link to choose a new password." }),
    onError: (err) => toast.add({ type: "error", title: "Couldn’t send the email", description: errorMessage(err) }),
  })

  if (!user) return null

  return (
    <section aria-labelledby={`${id}-title`} className={CARD}>
      <h2 id={`${id}-title`} className="type-title text-ink">
        Profile
      </h2>
      <dl className="divide-y divide-hairline">
        <Fact label="Name">{user.name}</Fact>
        <Fact label="Email">
          <span className="flex flex-wrap items-center gap-2">
            {user.email}
            <StatusChip tone={user.isVerified ? "signal" : "held"}>{user.isVerified ? "Verified" : "Not verified"}</StatusChip>
          </span>
        </Fact>
      </dl>
      <div className="flex flex-wrap gap-2">
        {!user.isVerified ? (
          <Button variant="outline" onClick={() => resend.mutate()} disabled={resend.isPending}>
            {resend.isPending ? <Spinner data-icon="inline-start" /> : null}
            Resend verification email
          </Button>
        ) : null}
        <Button variant="outline" onClick={() => reset.mutate()} disabled={reset.isPending}>
          {reset.isPending ? <Spinner data-icon="inline-start" /> : null}
          Email me a password reset link
        </Button>
      </div>
    </section>
  )
}

const THEMES = [
  { value: "light", label: <span className="flex items-center gap-1.5"><SunIcon className="size-4" aria-hidden="true" />Light</span> },
  { value: "dark", label: <span className="flex items-center gap-1.5"><MoonIcon className="size-4" aria-hidden="true" />Dark</span> },
  { value: "system", label: <span className="flex items-center gap-1.5"><MonitorIcon className="size-4" aria-hidden="true" />Match the system</span> },
] as const

const subscribe = () => () => {}

function AppearanceCard() {
  const id = useId()
  const { theme, change } = useThemeChange()
  // next-themes only knows the stored theme on the client.
  const mounted = useSyncExternalStore(subscribe, () => true, () => false)

  return (
    <section aria-labelledby={`${id}-title`} className={CARD}>
      <div className="flex flex-wrap items-center justify-between gap-4">
        <h2 id={`${id}-title`} className="type-title text-ink">
          Appearance
        </h2>
        <Segmented
          label="Theme"
          size="md"
          value={mounted ? ((theme ?? "system") as "light" | "dark" | "system") : "system"}
          onValueChange={(v) => change(v)}
          options={THEMES}
        />
      </div>
    </section>
  )
}

function SignOutCard() {
  const { signOut } = useAuth()
  return (
    <section className={`${CARD} sm:flex-row sm:items-center sm:justify-between`} aria-label="Sign out">
      <p className="type-small text-muted-ink">Sign out of Aegis on this device.</p>
      <Button variant="outline" onClick={() => void signOut()}>
        <LogOutIcon data-icon="inline-start" aria-hidden="true" />
        Sign out
      </Button>
    </section>
  )
}
