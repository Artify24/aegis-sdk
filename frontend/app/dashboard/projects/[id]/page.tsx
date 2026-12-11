import type { Metadata } from "next"

import { ProjectDetailScreen } from "@/components/screens/project-detail"

export const metadata: Metadata = { title: "Project" }

export default async function ProjectPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params
  return <ProjectDetailScreen id={safeDecode(id)} />
}

function safeDecode(value: string) {
  try {
    return decodeURIComponent(value)
  } catch {
    return value
  }
}
