import type { Metadata } from "next"

import { DocsContent } from "@/components/docs/docs-content"

export const metadata: Metadata = { title: "Docs" }

export default function DashboardDocsPage() {
  return <DocsContent embedded />
}
