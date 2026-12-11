import type { Metadata } from "next"
import { Suspense } from "react"

import { RequestsScreen } from "@/components/screens/requests"
import { Skeleton } from "@/components/ui/skeleton"

export const metadata: Metadata = { title: "Requests" }

export default function RequestsPage() {
  // The screen reads its filters from the URL, so it renders on the client
  // below this boundary while the shell around it is prerendered.
  return (
    <Suspense fallback={<RequestsFallback />}>
      <RequestsScreen />
    </Suspense>
  )
}

function RequestsFallback() {
  return (
    <div className="flex flex-col gap-4 pt-6" aria-hidden="true">
      <Skeleton className="h-9 w-48 rounded-[10px]" />
      <Skeleton className="h-5 w-96 max-w-full rounded-full" />
      <Skeleton className="mt-6 h-[480px] rounded-[16px]" />
    </div>
  )
}
