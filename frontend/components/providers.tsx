"use client"

import { QueryClientProvider } from "@tanstack/react-query"

import { ThemeProvider } from "@/components/theme-provider"
import { Toaster } from "@/components/ui/toast"
import { TooltipProvider } from "@/components/ui/tooltip"
import { getQueryClient } from "@/lib/query-client"
import { BackendHealthTracker } from "@/components/app/backend-health-tracker"

export function Providers({ children }: { children: React.ReactNode }) {
  const queryClient = getQueryClient()
  return (
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <TooltipProvider delay={250}>
          <Toaster>{children}</Toaster>
        </TooltipProvider>
      </ThemeProvider>
      {/* Ping backend every 10 min to keep Render free tier alive */}
      <BackendHealthTracker />
    </QueryClientProvider>
  )
}
