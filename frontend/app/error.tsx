"use client"

import { useEffect } from "react"
import Link from "next/link"
import { AlertCircleIcon, RefreshCwIcon } from "lucide-react"

import { Button } from "@/components/ui/button"

export default function ErrorPage({
  error,
  reset,
}: {
  error: Error & { digest?: string }
  reset: () => void
}) {
  useEffect(() => {
    console.error(error)
  }, [error])

  return (
    <div className="grid min-h-svh place-items-center bg-canvas px-5 text-ink">
      <div className="flex max-w-md flex-col items-center gap-4 rounded-[20px] bg-surface p-8 text-center ring-1 ring-hairline">
        <span className="grid size-12 place-items-center rounded-full bg-blocked-tint text-blocked-ink">
          <AlertCircleIcon aria-hidden="true" className="size-6" />
        </span>
        <h1 className="type-display-md text-ink">Something went wrong</h1>
        <p className="type-body text-muted-ink">
          An unexpected error interrupted this page. Try loading it again, or return to the dashboard.
        </p>
        <div className="mt-2 flex flex-wrap justify-center gap-2">
          <Button onClick={() => reset()}>
            <RefreshCwIcon data-icon="inline-start" aria-hidden="true" />
            Try again
          </Button>
          <Button variant="outline" nativeButton={false} render={<Link href="/dashboard" />}>
            Open dashboard
          </Button>
        </div>
      </div>
    </div>
  )
}
