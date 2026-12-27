import type { QueryClient } from '@tanstack/react-query'

import { ApiError, type SessionStatus } from './api'
import { getBootstrapSyncState, waitForLiveBootstrap } from './bootstrap'
import { iosBuild } from './ios'

export function requireCsrfToken(session: SessionStatus | undefined): string {
  const csrfToken = session?.csrf_token
  if (!csrfToken) {
    throw new ApiError('Your session is missing a CSRF token.', 'csrf_missing', 403)
  }
  return csrfToken
}

export async function ensureCsrfToken(
  session: SessionStatus | undefined,
  queryClient: QueryClient
): Promise<string> {
  const existing =
    queryClient.getQueryData<SessionStatus>(['session-status'])?.csrf_token ?? session?.csrf_token
  if (existing) return existing

  if (iosBuild) {
    const refreshed = await waitForLiveBootstrap()
    if (refreshed?.csrf_token) return refreshed.csrf_token
    const latest = queryClient.getQueryData<SessionStatus>(['session-status'])?.csrf_token
    if (latest) return latest
    if (getBootstrapSyncState().phase === 'offline') {
      throw new ApiError('Reconnect to update tasks.', 'offline', 503)
    }
  }

  throw new ApiError('Your session is missing a CSRF token.', 'csrf_missing', 403)
}
