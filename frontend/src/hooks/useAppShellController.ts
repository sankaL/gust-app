import { type ReactNode, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'

import { ApiError, getSessionStatus, logoutSession } from '../lib/api'
import { buildAvatarLabel } from '../lib/sessionPresentation'
import { useNotifications } from '../components/Notifications'
import { useSessionTimezoneSync } from './useSessionTimezoneSync'

function useLogout({ token, onError }: { token?: string | null; onError: (message: string) => void }) {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  return useMutation({
    mutationFn: () => {
      if (!token) throw new ApiError('Your session is missing a CSRF token.', 'csrf_missing', 403)
      return logoutSession(token)
    },
    onSuccess: () => { queryClient.clear(); void navigate('/login', { replace: true }) },
    onError: (error) => onError(error instanceof ApiError ? error.message : 'Logout failed. Refresh and try again.'),
  })
}

export function useAppShellController() {
  const navigate = useNavigate()
  const { notifyError } = useNotifications()
  const sessionQuery = useQuery({ queryKey: ['session-status'], queryFn: getSessionStatus, retry: false })
  const timezoneSync = useSessionTimezoneSync(sessionQuery.data)
  const [topBarAction, setTopBarAction] = useState<ReactNode | null>(null)
  const shellActions = useMemo(() => ({ setTopBarAction }), [])
  const logout = useLogout({ token: sessionQuery.data?.csrf_token, onError: notifyError })
  const user = sessionQuery.data?.user
  const accountInitials = user ? buildAvatarLabel(user.display_name, user.email) : 'G'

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
