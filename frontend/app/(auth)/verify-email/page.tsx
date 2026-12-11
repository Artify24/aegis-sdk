import type { Metadata } from "next"
import { Suspense } from "react"

import { VerifyEmail } from "@/components/auth/verify-email"

export const metadata: Metadata = { title: "Confirm email" }

export default function VerifyEmailPage() {
  return (
    <Suspense>
      <VerifyEmail />
    </Suspense>
  )
}
