import { ViewTransition } from "react"

import { ChecksSection } from "@/components/landing/checks-section"
import { Closing, SiteFooter } from "@/components/landing/closing"
import { DecideSection } from "@/components/landing/decision-line"
import { Hero } from "@/components/landing/hero"
import { PricingSection } from "@/components/landing/pricing-section"
import { QuickstartSection } from "@/components/landing/quickstart-section"
import { ReceiptsSection } from "@/components/landing/receipts-section"
import { RulesSection } from "@/components/landing/rules-section"
import { SiteNav } from "@/components/landing/site-nav"
import { SmoothScroll } from "@/components/landing/smooth-scroll"

export default function Page() {
  return (
    // Leaving for sign-in (footer, nav, closing) fades this page out and the next one in.
    <ViewTransition enter="page-enter" exit="page-exit" default="none">
    <div className="marketing">
      <a
        href="#main"
        className="sr-only z-50 rounded-full bg-ink px-4 py-2 text-canvas focus:not-sr-only focus:fixed focus:top-3 focus:left-3"
      >
        Skip to content
      </a>
      <SmoothScroll />
      <SiteNav />
      <main id="main">
        <Hero />
        <DecideSection />
        <ChecksSection />
        <RulesSection />
        <ReceiptsSection />
        <QuickstartSection />
        <PricingSection />
        <Closing />
      </main>
      <SiteFooter />
    </div>
    </ViewTransition>
  )
}
