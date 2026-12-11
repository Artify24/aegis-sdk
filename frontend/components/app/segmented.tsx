"use client"

import { useId } from "react"
import { motion } from "motion/react"
import { Toggle as TogglePrimitive } from "@base-ui/react/toggle"
import { ToggleGroup as ToggleGroupPrimitive } from "@base-ui/react/toggle-group"

import { cn } from "@/lib/utils"

/**
 * Single-choice segmented control (radius: control 10 / item 8). Selecting the
 * current option again keeps it selected, so there is always one value.
 */
export function Segmented<T extends string>({
  value,
  onValueChange,
  options,
  label,
  size = "sm",
  className,
}: {
  value: T
  onValueChange: (value: T) => void
  options: ReadonlyArray<{ value: T; label: React.ReactNode; title?: string }>
  label: string
  size?: "sm" | "md"
  className?: string
}) {
  // the selected surface slides between options; one id per control
  const pill = useId()
  return (
    <ToggleGroupPrimitive
      value={[value]}
      onValueChange={(next: unknown[]) => {
        const v = next[0]
        if (typeof v === "string" && v !== value) onValueChange(v as T)
      }}
      aria-label={label}
      className={cn(
        "inline-flex w-fit shrink-0 items-center gap-0.5 rounded-[10px] bg-surface-2 p-0.5 ring-1 ring-hairline",
        className
      )}
    >
      {options.map((o) => (
        <TogglePrimitive
          key={o.value}
          value={o.value}
          title={o.title}
          className={cn(
            "relative isolate inline-flex items-center justify-center gap-1.5 rounded-[8px] px-3 font-medium whitespace-nowrap text-muted-ink transition-[color,scale] duration-[450ms] ease-(--spring-pop) outline-none hover:text-ink active:scale-[0.95] active:duration-100 aria-pressed:text-ink motion-reduce:transition-[color]",
            "[&_svg]:size-3.5 [&_svg]:shrink-0",
            size === "sm" ? "h-7 text-[0.8125rem]" : "h-8 text-sm"
          )}
        >
          {o.value === value ? (
            <motion.span
              layoutId={pill}
              aria-hidden="true"
              className="absolute inset-0 -z-10 rounded-[8px] bg-surface shadow-[0_1px_2px_rgb(17_19_16/0.08),0_0_0_1px_var(--hairline)]"
              transition={{ type: "spring", stiffness: 480, damping: 30, mass: 0.7 }}
            />
          ) : null}
          {o.label}
        </TogglePrimitive>
      ))}
    </ToggleGroupPrimitive>
  )
}
