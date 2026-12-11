"use client"

import { useQuery } from "@tanstack/react-query"
import { useSearchParams } from "next/navigation"

import { AuthHeading, AuthLink } from "@/components/auth/bits"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { api, errorMessage } from "@/lib/api"

export function VerifyEmail() {
  const token = useSearchParams().get("token") ?? ""
  // One-time token: a query keeps a double render from using it twice.
  const check = useQuery({
    queryKey: ["verify-email", token],
    queryFn: () => {
      return api.post("/auth/verify-email", { token }, { quiet: true, noRedirect: true })
    },
    enabled: Boolean(token),
    retry: false,
    staleTime: Infinity,
    gcTime: Infinity,
  })

  if (!token) {
    return (
      <AuthHeading title="This link is incomplete">
        Open the link from your email again. <AuthLink href="/login">Sign in</AuthLink> to ask for a new one from Settings.
      </AuthHeading>
    )
  }
  if (check.isPending) {
    return (
      <div className="flex items-center gap-3" role="status">
        <Spinner />
        <p className="type-body text-muted-ink">Confirming your email.</p>
      </div>
    )
  }
  if (check.isError) {
    return (
      <div className="flex flex-col gap-5">
        <AuthHeading title="We couldn’t confirm your email">{errorMessage(check.error)}</AuthHeading>
        <p className="type-small text-muted-ink">
          <AuthLink href="/login">Sign in</AuthLink>, then choose &ldquo;Resend verification email&rdquo; in Settings.
        </p>
      </div>
    )
  }
  return (
    <div className="flex flex-col gap-5">
      <AuthHeading title="Email confirmed">You can sign in now.</AuthHeading>
      <Button size="lg" nativeButton={false} render={<a href="/login" />}>
        Sign in
      </Button>
    </div>
  )
}
