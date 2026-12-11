import {
  ActivityIcon,
  BookOpenIcon,
  BoxesIcon,
  HandIcon,
  LayoutGridIcon,
  type LucideIcon,
  ScrollTextIcon,
  Settings2Icon,
} from "lucide-react"

export interface NavItem {
  href: string
  label: string
  icon: LucideIcon
  /** Shows the held-calls count as an amber dot. */
  showsHeld?: boolean
}

export const NAV_MAIN: NavItem[] = [
  { href: "/dashboard", label: "Overview", icon: LayoutGridIcon },
  { href: "/dashboard/requests", label: "Requests", icon: ActivityIcon },
  { href: "/dashboard/approvals", label: "Approvals", icon: HandIcon, showsHeld: true },
  { href: "/dashboard/projects", label: "Projects", icon: BoxesIcon },
  { href: "/dashboard/rules", label: "Rules", icon: ScrollTextIcon },
  { href: "/dashboard/docs", label: "Docs", icon: BookOpenIcon },
]

export const NAV_SETTINGS: NavItem = {
  href: "/dashboard/settings",
  label: "Settings",
  icon: Settings2Icon,
}

export function isActive(pathname: string | null, href: string) {
  if (!pathname) return false
  if (href === "/dashboard") return pathname === "/dashboard"
  return pathname === href || pathname.startsWith(`${href}/`)
}
