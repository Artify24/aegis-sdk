"use client"

import { useRef, useState } from "react"
import { Button as ButtonPrimitive } from "@base-ui/react/button"
import { cva, type VariantProps } from "class-variance-authority"
import { cn } from "cn"

// DESIGN.md: buttons are pills. Filled buttons step up 1px on hover. A press sinks the
// button to 0.96 quickly; letting go springs it back with a small bounce (--spring-pop).
const buttonVariants = cva(
  "group/button inline-flex shrink-0 items-center justify-center rounded-full border border-transparent bg-clip-padding text-sm font-medium whitespace-nowrap transition-[background-color,border-color,color,box-shadow,translate,scale] duration-500 ease-(--spring-pop) outline-none select-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/30 active:not-aria-[haspopup]:scale-[0.96] active:duration-100 active:ease-out disabled:pointer-events-none disabled:opacity-50 aria-disabled:opacity-50 aria-invalid:border-destructive aria-invalid:ring-3 aria-invalid:ring-destructive/20 dark:aria-invalid:border-destructive/50 dark:aria-invalid:ring-destructive/40 motion-reduce:transition-colors [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
  {
    variants: {
      variant: {
        default:
          "bg-primary text-primary-foreground hover:-translate-y-px hover:bg-primary/90 active:translate-y-0",
        signal:
          "bg-signal text-signal-ink hover:-translate-y-px hover:bg-[color-mix(in_oklch,var(--signal),black_7%)] active:translate-y-0",
        outline:
          "border-hairline-strong bg-surface hover:-translate-y-px hover:bg-surface-2 hover:text-foreground active:translate-y-0 aria-expanded:bg-muted aria-expanded:text-foreground",
        secondary:
          "bg-secondary text-secondary-foreground hover:-translate-y-px hover:bg-[color-mix(in_oklch,var(--secondary),var(--foreground)_5%)] active:translate-y-0 aria-expanded:bg-secondary aria-expanded:text-secondary-foreground",
        ghost:
          "hover:bg-wash hover:text-foreground aria-expanded:bg-wash aria-expanded:text-foreground",
        destructive:
          "bg-blocked-tint text-blocked-ink hover:-translate-y-px hover:bg-[color-mix(in_oklch,var(--blocked-tint),var(--blocked)_14%)] focus-visible:border-destructive/40 focus-visible:ring-destructive/20 active:translate-y-0",
        link: "text-primary underline-offset-4 hover:underline",
      },
      size: {
        default:
          "h-8 gap-1.5 px-3.5 has-data-[icon=inline-end]:pr-2.5 has-data-[icon=inline-start]:pl-2.5",
        xs: "h-6 gap-1 px-2.5 text-xs has-data-[icon=inline-end]:pr-2 has-data-[icon=inline-start]:pl-2 [&_svg:not([class*='size-'])]:size-3",
        sm: "h-7 gap-1 px-3 has-data-[icon=inline-end]:pr-2 has-data-[icon=inline-start]:pl-2",
        lg: "h-10 gap-2 px-4.5 text-[0.9375rem] has-data-[icon=inline-end]:pr-3.5 has-data-[icon=inline-start]:pl-3.5",
        xl: "h-12 gap-2 px-6 text-[0.9375rem] has-data-[icon=inline-end]:pr-5 has-data-[icon=inline-start]:pl-5",
        icon: "size-8",
        "icon-xs": "size-6 [&_svg:not([class*='size-'])]:size-3",
        "icon-sm": "size-7",
        "icon-lg": "size-10",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  }
)

type Variant = NonNullable<VariantProps<typeof buttonVariants>["variant"]>
type Size = NonNullable<VariantProps<typeof buttonVariants>["size"]>

/** Ripple colour per variant: lime on ink, white on lime, a faint ink wash elsewhere. */
const RIPPLE: Partial<Record<Variant, string>> = {
  default: "color-mix(in oklch, var(--signal) 45%, transparent)",
  signal: "rgb(255 255 255 / 0.55)",
  destructive: "color-mix(in oklch, var(--blocked) 22%, transparent)",
}
/** The big filled buttons also get a lime sweep. */
const SWEEP_SIZES: Size[] = ["lg", "xl"]
const SWEEP_VARIANTS: Variant[] = ["default"]

type Ripple = { id: number; x: number; y: number; r: number }

function Button({
  className,
  variant = "default",
  size = "default",
  onPointerDown,
  children,
  ...props
}: ButtonPrimitive.Props & VariantProps<typeof buttonVariants>) {
  const [ripples, setRipples] = useState<Ripple[]>([])
  const [sweep, setSweep] = useState(0)
  const seq = useRef(0)
  const v = (variant ?? "default") as Variant
  const s = (size ?? "default") as Size
  const pressable = v !== "link"

  const press = (e: React.PointerEvent<HTMLElement>) => {
    onPointerDown?.(e as never)
    if (!pressable || e.button !== 0) return
    const el = e.currentTarget
    const r = el.getBoundingClientRect()
    const x = e.clientX - r.left
    const y = e.clientY - r.top
    // big enough to reach the far corner from the press point
    const reach = 2 * Math.hypot(Math.max(x, r.width - x), Math.max(y, r.height - y))
    const id = ++seq.current
    setRipples((list) => [...list.slice(-2), { id, x, y, r: reach }])
    if (SWEEP_SIZES.includes(s) && SWEEP_VARIANTS.includes(v)) setSweep(id)
  }

  return (
    <ButtonPrimitive
      data-slot="button"
      className={cn(buttonVariants({ variant, size, className }))}
      onPointerDown={press}
      {...props}
    >
      {children as React.ReactNode}
      {ripples.length ? (
        <span aria-hidden="true" className="press-ripple">
          {ripples.map((rp) => (
            <span
              key={rp.id}
              style={
                {
                  "--px": `${rp.x}px`,
                  "--py": `${rp.y}px`,
                  "--pr": `${rp.r}px`,
                  "--ripple": RIPPLE[v],
                } as React.CSSProperties
              }
              onAnimationEnd={() => setRipples((list) => list.filter((x) => x.id !== rp.id))}
            />
          ))}
        </span>
      ) : null}
      {sweep ? <span key={sweep} aria-hidden="true" className="press-sweep" onAnimationEnd={() => setSweep(0)} /> : null}
    </ButtonPrimitive>
  )
}

export { Button, buttonVariants }
