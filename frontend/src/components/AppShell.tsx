import { lazy, Suspense, useEffect, useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Navigate, Outlet, useLocation, useNavigate } from 'react-router-dom'

import { useAppShellController } from '../hooks/useAppShellController'
import { useShellSheets } from '../hooks/useShellSheets'
import { gustNative, iosBuild } from '../lib/ios'
import { reconcileLiveBootstrap, useBootstrapSyncState } from '../lib/bootstrap'
import { useNotifications } from './Notifications'
import { ApiError, type SessionStatus } from '../lib/api'
import { resolveLoginPath } from '../lib/sessionPresentation'
import { useCaptureController } from '../routes/capture/useCaptureController'
import { AppShellActionsContext, MobileShellContext } from './AppShellActions'
import { AppShellLoading, BottomNavigation } from './AppShellView'
import { PortraitOrientationGuard } from './PortraitOrientationGuard'
import { AccountSheet } from './shell/AccountSheet'
import { TimezoneSyncGate } from './TimezoneSyncGate'

const loadCaptureSheet = () =>
  import('../routes/capture/CaptureSheet').then((module) => ({ default: module.CaptureSheet }))
const CaptureSheet = lazy(loadCaptureSheet)
const ReviewSheet = lazy(() =>
  import('../routes/capture/ReviewSheet').then((module) => ({ default: module.ReviewSheet }))
)
const CaptureEditModal = lazy(() =>
  import('../routes/capture/CaptureView').then((module) => ({ default: module.CaptureEditModal }))
)
const OfflineCapture = lazy(() =>
  import('../routes/capture/OfflineCapture').then((module) => ({ default: module.OfflineCapture }))
)

export function AppShell() {
  const location = useLocation()
  const controller = useAppShellController()
  const bootstrapSync = useBootstrapSyncState()
  const { sessionQuery } = controller

  if (bootstrapSync.authErrorCode === 'email_not_allowed') {
    return <Navigate to="/login?auth_error=email_not_allowed" replace />
  }
  if (sessionQuery.isLoading) return <AppShellLoading />
  const isAuthRejection = sessionQuery.error instanceof ApiError && (
    sessionQuery.error.code === 'auth_email_not_allowed' ||
    sessionQuery.error.status === 401 ||
    sessionQuery.error.status === 403
  )
  if (iosBuild && sessionQuery.isError && !isAuthRejection) {
    return (
      <Suspense fallback={<AppShellLoading />}>
        <OfflineCapture onReconnect={() => void sessionQuery.refetch()} />
      </Suspense>
    )
  }
  const loginPath = resolveLoginPath(sessionQuery, location.pathname, location.search)
  if (loginPath) return <Navigate to={loginPath} replace />
  if (!controller.timezoneSync.isReady) return <TimezoneSyncGate isError={controller.timezoneSync.isError} onRetry={() => void controller.timezoneSync.retry()} />
  return <SignedInShell controller={controller} session={sessionQuery.data!} />
}

function BootstrapSyncBar({ onOpenOfflineCapture }: { onOpenOfflineCapture: () => void }) {
  const queryClient = useQueryClient()
  const sync = useBootstrapSyncState()
  if (!iosBuild || !sync.fromCache) return null
  if (sync.phase === 'syncing') {
    return (
      <div
        role="status"
        aria-live="polite"
        className="mt-2 flex items-center justify-center gap-2 rounded-pill bg-surface-container-high/85 px-3 py-1.5 text-xs font-medium text-on-surface-variant ring-1 ring-outline/40"
      >
        <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-primary" aria-hidden="true" />
        <span>Updating tasks…</span>
      </div>
    )
  }
  if (sync.phase === 'offline') {
    return (
      <div
        role="status"
        aria-live="polite"
        className="mt-2 flex items-center justify-between gap-2 rounded-2xl bg-surface-container-high px-3 py-2 text-xs text-on-surface ring-1 ring-outline/50"
      >
        <span className="font-medium text-on-surface-variant">Offline · Saved view</span>
        <div className="flex shrink-0 items-center gap-1.5">
          <button
            type="button"
            onClick={onOpenOfflineCapture}
            className="rounded-pill bg-surface-container-highest px-2.5 py-1 font-semibold text-on-surface active:scale-95"
          >
            Offline capture
          </button>
          <button
            type="button"
            onClick={() => void reconcileLiveBootstrap(queryClient).catch(() => undefined)}
            className="rounded-pill bg-primary px-2.5 py-1 font-semibold text-on-primary active:scale-95"
          >
            Retry
          </button>
        </div>
      </div>
    )
  }
  return null
}

