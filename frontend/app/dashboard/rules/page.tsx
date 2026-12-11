import type { Metadata } from "next"

import { RulesScreen } from "@/components/screens/rules"

export const metadata: Metadata = { title: "Rules" }

export default function RulesPage() {
  return <RulesScreen />
}
