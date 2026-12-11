import type { Metadata } from "next"

import { RequestDetailScreen } from "@/components/screens/request-detail"

export const metadata: Metadata = { title: "Request" }

export default async function RequestPage({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>
  searchParams: Promise<{ [key: string]: string | string[] | undefined }>
}) {
  const { id } = await params
  const { project, project_id: projectId } = await searchParams
  // Accept both spellings: links from the dashboard use `project`, older ones
  // (and the SDK docs) use `project_id`.
  const chosen = typeof project === "string" ? project : typeof projectId === "string" ? projectId : undefined
  return <RequestDetailScreen id={safeDecode(id)} projectId={chosen} />
}

function safeDecode(value: string) {
  try {
    return decodeURIComponent(value)
  } catch {
    return value
  }
}
