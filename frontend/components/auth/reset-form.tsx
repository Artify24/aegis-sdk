"use client"

import { useMutation } from "@tanstack/react-query"
import { useSearchParams } from "next/navigation"
import { useId, useState } from "react"

import { AuthHeading, AuthLink, CONTROL, FormError, Pending } from "@/components/auth/bits"
import { Button } from "@/components/ui/button"
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { api, errorMessage } from "@/lib/api"

export function ResetForm() {
  const id = useId()
  const token = useSearchParams().get("token") ?? ""
  const [password, setPassword] = useState("")
  const [again, setAgain] = useState("")
  const reset = useMutation({
    mutationFn: () => {
      return api.post("/auth/reset-password", { token, new_password: password }, { quiet: true, noRedirect: true })
    },
  })

  if (!token) {
    return (
      <div className="flex flex-col gap-5">
        <AuthHeading title="This link is incomplete">Open the link from your email again, or ask for a new one.</AuthHeading>
        <p className="type-small">
          <AuthLink href="/forgot-password">Send a new reset link</AuthLink>
        </p>
      </div>
    )
  }

  if (reset.isSuccess) {
    return (
      <div className="flex flex-col gap-5">
        <AuthHeading title="Password changed">Sign in with your new password.</AuthHeading>
        <Button size="lg" nativeButton={false} render={<a href="/login" />}>
          Sign in
        </Button>
      </div>
    )
  }

  const mismatch = again.length > 0 && again !== password
  const ready = password.length >= 8 && password === again

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault()
        if (ready && !reset.isPending) reset.mutate()
      }}
      className="flex flex-col gap-5"
    >
      <AuthHeading title="Choose a new password" />
      <Field>
        <FieldLabel htmlFor={`${id}-password`}>New password</FieldLabel>
        <Input id={`${id}-password`} type="password" autoComplete="new-password" autoFocus value={password} onChange={(e) => setPassword(e.target.value)} className={CONTROL} />
        <FieldDescription>At least 8 characters.</FieldDescription>
      </Field>
      <Field data-invalid={mismatch || undefined}>
        <FieldLabel htmlFor={`${id}-again`}>Type it again</FieldLabel>
        <Input id={`${id}-again`} type="password" autoComplete="new-password" value={again} onChange={(e) => setAgain(e.target.value)} aria-invalid={mismatch || undefined} className={CONTROL} />
        {mismatch ? <FieldDescription>The two passwords don&rsquo;t match yet.</FieldDescription> : null}
      </Field>
      {reset.error ? (
        <FormError>
          {errorMessage(reset.error)} <AuthLink href="/forgot-password">Ask for a new link</AuthLink>
        </FormError>
      ) : null}
      <Button type="submit" size="lg" disabled={!ready || reset.isPending}>
        <Pending on={reset.isPending} />
        Set new password
      </Button>
    </form>
  )
}
