import { lazy, Suspense } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Navigate, useSearchParams } from 'react-router-dom'

import { iosBuild } from '../lib/ios'
import { ApiError } from '../lib/api'
import { fetchSessionStatusForQuery, useBootstrapSyncState } from '../lib/bootstrap'
import { defaultSignedInPath } from '../lib/device'

const OfflineCapture = lazy(() =>
  import('./capture/OfflineCapture').then((module) => ({ default: module.OfflineCapture }))
)

type AuthErrorCode = 'email_not_allowed'

function resolveAuthErrorCode(rawCode: string | null): AuthErrorCode | null {
  return rawCode === 'email_not_allowed' ? rawCode : null
}

function RootSessionLoading() {
  return (
    <main className="safe-area-shell min-h-screen bg-surface text-on-surface">
      <div className="mx-auto flex min-h-screen w-full max-w-md items-center px-4">
        <section className="w-full space-y-3 text-center" aria-busy="true">
          <p className="font-body text-xs uppercase tracking-[0.15em] text-on-surface-variant">
            Session check
          </p>
          <h1 className="font-display text-3xl font-extrabold tracking-[-0.02em] text-on-surface">Opening Gust</h1>
          <p className="font-body text-sm leading-6 text-on-surface-variant">
            Verifying your current session.
          </p>
        </section>
      </div>
    </main>
  )
}

function RootSessionError({ onRetry }: { onRetry: () => void }) {
  return (
    <main className="safe-area-shell min-h-screen bg-surface text-on-surface">
      <div className="mx-auto flex min-h-screen w-full max-w-md items-center px-4">
        <section className="w-full space-y-4 text-center" role="alert">
          <div className="space-y-3">
            <p className="font-body text-xs uppercase tracking-[0.15em] text-on-surface-variant">
              Session check
            </p>
            <h1 className="font-display text-3xl font-extrabold tracking-[-0.02em] text-on-surface">
              Could not open Gust
            </h1>
            <p className="font-body text-sm leading-6 text-on-surface-variant">
              Gust could not verify your session. Check your connection and try again.
            </p>
          </div>
          <button
            type="button"
            className="inline-flex h-12 items-center justify-center rounded-pill bg-primary px-6 font-body text-sm font-semibold text-on-primary transition-transform active:scale-95"
            onClick={onRetry}
          >
            Try again
          </button>
        </section>
      </div>
    </main>
  )
}

type RootSessionResolutionProps = {
  authErrorCode: AuthErrorCode | null
  isError: boolean
  isLoading: boolean
  isSignedIn: boolean
  onRetry: () => void
}

function RootSessionResolution({
  authErrorCode,
  isError,
  isLoading,
  isSignedIn,
  onRetry,
}: RootSessionResolutionProps) {
  if (isLoading) {
    return <RootSessionLoading />
  }

  if (isSignedIn) {
    return <Navigate to={defaultSignedInPath()} replace />
  }

  if (isError && !authErrorCode) {
    return iosBuild ? (
      <Suspense fallback={<RootSessionLoading />}>
        <OfflineCapture onReconnect={onRetry} />
      </Suspense>
    ) : (
      <RootSessionError onRetry={onRetry} />
    )
  }

  return <Navigate to={authErrorCode ? `/login?auth_error=${authErrorCode}` : '/login'} replace />
}

export function RootRoute() {
  const [searchParams] = useSearchParams()
  const queryClient = useQueryClient()
  const bootstrapSync = useBootstrapSyncState()
  const sessionQuery = useQuery({
    queryKey: ['session-status'],
    queryFn: () => fetchSessionStatusForQuery(queryClient),
    retry: false,
  })

  const authErrorCode =
    resolveAuthErrorCode(searchParams.get('auth_error')) ??
    bootstrapSync.authErrorCode ??
    (sessionQuery.error instanceof ApiError && sessionQuery.error.code === 'auth_email_not_allowed'
      ? 'email_not_allowed'
      : null)

  return (
    <RootSessionResolution
      authErrorCode={authErrorCode}
      isError={sessionQuery.isError}
      isLoading={sessionQuery.isLoading}
      isSignedIn={sessionQuery.data?.signed_in === true}
      onRetry={() => {
        void sessionQuery.refetch()
      }}
    />
  )
}
