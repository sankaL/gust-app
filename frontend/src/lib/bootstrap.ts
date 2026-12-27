import { useSyncExternalStore } from 'react'
import type { InfiniteData, QueryClient } from '@tanstack/react-query'

import {
  ApiError,
  getSessionStatus,
  parseNativeResponse,
  type BootstrapPayload,
  type ExtractedTask,
  type GroupSummary,
  type PaginatedTasksResponse,
  type SessionStatus,
} from './api'
import { gustNative, iosBuild, nativeLocalPort, type NativeBootstrapPeek } from './ios'

export type BootstrapSyncPhase = 'idle' | 'syncing' | 'offline' | 'ready'

export type BootstrapSyncState = {
  phase: BootstrapSyncPhase
  fromCache: boolean
  cachedAt: number | null
  authErrorCode: 'email_not_allowed' | null
}

const SIGNED_OUT_SESSION: SessionStatus = {
  signed_in: false,
  user: null,
  timezone: null,
  inbox_group_id: null,
  csrf_token: null,
}

const INITIAL_SYNC_STATE: BootstrapSyncState = {
  phase: 'idle',
  fromCache: false,
  cachedAt: null,
  authErrorCode: null,
}

const NATIVE_PEEK_TIMEOUT_MS = 120

let syncState: BootstrapSyncState = INITIAL_SYNC_STATE
const listeners = new Set<() => void>()
let activeLiveBootstrap: Promise<SessionStatus> | null = null

function setSyncState(next: BootstrapSyncState) {
  syncState = next
  for (const listener of listeners) {
    listener()
  }
}

function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export function getBootstrapSyncState(): BootstrapSyncState {
  return syncState
}

export function useBootstrapSyncState(): BootstrapSyncState {
  return useSyncExternalStore(subscribe, getBootstrapSyncState, getBootstrapSyncState)
}

export function resetBootstrapState() {
  activeLiveBootstrap = null
  setSyncState(INITIAL_SYNC_STATE)
}

function extractSessionStatus(payload: BootstrapPayload, stripCsrf: boolean): SessionStatus {
  return {
    signed_in: payload.signed_in,
    user: payload.user,
    timezone: payload.timezone,
    inbox_group_id: payload.inbox_group_id,
    csrf_token: stripCsrf ? null : payload.csrf_token,
  }
}

function isValidBootstrapPayload(value: unknown): value is BootstrapPayload {
  if (!value || typeof value !== 'object') return false
  const candidate = value as Record<string, unknown>
  return typeof candidate.signed_in === 'boolean'
}

export function hydrateBootstrapPayload(
  queryClient: QueryClient,
  payload: BootstrapPayload,
  { isSnapshot }: { isSnapshot: boolean }
): SessionStatus {
  const session = extractSessionStatus(payload, isSnapshot)
  const updatedAt = Date.now()

  if (!session.signed_in) {
    queryClient.removeQueries({ queryKey: ['groups'] })
    queryClient.removeQueries({ queryKey: ['tasks'] })
    queryClient.removeQueries({ queryKey: ['pending-tasks'] })
    queryClient.removeQueries({ queryKey: ['extracted-tasks'] })
    queryClient.removeQueries({ queryKey: ['task-detail'] })
    queryClient.setQueryData<SessionStatus>(['session-status'], SIGNED_OUT_SESSION, { updatedAt })
    return SIGNED_OUT_SESSION
  }

  queryClient.setQueryData<SessionStatus>(['session-status'], session, { updatedAt })

  if (Array.isArray(payload.groups)) {
    queryClient.setQueryData(['groups'], payload.groups, { updatedAt })
  }

  if (payload.tasks && Array.isArray(payload.tasks.items)) {
    queryClient.setQueryData<InfiniteData<PaginatedTasksResponse, string | null>>(
      ['tasks', 'all', 'open', 'infinite', ''],
      {
        pages: [payload.tasks],
        pageParams: [null],
      },
      { updatedAt }
    )
  }

  if (Array.isArray(payload.pending_tasks)) {
    queryClient.setQueryData(['pending-tasks'], payload.pending_tasks, { updatedAt })
  }

  return session
}

function clearWorkspaceForAuthFailure(
  queryClient: QueryClient,
  error: ApiError
): void {
  queryClient.clear()
  queryClient.setQueryData<SessionStatus>(['session-status'], SIGNED_OUT_SESSION, {
    updatedAt: Date.now(),
  })
  setSyncState({
    phase: 'ready',
    fromCache: false,
    cachedAt: null,
    authErrorCode: error.code === 'auth_email_not_allowed' ? 'email_not_allowed' : null,
  })
}

