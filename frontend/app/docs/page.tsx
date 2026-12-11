import type { Metadata } from "next"

import { DocsContent } from "@/components/docs/docs-content"
import { SiteFooter } from "@/components/landing/closing"
import { SiteNav } from "@/components/landing/site-nav"

export const metadata: Metadata = {
  title: "Documentation",
  description:
    "Zero-config quickstart, non-blocking HITL approvals, local MicroBrain protection, and multi-node scaling.",
}

export default function DocsPage() {
  return (
    <div className="marketing min-h-svh flex flex-col bg-canvas text-ink">
      <SiteNav />
      <main id="main" className="flex-1">
        <DocsContent />
      </main>
      <SiteFooter />
    </div>
  )
}
