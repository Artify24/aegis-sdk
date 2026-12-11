"use client"

import { useMutation } from "@tanstack/react-query"
import { useId, useState } from "react"

import { AuthHeading, AuthLink, CONTROL, FormError, Pending } from "@/components/auth/bits"
import { Button } from "@/components/ui/button"
import { Field, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { api, errorMessage } from "@/lib/api"

export function ForgotForm() {
  const id = useId()
  const [email, setEmail] = useState("")
  const send = useMutation({
    mutationFn: () => {
      return api.post("/auth/forgot-password", { email: email.trim() }, { quiet: true, noRedirect: true })
    },
  })

  if (send.isSuccess) {
    return (
      <div className="flex flex-col gap-5">
        <AuthHeading title="Check your inbox">
          If an account uses <span className="font-medium text-ink">{email.trim()}</span>, a link to choose a new password is on its way.
        </AuthHeading>
        <p className="type-small text-muted-ink">
          <AuthLink href="/login">Back to sign in</AuthLink>
        </p>
      </div>
    )
  }

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault()
        if (email.trim() && !send.isPending) send.mutate()
      }}
      className="flex flex-col gap-5"
    >
      <AuthHeading title="Reset your password">Enter your email and we&rsquo;ll send you a link to choose a new one.</AuthHeading>
      <Field>
        <FieldLabel htmlFor={`${id}-email`}>Email</FieldLabel>
        <Input id={`${id}-email`} type="email" autoComplete="email" autoFocus value={email} onChange={(e) => setEmail(e.target.value)} className={CONTROL} />
      </Field>
      {send.error ? <FormError>{errorMessage(send.error)}</FormError> : null}
      <Button type="submit" size="lg" disabled={!email.trim() || send.isPending}>
        <Pending on={send.isPending} />
        Send reset link
      </Button>
      <p className="type-small text-muted-ink">
        Remembered it? <AuthLink href="/login">Sign in</AuthLink>
      </p>
    </form>
  )
}
