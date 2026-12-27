import { useState, type PropsWithChildren } from 'react'
import { QueryClientProvider, type QueryClient } from '@tanstack/react-query'

import { NotificationsProvider } from './components/Notifications'
import { ThemeProvider } from './components/ThemeProvider'
import { createAppQueryClient } from './lib/queryTuning'

export function AppProviders({
  children,
  queryClient: providedQueryClient,
}: PropsWithChildren<{ queryClient?: QueryClient }>) {
  const [queryClient] = useState(() => providedQueryClient ?? createAppQueryClient())

  return (
    <ThemeProvider>
      <QueryClientProvider client={queryClient}>
        <NotificationsProvider>{children}</NotificationsProvider>
      </QueryClientProvider>
    </ThemeProvider>
  )
}
