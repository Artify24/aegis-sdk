"use client"

import { useRef } from "react"
import dynamic from "next/dynamic"
import Link from "next/link"
import { ArrowRightIcon } from "lucide-react"

import { Button } from "@/components/ui/button"
import { gsap, ScrollTrigger, SplitText, useGSAP, prefersReducedMotion } from "@/lib/gsap"

const GateScene = dynamic(() => import("@/components/landing/gate-scene"), { ssr: false })

const LEGEND = [
  { dot: "bg-[#8c9286]", text: "Routine calls go through" },
  { dot: "bg-held", text: "Risky calls wait for a person" },
  { dot: "bg-signal", text: "Approvals come back signed" },
  { dot: "bg-blocked", text: "Dangerous calls are dropped" },
]

export function Hero() {
  const root = useRef<HTMLElement>(null)

  useGSAP(
    () => {
      const q = gsap.utils.selector(root)
      if (prefersReducedMotion()) {
        gsap.set(q("[data-enter]"), { autoAlpha: 1 })
        return
      }

      const tl = gsap.timeline({ defaults: { ease: "expo.out" } })
      tl.set(q("[data-enter]"), { autoAlpha: 1 })
        .from(q(".hero-stage"), { clipPath: "inset(6% 4% 6% 4% round 40px)", duration: 1.5, ease: "expo.inOut" }, 0)
        .from(q(".hero-scene"), { autoAlpha: 0, scale: 1.08, duration: 2.2, ease: "power2.out" }, 0.35)

      SplitText.create(q(".hero-h1"), {
        type: "lines,words",
        mask: "lines",
        autoSplit: true,
        onSplit(self) {
          return tl.from(self.words, { yPercent: 110, duration: 1.2, stagger: 0.05 }, 0.55)
        },
      })

      tl.from(q(".hero-copy"), { y: 20, autoAlpha: 0, duration: 1, stagger: 0.08 }, 0.95).from(
        q(".hero-legend li"),
        { y: 12, autoAlpha: 0, duration: 0.8, stagger: 0.07 },
        1.25
      )

      // On the way out the stage tucks in a little, like a card being set down.
      gsap.to(q(".hero-stage"), {
        scale: 0.94,
        borderRadius: 40,
        ease: "none",
        scrollTrigger: { trigger: root.current, start: "top top", end: "bottom top", scrub: true },
      })
      return () => ScrollTrigger.getAll().forEach((t) => t.trigger === root.current && t.kill())
    },
    { scope: root }
  )

  return (
    <section ref={root} id="top" aria-labelledby="hero-title" className="relative px-2 pt-[4.5rem] sm:px-3">
      <div
        data-enter
        className="hero-stage relative isolate flex min-h-[calc(100svh-5.25rem)] origin-top flex-col overflow-hidden rounded-[28px] bg-[var(--rail)] text-[var(--rail-icon-hover)]"
      >
        <div className="hero-scene absolute inset-0 -z-10">
          <GateScene className="absolute inset-0" />
        </div>
        {/* Keeps the copy readable over the scene. */}
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 -z-10 bg-[linear-gradient(to_bottom,var(--rail)_0%,transparent_45%)] lg:bg-[linear-gradient(to_right,var(--rail)_0%,color-mix(in_oklch,var(--rail),transparent_30%)_32%,transparent_55%)]"
        />

        <div className="shell flex flex-1 flex-col justify-between gap-10 pt-12 pb-8 sm:pt-16 lg:pt-20 lg:pb-12">
          <div className="flex max-w-[40rem] flex-col gap-7">
            <h1 id="hero-title" data-enter className="hero-h1 type-display-xl text-balance">
              Nothing risky runs without you.
            </h1>
            <p data-enter className="hero-copy max-w-[30rem] type-body-lg text-[var(--rail-icon)]">
              Aegis is tool-call security for AI agents. It checks every call before it runs, holds the risky ones
              for a person, and signs each decision.
            </p>
            <div data-enter className="hero-copy flex flex-col gap-3">
              <div className="flex flex-wrap gap-3">
                <Button
                  size="xl"
                  variant="signal"
                  nativeButton={false}
                  render={<Link href="/register" />}
                  className="group/cta"
                >
                  Get started
                  <ArrowRightIcon
                    data-icon="inline-end"
                    aria-hidden="true"
                    className="transition-transform duration-500 ease-(--spring-pop) group-hover/cta:translate-x-1"
                  />
                </Button>
                <Button
                  size="xl"
                  variant="ghost"
                  nativeButton={false}
                  render={<a href="#quickstart" />}
                  className="text-[var(--rail-icon-hover)] ring-1 ring-[rgb(242_243_239/0.22)] hover:bg-[rgb(242_243_239/0.08)] hover:text-[var(--rail-icon-hover)]"
                >
                  Read the quickstart
                </Button>
              </div>
            </div>
          </div>

          <ul data-enter className="hero-legend grid max-w-[52rem] grid-cols-2 gap-x-6 gap-y-2 sm:flex sm:flex-wrap" aria-label="What the animation shows">
            {LEGEND.map((l) => (
              <li key={l.text} className="flex items-center gap-2 text-sm text-[var(--rail-icon)]">
                <span aria-hidden="true" className={`size-2 shrink-0 rounded-full ${l.dot}`} />
                {l.text}
              </li>
            ))}
          </ul>
        </div>
      </div>
    </section>
  )
}
