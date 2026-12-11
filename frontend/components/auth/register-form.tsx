"use client"

import { useMutation } from "@tanstack/react-query"
import { useId, useState } from "react"

import { AuthHeading, AuthLink, CONTROL, FormError, Pending } from "@/components/auth/bits"
import { Button } from "@/components/ui/button"
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { toast } from "@/components/ui/toast"
import { api, errorMessage } from "@/lib/api"

export function RegisterForm() {
  const id = useId()
  const [username, setUsername] = useState("")
  const [email, setEmail] = useState("")
  const [password, setPassword] = useState("")

  const register = useMutation({
    mutationFn: () => {
      return api.post("/auth/register", { username: username.trim(), email: email.trim(), password }, { quiet: true, noRedirect: true })
    },
  })
  const resend = useMutation({
    mutationFn: () => {
      return api.post("/auth/resend-verification", { email: email.trim() }, { quiet: true, noRedirect: true })
    },
    onSuccess: () => toast.add({ type: "success", title: "Sent again", description: `Check ${email.trim()}.` }),
    onError: (err) => toast.add({ type: "error", title: "Couldn’t send the email", description: errorMessage(err) }),
  })

  if (register.isSuccess) {
    return (
      <div className="flex flex-col gap-5">
        <AuthHeading title="Check your inbox">
          We sent a link to <span className="font-medium text-ink">{email.trim()}</span>. Open it to confirm your email, then sign in.
        </AuthHeading>
        <Button variant="outline" size="lg" onClick={() => resend.mutate()} disabled={resend.isPending}>
          <Pending on={resend.isPending} />
          Send the link again
        </Button>
        <p className="type-small text-muted-ink">
          Confirmed it? <AuthLink href="/login">Sign in</AuthLink>
        </p>
      </div>
    )
  }

  const ready = username.trim() && email.trim() && password.length >= 8

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault()
        if (ready && !register.isPending) register.mutate()
      }}
      className="flex flex-col gap-5"
    >
      <AuthHeading title="Create your account">
        Already have one? <AuthLink href="/login">Sign in</AuthLink>
      </AuthHeading>
      <Field>
        <FieldLabel htmlFor={`${id}-name`}>Name</FieldLabel>
        <Input id={`${id}-name`} autoComplete="username" autoFocus value={username} onChange={(e) => setUsername(e.target.value)} className={CONTROL} />
      </Field>
      <Field>
        <FieldLabel htmlFor={`${id}-email`}>Work email</FieldLabel>
        <Input id={`${id}-email`} type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} className={CONTROL} />
      </Field>
      <Field>
        <FieldLabel htmlFor={`${id}-password`}>Password</FieldLabel>
        <Input id={`${id}-password`} type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} className={CONTROL} />
        <FieldDescription>At least 8 characters.</FieldDescription>
      </Field>
      {register.error ? <FormError>{errorMessage(register.error, "Couldn’t create the account.")}</FormError> : null}
      <Button type="submit" size="lg" disabled={!ready || register.isPending}>
        <Pending on={register.isPending} />
        Create account
      </Button>
    </form>
  )
}
