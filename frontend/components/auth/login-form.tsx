"use client"

import { useRouter, useSearchParams } from "next/navigation"
import { useEffect, useId, useState } from "react"

import { type MeResponse, safeNext, useAuth } from "@/components/app/auth-provider"
import { AuthHeading, AuthLink, CONTROL, FormError, Pending, settle } from "@/components/auth/bits"
import { Button } from "@/components/ui/button"
import { Field, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { api, errorMessage } from "@/lib/api"

interface LoginResponse {
  mfa_required?: boolean
  challenge_token?: string
  user?: MeResponse
}

const COOKIE = { "X-Auth-Transport": "cookie" }
const OPTS = { quiet: true, noRedirect: true, headers: COOKIE }

export function LoginForm() {
  const id = useId()
  const router = useRouter()
  const next = safeNext(useSearchParams().get("next"))
  const { status, setSession, refreshUser } = useAuth()

  const [step, setStep] = useState<"password" | "code" | "sso">("password")
  const [email, setEmail] = useState("")
  const [password, setPassword] = useState("")
  const [code, setCode] = useState("")
  const [domain, setDomain] = useState("")
  const [challenge, setChallenge] = useState("")
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState(false)

  // Someone who is already signed in has nothing to do here (but let the tick play first).
  useEffect(() => {
    if (status === "signed-in" && !done) router.replace(next)
  }, [status, next, router, done])

  const finish = async (data: LoginResponse) => {
    setDone(true)
    await settle()
    if (data.user) setSession(data.user)
    else await refreshUser()
    router.replace(next)
  }

  const run = async (task: () => Promise<void>, fallback: string) => {
    setBusy(true)
    setError(null)
    try {
      await task()
    } catch (err) {
      setError(errorMessage(err, fallback))
      setBusy(false)
      setDone(false)
    }
  }

  const signIn = (e: React.FormEvent) => {
    e.preventDefault()
    void run(async () => {
      const data = await api.post<LoginResponse>("/auth/login", { email: email.trim(), password }, OPTS)
      if (data.mfa_required && data.challenge_token) {
        setChallenge(data.challenge_token)
        setStep("code")
        setBusy(false)
        return
      }
      await finish(data)
    }, "Couldn’t sign you in.")
  }

  const verify = (e: React.FormEvent) => {
    e.preventDefault()
    void run(async () => {
      await finish(await api.post<LoginResponse>("/auth/mfa/challenge", { challenge_token: challenge, code: code.trim() }, OPTS))
    }, "That code didn’t work.")
  }

  const startSso = (e: React.FormEvent) => {
    e.preventDefault()
    void run(async () => {
      const res = await api.get<{ authorization_url?: string }>("/auth/sso/oidc/login", {
        query: { domain: domain.trim().toLowerCase() },
        quiet: true,
        noRedirect: true,
      })
      if (!res.authorization_url) throw new Error("No single sign-on is set up for that domain.")
      window.location.href = res.authorization_url
    }, "Couldn’t start single sign-on.")
  }

  if (step === "code") {
    return (
      <form onSubmit={verify} className="flex flex-col gap-5">
        <AuthHeading title="Enter your code">Type the 6-digit code from your authenticator app, or a recovery code.</AuthHeading>
        <Field>
          <FieldLabel htmlFor={`${id}-code`}>Code</FieldLabel>
          <Input
            id={`${id}-code`}
            autoFocus
            autoComplete="one-time-code"
            inputMode="text"
            spellCheck={false}
            value={code}
            onChange={(e) => setCode(e.target.value)}
            className={`${CONTROL} type-mono`}
          />
        </Field>
        {error ? <FormError>{error}</FormError> : null}
        <Button type="submit" size="lg" disabled={!code.trim() || busy}>
          <Pending on={busy} done={done} />
          {done ? "Verified" : "Verify code"}
        </Button>
        <Button type="button" variant="ghost" onClick={() => { setStep("password"); setCode(""); setError(null) }}>
          Use a different account
        </Button>
      </form>
    )
  }

  if (step === "sso") {
    return (
      <form onSubmit={startSso} className="flex flex-col gap-5">
        <AuthHeading title="Sign in with your company">Enter your work email domain and we&rsquo;ll send you to your identity provider.</AuthHeading>
        <Field>
          <FieldLabel htmlFor={`${id}-domain`}>Company email domain</FieldLabel>
          <Input id={`${id}-domain`} autoFocus placeholder="acme.com" value={domain} onChange={(e) => setDomain(e.target.value)} className={CONTROL} />
        </Field>
        {error ? <FormError>{error}</FormError> : null}
        <Button type="submit" size="lg" disabled={!domain.includes(".") || busy}>
          <Pending on={busy} />
          Continue to your provider
        </Button>
        <Button type="button" variant="ghost" onClick={() => { setStep("password"); setError(null) }}>
          Sign in with a password
        </Button>
      </form>
    )
  }

  return (
    <form onSubmit={signIn} className="flex flex-col gap-5">
      <AuthHeading title="Sign in to Aegis">
        New here? <AuthLink href="/register">Create an account</AuthLink>
      </AuthHeading>
      <Field>
        <FieldLabel htmlFor={`${id}-email`}>Email</FieldLabel>
        <Input id={`${id}-email`} type="email" autoComplete="email" autoFocus value={email} onChange={(e) => setEmail(e.target.value)} className={CONTROL} />
      </Field>
      <Field>
        <div className="flex items-baseline justify-between">
          <FieldLabel htmlFor={`${id}-password`}>Password</FieldLabel>
          <span className="type-small -my-3 inline-block py-3">
            <AuthLink href="/forgot-password">Forgot it?</AuthLink>
          </span>
        </div>
        <Input id={`${id}-password`} type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} className={CONTROL} />
      </Field>
      {error ? <FormError>{error}</FormError> : null}
      <Button type="submit" size="lg" disabled={!email.trim() || !password || busy} className={done ? "disabled:opacity-100" : undefined}>
        <Pending on={busy} done={done} />
        {done ? "Signed in" : "Sign in"}
      </Button>
      <Button type="button" variant="outline" size="lg" onClick={() => { setStep("sso"); setError(null) }}>
        Sign in with your company
      </Button>
    </form>
  )
}
