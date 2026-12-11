import type { Metadata } from "next"
import { Suspense } from "react"

import { ApprovalsScreen } from "@/components/screens/approvals"
import { Skeleton } from "@/components/ui/skeleton"

export const metadata: Metadata = { title: "Approvals" }

export default function ApprovalsPage() {
  // The queue reads its view, filters and open call from the URL, so it
  // renders on the client below this boundary.
  return (
    <Suspense fallback={<ApprovalsFallback />}>
      <ApprovalsScreen />
    </Suspense>
  )
}

function ApprovalsFallback() {
  return (
    <div className="flex flex-col gap-4 pt-6" aria-hidden="true">
      <Skeleton className="h-9 w-48 rounded-[10px]" />
      <Skeleton className="h-5 w-96 max-w-full rounded-full" />
      <div className="mt-6 grid gap-6 lg:grid-cols-[22rem_1fr]">
        <Skeleton className="h-[420px] rounded-[16px]" />
        <Skeleton className="hidden h-[560px] rounded-[20px] lg:block" />
      </div>
    </div>
  )
}
