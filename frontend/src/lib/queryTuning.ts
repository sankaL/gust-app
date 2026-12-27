import { QueryClient } from '@tanstack/react-query'

export const TASK_SCREEN_STALE_TIME_MS = 120_000
export const TASK_SCREEN_GC_TIME_MS = 10 * 60_000

export function createAppQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: {
        retry: 1,
        staleTime: 30_000,
        refetchOnWindowFocus: false
      },
      mutations: {
        retry: 0
      }
    }
  })
}
