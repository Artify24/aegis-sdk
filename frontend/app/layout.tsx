import type { Metadata, Viewport } from "next"
import { Instrument_Sans, Inter, JetBrains_Mono } from "next/font/google"

import "./globals.css"
import { GlowField } from "@/components/motion/glow"
import { Providers } from "@/components/providers"
import { cn } from "@/lib/utils"

/** Product UI: the dashboard and the account pages. Optical sizes tighten big text. */
const inter = Inter({
  subsets: ["latin"],
  axes: ["opsz"],
  variable: "--font-inter",
  display: "swap",
})

/** Marketing: the landing page and the wordmark. */
const instrument = Instrument_Sans({
  subsets: ["latin"],
  axes: ["wdth"],
  variable: "--font-instrument",
  display: "swap",
})

/** IDs, code and timestamps. */
const jetbrains = JetBrains_Mono({
  subsets: ["latin"],
  variable: "--font-jetbrains",
  display: "swap",
})

export const metadata: Metadata = {
  title: {
    default: "Aegis: tool-call security for AI agents",
    template: "%s · Aegis",
  },
  description:
    "Aegis checks each tool call your AI agent makes before it runs. Routine calls pass, risky ones wait for a person, and every decision comes back signed.",
  openGraph: {
    title: "Aegis: tool-call security for AI agents",
    description:
      "Screen prompts on a local model, write rules in plain English, and get an Ed25519-signed receipt for every approval.",
    type: "website",
  },
}

export const viewport: Viewport = {
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#f2f3ef" },
    { media: "(prefers-color-scheme: dark)", color: "#0d0f0c" },
  ],
}

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode
}>) {
  return (
    <html
      lang="en"
      suppressHydrationWarning
      className={cn(inter.variable, instrument.variable, jetbrains.variable, "font-sans antialiased")}
    >
      <head>
        {/* Lets CSS hide entrance targets only when JS will reveal them. */}
        <script dangerouslySetInnerHTML={{ __html: "document.documentElement.classList.add('js')" }} />
      </head>
      <body>
        <Providers>{children}</Providers>
        <GlowField />
      </body>
    </html>
  )
}
