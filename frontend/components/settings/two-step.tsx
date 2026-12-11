"use client"

import { useMutation } from "@tanstack/react-query"
import { useId, useRef, useState } from "react"

import { useAuth } from "@/components/app/auth-provider"
import { CopyButton } from "@/components/app/bits"
import { StatusChip } from "@/components/status-chip"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { InputOTP, InputOTPGroup, InputOTPSlot } from "@/components/ui/input-otp"
import { Spinner } from "@/components/ui/spinner"
import { toast } from "@/components/ui/toast"
import { ApiError, api, errorMessage } from "@/lib/api"

const CONTROL = "border-hairline-strong bg-surface dark:bg-surface"

interface Enrollment {
  secret: string
  otpauth_uri: string
  recovery_codes: string[]
}

/** Turn two-step sign-in on or off. The key and recovery codes are shown once. */
export function TwoStepCard() {
  const { user, refreshUser } = useAuth()
  const [enrollment, setEnrollment] = useState<Enrollment | null>(null)
  const [enrolling, setEnrolling] = useState(false)
  const [disabling, setDisabling] = useState(false)

  const start = useMutation({
    mutationFn: () => api.post<Enrollment>("/auth/mfa/enroll", undefined, { quiet: true }),
    onSuccess: (data) => {
      setEnrollment(data)
      setEnrolling(true)
    },
    onError: (err) => toast.add({ type: "error", title: "Couldn’t start setup", description: errorMessage(err) }),
  })

  const on = Boolean(user?.mfaEnabled)

  return (
    <section aria-labelledby="two-step-title" className="card-live flex flex-col gap-4 rounded-[16px] bg-surface p-5 ring-1 ring-hairline sm:p-6">
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
        <div className="flex max-w-[56ch] flex-col gap-1">
          <div className="flex items-center gap-3">
            <h2 id="two-step-title" className="type-title text-ink">
              Two-step sign-in
            </h2>
            <StatusChip tone={on ? "signal" : "muted"}>{on ? "On" : "Off"}</StatusChip>
          </div>
          <p className="type-small text-muted-ink">
            {on
              ? "Signing in asks for a 6-digit code from your authenticator app after your password."
              : "Ask for a 6-digit code from an authenticator app when you sign in, so a stolen password isn’t enough."}
          </p>
        </div>
        {on ? (
          <Button variant="outline" onClick={() => setDisabling(true)}>
            Turn off two-step sign-in
          </Button>
        ) : (
          <Button onClick={() => start.mutate()} disabled={start.isPending}>
            {start.isPending ? <Spinner data-icon="inline-start" /> : null}
            Set up two-step sign-in
          </Button>
        )}
      </div>

      <EnrollDialog
        open={enrolling}
        onOpenChange={setEnrolling}
        enrollment={enrollment}
        onDone={async () => {
          setEnrolling(false)
          await refreshUser()
          toast.add({ type: "success", title: "Two-step sign-in is on", description: "Your next sign-in asks for a code." })
        }}
      />
      <DisableDialog
        open={disabling}
        onOpenChange={setDisabling}
        onDone={async () => {
          setDisabling(false)
          await refreshUser()
          toast.add({ type: "success", title: "Two-step sign-in is off" })
        }}
      />
    </section>
  )
}

function groupKey(secret: string) {
  return secret.match(/.{1,4}/g)?.join(" ") ?? secret
}

