import Link from "next/link"

import { Button } from "@/components/ui/button"

export default function NotFound() {
  return (
    <div className="grid min-h-svh place-items-center bg-canvas px-5 text-ink">
      <div className="flex max-w-md flex-col items-center gap-4 rounded-[20px] bg-surface p-8 text-center ring-1 ring-hairline">
        <p className="type-mono text-muted-ink">404</p>
        <h1 className="type-display-md text-ink">Page not found</h1>
        <p className="type-body text-muted-ink">
          This address doesn&rsquo;t match a page in Aegis.
        </p>
        <div className="mt-2 flex flex-wrap justify-center gap-2">
          <Button nativeButton={false} render={<Link href="/dashboard" />}>
            Open dashboard
          </Button>
          <Button variant="outline" nativeButton={false} render={<Link href="/" />}>
            Home
          </Button>
        </div>
      </div>
    </div>
  )
}