export function reconcileLiveBootstrap(queryClient: QueryClient): Promise<SessionStatus> {
  if (activeLiveBootstrap) return activeLiveBootstrap

  setSyncState({
    ...syncState,
    phase: 'syncing',
    authErrorCode: null,
  })

  const run = (async (): Promise<SessionStatus> => {
    try {
      const response = await gustNative.awaitBootstrap({ localPort: nativeLocalPort() })
      const payload = parseNativeResponse<BootstrapPayload>(response)
      if (!isValidBootstrapPayload(payload)) {
        throw new ApiError('Gust received an unreadable response.', 'native_response_invalid', 502)
      }
      const session = hydrateBootstrapPayload(queryClient, payload, { isSnapshot: false })
      setSyncState({
        phase: 'ready',
        fromCache: false,
        cachedAt: null,
        authErrorCode: null,
      })
      return session
    } catch (error) {
      if (
        error instanceof ApiError &&
        (error.status === 401 || error.status === 403 || error.code === 'auth_email_not_allowed')
      ) {
        clearWorkspaceForAuthFailure(queryClient, error)
        throw error
      }
      setSyncState({
        ...syncState,
        phase: 'offline',
      })
      throw error
    }
  })()

  activeLiveBootstrap = run
  const clearActive = () => {
    if (activeLiveBootstrap === run) {
      activeLiveBootstrap = null
    }
  }
  void run.then(clearActive, clearActive)
  return run
}

export function waitForLiveBootstrap(): Promise<SessionStatus | null> {
  if (!activeLiveBootstrap) return Promise.resolve(null)
  return activeLiveBootstrap.catch(() => null)
}

async function peekNativeBootstrapWithTimeout(): Promise<NativeBootstrapPeek | null> {
  let timeoutId: number | undefined
  try {
    return await Promise.race([
      gustNative.bootstrap({ localPort: nativeLocalPort() }),
      new Promise<null>((resolve) => {
        timeoutId = window.setTimeout(() => resolve(null), NATIVE_PEEK_TIMEOUT_MS)
      }),
    ])
  } catch {
    return null
  } finally {
    if (timeoutId !== undefined) window.clearTimeout(timeoutId)
  }
}

/**
 * Hydrates QueryClient before first React paint on iOS using the native Keychain/snapshot peek
 * and kicks off live reconciliation against the native T=0ms prefetch when needed.
 */
export async function prepareIosStartup(queryClient: QueryClient): Promise<void> {
  if (!iosBuild) return

  const peek = await peekNativeBootstrapWithTimeout()
  if (!peek) return

  if (peek.live) {
    try {
      const livePayload = parseNativeResponse<BootstrapPayload>(peek.live)
      if (isValidBootstrapPayload(livePayload)) {
        hydrateBootstrapPayload(queryClient, livePayload, { isSnapshot: false })
        setSyncState({
          phase: 'ready',
          fromCache: false,
          cachedAt: null,
          authErrorCode: null,
        })
        return
      }
    } catch (error) {
      if (
        error instanceof ApiError &&
        (error.status === 401 || error.status === 403 || error.code === 'auth_email_not_allowed')
      ) {
        clearWorkspaceForAuthFailure(queryClient, error)
        return
      }
    }
  }

  if (!peek.hasSession) {
    queryClient.setQueryData<SessionStatus>(['session-status'], SIGNED_OUT_SESSION, {
      updatedAt: Date.now(),
    })
    setSyncState({
      phase: 'ready',
      fromCache: false,
      cachedAt: null,
      authErrorCode: null,
    })
    return
  }

  if (peek.snapshot) {
    try {
      const parsed = JSON.parse(peek.snapshot) as unknown
      if (isValidBootstrapPayload(parsed) && parsed.signed_in) {
        hydrateBootstrapPayload(queryClient, parsed, { isSnapshot: true })
        setSyncState({
          phase: 'syncing',
          fromCache: true,
          cachedAt: typeof parsed.cached_at === 'number' ? parsed.cached_at : null,
          authErrorCode: null,
        })
      }
    } catch {
      // Corrupt snapshot is ignored; live bootstrap will populate fresh data.
    }
  }

  void reconcileLiveBootstrap(queryClient).catch(() => undefined)
}

export function fetchSessionStatusForQuery(queryClient: QueryClient): Promise<SessionStatus> {
  if (iosBuild) {
    return reconcileLiveBootstrap(queryClient)
  }
  return getSessionStatus()
}

/**
 * Persists a sanitized (zero-token) workspace snapshot to native file-protected storage when the
 * user backgrounds Gust so the next cold start reflects their latest edits in <100ms.
 */
export function persistIosWorkspaceSnapshot(queryClient: QueryClient): void {
  if (!iosBuild) return
  const session = queryClient.getQueryData<SessionStatus>(['session-status'])
  if (!session?.signed_in || !session.user || !session.csrf_token) return

  const groups = queryClient.getQueryData<GroupSummary[]>(['groups'])
  const infiniteTasks = queryClient.getQueryData<InfiniteData<PaginatedTasksResponse, string | null>>([
    'tasks',
    'all',
    'open',
    'infinite',
    '',
  ])
  const firstPage = infiniteTasks?.pages?.[0] ?? null
  const pendingTasks = queryClient.getQueryData<ExtractedTask[]>(['pending-tasks']) ?? []

  if (!groups && !firstPage) return

  const payload: BootstrapPayload = {
    signed_in: true,
    user: session.user,
    timezone: session.timezone,
    inbox_group_id: session.inbox_group_id,
    csrf_token: null,
    groups: groups ?? [],
    tasks: firstPage,
    pending_tasks: pendingTasks,
  }
  void gustNative.saveSnapshot({ body: JSON.stringify(payload) }).catch(() => undefined)
}