function SignedInShell({ controller, session }: { controller: ReturnType<typeof useAppShellController>; session: SessionStatus }) {
  const { pathname } = useLocation()
  const queryClient = useQueryClient()
  const sheets = useShellSheets()
  const { openSheet } = sheets
  const [showOfflineCapture, setShowOfflineCapture] = useState(false)
  const [captureSheetMounted, setCaptureSheetMounted] = useState(() => sheets.activeSheet === 'capture')
  const sessionVerified = session.signed_in && (!iosBuild || Boolean(session.csrf_token))
  useAppleTaskNavigation(openSheet, sessionVerified)
  const capture = useCaptureController({ isActive: sheets.activeSheet === 'capture' || sheets.activeSheet === 'review' })
  const pendingReviewCount = capture.queries.pendingTasks.length
  const shouldMountCaptureSheet =
    captureSheetMounted ||
    sheets.activeSheet === 'capture' ||
    capture.recorder.isRecording ||
    capture.mutations.voice.isPending ||
    capture.mutations.nativeVoice.isPending ||
    capture.mutations.text.isPending
  useEffect(() => {
    if (shouldMountCaptureSheet && !captureSheetMounted) {
      setCaptureSheetMounted(true)
    }
  }, [captureSheetMounted, shouldMountCaptureSheet])
  useEffect(() => {
    if (iosBuild && capture.native.isRecording && sheets.activeSheet !== 'capture') {
      openSheet('capture')
    }
  }, [capture.native.isRecording, openSheet, sheets.activeSheet])
  useEffect(() => {
    // Preload the primary capture sheet after initial paint so tapping + stays instant.
    const timer = window.setTimeout(() => {
      void loadCaptureSheet()
    }, 400)
    return () => window.clearTimeout(timer)
  }, [])
  const shellContext = useMemo(
    () => ({ topBarAction: controller.topBarAction, pendingReviewCount, openSheet }),
    [controller.topBarAction, openSheet, pendingReviewCount]
  )

  if (showOfflineCapture) {
    return (
      <Suspense fallback={<AppShellLoading />}>
        <OfflineCapture
          onReconnect={() => {
            setShowOfflineCapture(false)
            void reconcileLiveBootstrap(queryClient).catch(() => undefined)
          }}
        />
      </Suspense>
    )
  }

  return (
    <div className="safe-area-shell min-h-screen text-on-surface">
      <PortraitOrientationGuard />
      <MobileShellContext.Provider value={shellContext}>
        <div className="mx-auto flex min-h-screen w-full max-w-md flex-col px-5 pb-[calc(var(--safe-area-bottom)+9.5rem)]">
          <BootstrapSyncBar onOpenOfflineCapture={() => setShowOfflineCapture(true)} />
          <AppShellActionsContext.Provider value={controller.shellActions}>
            <main key={pathname} className="animate-route-in flex-1"><Outlet /></main>
          </AppShellActionsContext.Provider>
        </div>
        <BottomNavigation
          isAccountOpen={sheets.activeSheet === 'account'}
          onAccount={() => openSheet('account')}
          onCapture={() => openSheet('capture', 'record')}
        />
        <AccountSheet
          open={sheets.activeSheet === 'account'}
          onClose={sheets.closeSheet}
          email={session.user?.email}
          displayName={session.user?.display_name}
          initials={controller.accountInitials}
          isLoggingOut={controller.logout.isPending}
          onCompletedTasks={controller.openCompletedTasks}
          onSettings={controller.openSettings}
          onLogout={() => controller.logout.mutate()}
        />
        <Suspense fallback={null}>
          {shouldMountCaptureSheet ? (
            <CaptureSheet
              controller={capture}
              open={sheets.activeSheet === 'capture'}
              launchMode={sheets.captureMode}
              onConsumeLaunchMode={sheets.consumeCaptureMode}
              onClose={sheets.closeSheet}
              onReopen={() => openSheet('capture')}
              onOpenReview={() => openSheet('review')}
            />
          ) : null}
          {sheets.activeSheet === 'review' ? (
            <ReviewSheet controller={capture} open={true} onClose={sheets.closeSheet} onCapture={() => openSheet('capture', 'record')} />
          ) : null}
          {capture.state.editTask ? (
            <CaptureEditModal
              task={capture.state.editTask}
              groups={capture.queries.groups.data ?? []}
              csrfToken={capture.queries.session.data?.csrf_token ?? null}
              onClose={() => capture.state.setEditTask(null)}
              onSave={() => capture.review.refresh(capture.state.reviewCaptureId)}
            />
          ) : null}
        </Suspense>
      </MobileShellContext.Provider>
    </div>
  )
}

function useAppleTaskNavigation(
  openSheet: ReturnType<typeof useShellSheets>['openSheet'],
  sessionVerified: boolean
) {
  const navigate = useNavigate()
  const { notifyError } = useNotifications()
  useEffect(() => {
    if (!iosBuild || !sessionVerified) return
    let active = true
    const open = () => void gustNative.takePushTask().then(({ taskId, openReview }) => {
      if (!active) return
      if (taskId) void navigate(`/tasks?group=all&task=${encodeURIComponent(taskId)}`)
      else if (openReview) openSheet('review')
    }).catch(() => { if (active) notifyError('Gust could not open the reminder.') })
    const subscription = gustNative.addListener('pushChanged', open)
    void subscription.catch(() => { if (active) notifyError('Gust could not listen for reminder taps.') })
    open()
    return () => {
      active = false
      void subscription.then((handle) => handle.remove()).catch(() => undefined)
    }
  }, [navigate, notifyError, openSheet, sessionVerified])
}
