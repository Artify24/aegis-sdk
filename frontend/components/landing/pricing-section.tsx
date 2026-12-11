"use client"

import { useRef } from "react"
import Link from "next/link"
import { ArrowRightIcon, CheckIcon } from "lucide-react"

import { Button } from "@/components/ui/button"
import { gsap, useGSAP, prefersReducedMotion } from "@/lib/gsap"
import { cn } from "@/lib/utils"

/** Where "Talk to us" on the Custom plan goes. Swap for a contact email or form when there is one. */
const CONTACT_HREF = "/register"

type Plan = {
  name: string
  price: string
  per?: string
  /** One line under the price: the plan's size. */
  sizeLine: string
  features: string[]
  cta: { label: string; href: string }
  featured?: boolean
}

/* From the payment chart (2026-12-10). Prices in Indian rupees. "Full dashboard" is
   on every plan, so it is said once in the section intro instead of on each card. */
const plans: Plan[] = [
  {
    name: "Free",
    price: "₹0",
    sizeLine: "1 workspace, 1 project, 1 seat.",
    features: ["1,000 requests a month", "2 rules per project", "7-day backups", "Community support"],
    cta: { label: "Start free", href: "/register" },
  },
  {
    name: "Business",
    price: "₹999",
    per: "/ month",
    sizeLine: "5 workspaces, 10 projects, 5 seats.",
    features: [
      "25,000 requests a month",
      "Unlimited rules",
      "30-day backups",
      "Email support",
      "Extra requests at ₹50 per 2,000",
    ],
    cta: { label: "Choose Business", href: "/register" },
    featured: true,
  },
  {
    name: "Custom",
    price: "Let’s talk",
    sizeLine: "Unlimited workspaces, projects and seats.",
    features: ["Unlimited requests", "Unlimited rules", "Backups kept forever", "All support channels"],
    cta: { label: "Talk to us", href: CONTACT_HREF },
  },
]

export function PricingSection() {
  const root = useRef<HTMLElement>(null)

  // Cards rise in one after another the first time the section comes into view.
  useGSAP(
    () => {
      if (prefersReducedMotion()) return
      const q = gsap.utils.selector(root)
      gsap.from(q(".price-card"), {
        y: 48,
        autoAlpha: 0,
        duration: 1,
        ease: "expo.out",
        stagger: 0.12,
        clearProps: "transform,opacity,visibility",
        scrollTrigger: { trigger: q(".price-grid")[0], start: "top 85%", once: true },
      })
    },
    { scope: root }
  )

  return (
    <section
      ref={root}
      id="pricing"
      aria-labelledby="pricing-title"
      // On a laptop the whole section fills the screen under the 4rem nav bar.
      className="flex scroll-mt-16 items-center py-20 lg:min-h-[calc(100svh-4rem)] lg:py-10"
    >
      <div className="shell flex w-full flex-col gap-10 lg:gap-8">
        <div className="flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between lg:gap-10">
          <h2 id="pricing-title" className="type-display-lg text-ink">
            Pricing
          </h2>
          <p className="max-w-[28rem] type-body-lg text-body lg:pb-1">
            Start free, move up when your agents go to production. Every plan has the full dashboard.
          </p>
        </div>

        <ul className="price-grid grid gap-4 lg:grid-cols-[1fr_1.45fr_1fr] lg:gap-5">
          {plans.map((plan) => (
            <PlanCard key={plan.name} plan={plan} />
          ))}
        </ul>
      </div>
    </section>
  )
}

function PlanCard({ plan }: { plan: Plan }) {
  return (
    <li
      // A faint glow under the card follows the pointer.
      onPointerMove={(e) => {
        const r = e.currentTarget.getBoundingClientRect()
        e.currentTarget.style.setProperty("--mx", `${e.clientX - r.left}px`)
        e.currentTarget.style.setProperty("--my", `${e.clientY - r.top}px`)
      }}
      className={cn(
        "price-card relative isolate flex flex-col overflow-hidden rounded-[24px] p-7 sm:p-8",
        plan.featured
          ? "price-featured dark bg-canvas text-foreground ring-1 ring-[rgb(242_243_239/0.08)]"
          : "bg-surface-2 ring-1 ring-hairline/60"
      )}
    >
      <h3 className="text-[1.75rem] leading-tight font-normal tracking-[-0.02em] text-ink">{plan.name}</h3>

      <p className="mt-4 flex items-baseline gap-1.5">
        <span className="price-amount inline-block text-[2.125rem] leading-none font-medium tracking-[-0.03em] text-ink tabular-nums">
          {plan.price}
        </span>
        {plan.per ? <span className="text-base text-body">{plan.per}</span> : null}
      </p>
      <p className="mt-2.5 type-small text-body">{plan.sizeLine}</p>

      <hr className="my-6 border-hairline" />

      <ul className={cn("grid gap-x-6 gap-y-2.5", plan.featured && "sm:grid-cols-2")}>
        {plan.features.map((f, i) => (
          <li
            key={f}
            className={cn(
              "flex items-center gap-2.5 text-sm text-ink",
              // an odd last item runs across both columns so it stays on one line
              plan.featured && i === plan.features.length - 1 && plan.features.length % 2 === 1 && "sm:col-span-2"
            )}
          >
            <CheckIcon
              aria-hidden="true"
              style={{ "--i": i } as React.CSSProperties}
              strokeWidth={3}
              className={cn("price-check size-3.5 shrink-0", plan.featured ? "text-signal" : "text-ink")}
            />
            {f}
          </li>
        ))}
      </ul>

      <div className="mt-auto flex flex-wrap items-center gap-x-4 gap-y-3 pt-8">
        <Button
          size="lg"
          nativeButton={false}
          render={<Link href={plan.cta.href} />}
          className="group/cta"
        >
          {plan.cta.label}
          <ArrowRightIcon
            data-icon="inline-end"
            aria-hidden="true"
            className="transition-transform duration-500 ease-(--spring-pop) group-hover/cta:translate-x-1"
          />
        </Button>
      </div>
    </li>
  )
}
