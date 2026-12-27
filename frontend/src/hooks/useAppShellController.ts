import { type ReactNode, useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'

import { ApiError, logoutSession } from '../lib/api'
import {
  fetchSessionStatusForQuery,
  persistIosWorkspaceSnapshot,
  reconcileLiveBootstrap,
  resetBootstrapState,
} from '../lib/bootstrap'
import { iosBuild } from '../lib/ios'
import { buildAvatarLabel } from '../lib/sessionPresentation'
import { ensureCsrfToken } from '../lib/sessionSecurity'
import { useNotifications } from '../components/Notifications'
import { useSessionTimezoneSync } from './useSessionTimezoneSync'

const FOREGROUND_REFRESH_INTERVAL_MS = 30_000

function useLogout({ token, onError }: { token?: string | null; onError: (message: string) => void }) {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  return useMutation({
    mutationFn: async () => {
      const resolved = token ?? await ensureCsrfToken(undefined, queryClient)
      return logoutSession(resolved)
    },
    onSuccess: () => {
      resetBootstrapState()
      queryClient.clear()
      void navigate('/login', { replace: true })
    },
    onError: (error) => onError(error instanceof ApiError ? error.message : 'Logout failed. Refresh and try again.'),
  })
}

export function useAppShellController() {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { notifyError } = useNotifications()
  const sessionQuery = useQuery({
    queryKey: ['session-status'],
    queryFn: () => fetchSessionStatusForQuery(queryClient),
    retry: false,
  })
  const timezoneSync = useSessionTimezoneSync(sessionQuery.data)
  const [topBarAction, setTopBarAction] = useState<ReactNode | null>(null)
  const shellActions = useMemo(() => ({ setTopBarAction }), [])
  const logout = useLogout({ token: sessionQuery.data?.csrf_token, onError: notifyError })
  const user = sessionQuery.data?.user
  const accountInitials = user ? buildAvatarLabel(user.display_name, user.email) : 'G'
  const lastForegroundSyncRef = useRef(Date.now())

  useEffect(() => {
    if (!iosBuild || !sessionQuery.data?.signed_in) return
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'hidden') {
        persistIosWorkspaceSnapshot(queryClient)
        return
      }
      if (document.visibilityState !== 'visible') return
      const now = Date.now()
      if (now - lastForegroundSyncRef.current < FOREGROUND_REFRESH_INTERVAL_MS) return
      lastForegroundSyncRef.current = now
      void reconcileLiveBootstrap(queryClient).catch(() => undefined)
    }
    const handlePageHide = () => persistIosWorkspaceSnapshot(queryClient)
    let snapshotTimer: number | undefined
    const unsubscribeCache = queryClient.getQueryCache().subscribe((event) => {
      if (event.type !== 'updated' || event.action.type !== 'success') return
      const key = event.query.queryKey as readonly unknown[]
      const isWorkspaceQuery =
        key[0] === 'groups' ||
        key[0] === 'pending-tasks' ||
        (key[0] === 'tasks' && key[1] === 'all' && key[2] === 'open' && key[3] === 'infinite' && key[4] === '')
      if (!isWorkspaceQuery) return
      if (snapshotTimer !== undefined) window.clearTimeout(snapshotTimer)
      snapshotTimer = window.setTimeout(() => {
        snapshotTimer = undefined
        persistIosWorkspaceSnapshot(queryClient)
      }, 400)
    })
    document.addEventListener('visibilitychange', handleVisibilityChange)
    window.addEventListener('pagehide', handlePageHide)
    return () => {
      if (snapshotTimer !== undefined) window.clearTimeout(snapshotTimer)
      unsubscribeCache()
      document.removeEventListener('visibilitychange', handleVisibilityChange)
      window.removeEventListener('pagehide', handlePageHide)
    }
  }, [queryClient, sessionQuery.data?.signed_in])

  // Account actions replace the open account sheet's history entry so Back returns to the prior screen.
  function openCompletedTasks() { void navigate('/tasks/completed?group=all', { replace: true }) }
  function openSettings() { void navigate('/settings', { replace: true }) }

  return {
    sessionQuery,
    timezoneSync,
    topBarAction,
    shellActions,
    accountInitials,
    logout,
    openCompletedTasks,
    openSettings,
  }
}