function EnrollDialog({
  open,
  onOpenChange,
  enrollment,
  onDone,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  enrollment: Enrollment | null
  onDone: () => void
}) {
  const id = useId()
  const [step, setStep] = useState<"key" | "code">("key")
  const [saved, setSaved] = useState(false)
  const [code, setCode] = useState("")
  const otpRef = useRef<HTMLInputElement>(null)

  const verify = useMutation({
    mutationFn: (c: string) => api.post("/auth/mfa/verify", { code: c }, { quiet: true }),
    onSuccess: onDone,
    onError: () => {
      setCode("")
      // The button that had focus is disabled while it checks; put focus back on the field.
      window.setTimeout(() => otpRef.current?.focus(), 0)
    },
  })

  const reset = () => {
    setStep("key")
    setSaved(false)
    setCode("")
    verify.reset()
  }

  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    if (code.length === 6 && !verify.isPending) verify.mutate(code)
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!verify.isPending) onOpenChange(next)
      }}
      onOpenChangeComplete={(isOpen) => {
        if (!isOpen) reset()
      }}
    >
      <DialogContent className="sm:max-w-lg">
        {enrollment && step === "key" ? (
          <div className="grid gap-5">
            <DialogHeader>
              <DialogTitle className="type-title">Add Aegis to your authenticator app</DialogTitle>
              <DialogDescription>
                Enter this key in Google Authenticator, 1Password or any app that makes 6-digit codes.
              </DialogDescription>
            </DialogHeader>
            <div className="flex flex-col gap-2 rounded-[12px] bg-surface-2 p-3 ring-1 ring-hairline sm:flex-row sm:items-center sm:gap-3 sm:py-2 sm:pr-2">
              <code aria-label="Setup key" className="min-w-0 flex-1 type-mono break-all text-ink select-all">
                {groupKey(enrollment.secret)}
              </code>
              <CopyButton value={enrollment.secret} label="Copy key" variant="outline" size="sm" className="shrink-0 self-start sm:self-auto">
                Copy key
              </CopyButton>
            </div>
            <a href={enrollment.otpauth_uri} className="w-fit type-small text-ink underline underline-offset-4">
              Open in an authenticator app on this device
            </a>

            <div className="flex flex-col gap-2">
              <h3 className="type-small font-medium text-ink">Recovery codes</h3>
              <p className="type-small text-muted-ink">
                Each code works once if you lose your phone. This is the only time they are shown.
              </p>
              <ul className="grid grid-cols-2 gap-x-4 gap-y-1 rounded-[12px] bg-surface-2 p-3 ring-1 ring-hairline">
                {enrollment.recovery_codes.map((c) => (
                  <li key={c} className="type-mono text-ink">
                    {c}
                  </li>
                ))}
              </ul>
              <CopyButton value={enrollment.recovery_codes.join("\n")} label="Copy codes" variant="outline" size="sm" className="w-fit">
                Copy codes
              </CopyButton>
            </div>

            <label className="flex items-center gap-2 type-small text-ink">
              <Checkbox checked={saved} onCheckedChange={(v) => setSaved(v === true)} />I saved my recovery codes
            </label>
            <DialogFooter>
              <Button variant="outline" onClick={() => onOpenChange(false)}>
                Cancel
              </Button>
              <Button disabled={!saved} onClick={() => setStep("code")}>
                Continue
              </Button>
            </DialogFooter>
          </div>
        ) : (
          <form onSubmit={submit} className="grid gap-5">
            <DialogHeader>
              <DialogTitle className="type-title">Enter the 6-digit code</DialogTitle>
              <DialogDescription>Type the code your authenticator app shows now to finish.</DialogDescription>
            </DialogHeader>
            <Field data-invalid={verify.isError || undefined}>
              <FieldLabel htmlFor={`${id}-code`}>Code from the app</FieldLabel>
              <InputOTP ref={otpRef} id={`${id}-code`} maxLength={6} value={code} onChange={setCode} autoFocus inputMode="numeric">
                <InputOTPGroup>
                  {Array.from({ length: 6 }, (_, i) => (
                    <InputOTPSlot key={i} index={i} aria-invalid={verify.isError || undefined} />
                  ))}
                </InputOTPGroup>
              </InputOTP>
              {verify.isError ? <FieldError>{errorMessage(verify.error)}. Check the code and try again.</FieldError> : null}
            </Field>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setStep("key")} disabled={verify.isPending}>
                Back
              </Button>
              <Button type="submit" disabled={code.length < 6 || verify.isPending}>
                {verify.isPending ? <Spinner data-icon="inline-start" /> : null}
                Turn on
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  )
}

function DisableDialog({
  open,
  onOpenChange,
  onDone,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  onDone: () => void
}) {
  const id = useId()
  const [password, setPassword] = useState("")
  const [code, setCode] = useState("")

  const disable = useMutation({
    mutationFn: () => api.post("/auth/mfa/disable", { password, code: code.trim() }, { quiet: true, noRedirect: true }),
    onSuccess: onDone,
  })

  const wrongPassword = disable.error instanceof ApiError && disable.error.status === 401

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!disable.isPending) onOpenChange(next)
      }}
      onOpenChangeComplete={(isOpen) => {
        if (isOpen) return
        setPassword("")
        setCode("")
        disable.reset()
      }}
    >
      <DialogContent className="sm:max-w-md">
        <form
          onSubmit={(e) => {
            e.preventDefault()
            if (password && code.trim() && !disable.isPending) disable.mutate()
          }}
          className="grid gap-5"
        >
          <DialogHeader>
            <DialogTitle className="type-title">Turn off two-step sign-in?</DialogTitle>
            <DialogDescription>Confirm with your password and a code, so nobody else can do this from an open session.</DialogDescription>
          </DialogHeader>
          <Field>
            <FieldLabel htmlFor={`${id}-pw`}>Password</FieldLabel>
            <Input
              id={`${id}-pw`}
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              aria-invalid={wrongPassword || undefined}
              className={CONTROL}
            />
          </Field>
          <Field>
            <FieldLabel htmlFor={`${id}-code`}>Authenticator or recovery code</FieldLabel>
            <Input
              id={`${id}-code`}
              autoComplete="one-time-code"
              spellCheck={false}
              value={code}
              onChange={(e) => setCode(e.target.value)}
              className={`${CONTROL} type-mono`}
            />
            <FieldDescription>A recovery code works once.</FieldDescription>
          </Field>
          {disable.error ? (
            <p role="alert" className="rounded-[10px] bg-blocked-tint px-3 py-2 type-small text-blocked-ink">
              {errorMessage(disable.error)}
            </p>
          ) : null}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={disable.isPending}>
              Keep it on
            </Button>
            <Button type="submit" variant="destructive" disabled={!password || !code.trim() || disable.isPending}>
              {disable.isPending ? <Spinner data-icon="inline-start" /> : null}
              Turn off
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
