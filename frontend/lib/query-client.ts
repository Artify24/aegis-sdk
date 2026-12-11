import { QueryClient, isServer } from "@tanstack/react-query"

import { ApiError } from "@/lib/api"

function makeQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        refetchOnWindowFocus: false,
        retry: (count, err) => {
          // Auth and not-found errors won't fix themselves on a retry.
          if (err instanceof ApiError && [400, 401, 403, 404, 410, 422].includes(err.status)) {
            return false
          }
          return count < 2
        },
      },
      mutations: { retry: false },
    },
  })
}

let browserClient: QueryClient | undefined

/** One client per browser tab (shared by the auth and dashboard layouts), a fresh one per server render. */
export function getQueryClient() {
  if (isServer) return makeQueryClient()
  if (!browserClient) browserClient = makeQueryClient()
  return browserClient
}
