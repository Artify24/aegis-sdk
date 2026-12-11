"use client"

import { useSyncExternalStore } from "react"
import { AnimatePresence, motion, useReducedMotion } from "motion/react"
import { MoonIcon, SunIcon } from "lucide-react"

import { Button } from "@/components/ui/button"
import { useThemeChange } from "@/lib/theme-transition"
import { cn } from "@/lib/utils"

export function ThemeToggle({ className }: { className?: string }) {
  const { resolvedTheme, change } = useThemeChange()
  const reduce = useReducedMotion()
  // false during SSR and hydration, true after: avoids a theme icon mismatch.
  const mounted = useSyncExternalStore(
    () => () => {},
    () => true,
    () => false
  )

  const dark = mounted && resolvedTheme === "dark"
  const label = dark ? "Switch to light mode" : "Switch to dark mode"

  return (
    <Button
      variant="ghost"
      size="icon"
      className={cn("text-muted-ink hover:text-ink max-sm:size-11", className)}
      aria-label={label}
      title={label}
      onClick={() => change(dark ? "light" : "dark")}
    >
      {/* the icons trade places with a small spin and a springy settle */}
      <AnimatePresence mode="popLayout" initial={false}>
        <motion.span
          key={dark ? "sun" : "moon"}
          className="grid place-items-center"
          initial={{ rotate: -90, scale: 0.4, opacity: 0 }}
          animate={{ rotate: 0, scale: 1, opacity: 1 }}
          exit={{ rotate: 90, scale: 0.4, opacity: 0, transition: { duration: 0.15 } }}
          transition={reduce ? { duration: 0 } : { type: "spring", stiffness: 480, damping: 20 }}
        >
          {dark ? <SunIcon /> : <MoonIcon />}
        </motion.span>
      </AnimatePresence>
    </Button>
  )
}
