import { ViewTransition } from "react"
import type { Metadata } from "next"

import { AuthProvider } from "@/components/app/auth-provider"
import { AuthFrame } from "@/components/auth/auth-frame"

export const metadata: Metadata = {
  title: { default: "Sign in", template: "%s · Aegis" },
  robots: { index: false, follow: false },
}

export default function AuthLayout({ children }: { children: React.ReactNode }) {
  return (
    <AuthProvider>
      {/* arriving from the landing page fades in; leaving for the dashboard fades out */}
      <ViewTransition enter="page-enter" exit="page-exit" default="none">
        <AuthFrame>{children}</AuthFrame>
      </ViewTransition>
    </AuthProvider>
  )
}
