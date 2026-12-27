import { act, render, screen, waitFor } from '@testing-library/react'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { BootstrapPayload } from '../lib/api'
import { createAppQueryClient } from '../lib/queryTuning'

const mocks = vi.hoisted(() => ({
  bootstrap: vi.fn(),
  awaitBootstrap: vi.fn(),
  saveSnapshot: vi.fn<(options: { body: string }) => Promise<void>>(() => Promise.resolve()),
  request: vi.fn(),
  setTheme: vi.fn(() => Promise.resolve()),
  recordingState: vi.fn(() => Promise.resolve({ recording: false, seconds: 0 })),
  drafts: vi.fn(() => Promise.resolve({ drafts: [] })),
  takePushTask: vi.fn(() => Promise.resolve({})),
  addListener: vi.fn(() => Promise.resolve({ remove: vi.fn(() => Promise.resolve()) })),
}))

vi.mock('../lib/ios', () => ({
  iosBuild: true,
  nativeLocalPort: () => undefined,
  gustNative: {
    bootstrap: mocks.bootstrap,
    awaitBootstrap: mocks.awaitBootstrap,
    saveSnapshot: mocks.saveSnapshot,
    request: mocks.request,
    setTheme: mocks.setTheme,
    recordingState: mocks.recordingState,
    drafts: mocks.drafts,
    takePushTask: mocks.takePushTask,
    addListener: mocks.addListener,
    haptic: vi.fn(() => Promise.resolve()),
  },
}))

import { AppShell } from '../components/AppShell'
import { AppProviders } from '../providers'
import { LoginRoute } from '../routes/LoginRoute'
import { RootRoute } from '../routes/RootRoute'
import { TasksRoute } from '../routes/TasksRoute'
import {
  getBootstrapSyncState,
  hydrateBootstrapPayload,
  persistIosWorkspaceSnapshot,
  prepareIosStartup,
  resetBootstrapState,
} from '../lib/bootstrap'

function makeBootstrapPayload(overrides: Partial<BootstrapPayload> = {}): BootstrapPayload {
  const browserTimezone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  return {
    signed_in: true,
    user: {
      id: '11111111-1111-1111-1111-111111111111',
      email: 'user@example.com',
      display_name: 'Gust User',
    },
    timezone: browserTimezone,
    inbox_group_id: 'inbox-1',
    csrf_token: 'live-csrf-token',
    groups: [
      {
        id: 'inbox-1',
        name: 'Inbox',
        description: null,
        is_system: true,
        system_key: 'inbox',
        open_task_count: 1,
        completed_task_count: 0,
      },
    ],
    tasks: {
      items: [
        {
          id: 'task-cached-1',
          title: 'Cached startup task',
          description: null,
          series_id: null,
          recurrence_frequency: null,
          status: 'open',
          needs_review: false,
          due_date: null,
          reminder_at: null,
          due_bucket: 'no_date',
          group: { id: 'inbox-1', name: 'Inbox', is_system: true },
          completed_at: null,
          deleted_at: null,
          created_at: '2026-12-20T12:00:00Z',
          updated_at: '2026-12-20T12:00:00Z',
          subtask_count: 0,
        },
      ],
      has_more: false,
      next_cursor: null,
    },
    pending_tasks: [],
    ...overrides,
  }
}

function renderIosApp(queryClient: ReturnType<typeof createAppQueryClient>, initialPath = '/') {
  const router = createMemoryRouter(
    [
      { path: '/', element: <RootRoute /> },
      { path: '/login', element: <LoginRoute /> },
      {
        path: '/',
        element: <AppShell />,
        children: [{ path: 'tasks', element: <TasksRoute /> }],
      },
    ],
    { initialEntries: [initialPath] }
  )

  return {
    router,
    ...render(
      <AppProviders queryClient={queryClient}>
        <RouterProvider router={router} />
      </AppProviders>
    ),
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  resetBootstrapState()
})

afterEach(() => {
  resetBootstrapState()
})

describe('iOS instant startup bootstrap', () => {
  it('strips csrf_token when hydrating a disk snapshot and populates workspace queries', () => {
    const queryClient = createAppQueryClient()
    const payload = makeBootstrapPayload({ csrf_token: 'must-be-stripped' })

    const session = hydrateBootstrapPayload(queryClient, payload, { isSnapshot: true })

    expect(session.signed_in).toBe(true)
    expect(session.csrf_token).toBeNull()
    expect(queryClient.getQueryData(['groups'])).toEqual(payload.groups)
    expect(queryClient.getQueryData(['pending-tasks'])).toEqual([])
    expect(queryClient.getQueryData(['tasks', 'all', 'open', 'infinite', ''])).toEqual({
      pages: [payload.tasks],
      pageParams: [null],
    })
  })

  it('redirects immediately to /login when native Keychain has no stored session', async () => {
    const queryClient = createAppQueryClient()
    mocks.bootstrap.mockResolvedValue({ hasSession: false })

    await prepareIosStartup(queryClient)

    expect(mocks.awaitBootstrap).not.toHaveBeenCalled()
    expect(getBootstrapSyncState().phase).toBe('ready')

    const { router } = renderIosApp(queryClient, '/')
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'))
    expect(mocks.awaitBootstrap).not.toHaveBeenCalled()
  })

  it('hydrates immediately when native launch prefetch already completed', async () => {
    const queryClient = createAppQueryClient()
    const livePayload = makeBootstrapPayload({
      tasks: {
        items: [
          {
            ...makeBootstrapPayload().tasks!.items[0],
            id: 'task-live-1',
            title: 'Already-prefetched live task',
          },
        ],
        has_more: false,
        next_cursor: null,
      },
    })
    mocks.bootstrap.mockResolvedValue({
      hasSession: true,
      live: { status: 200, body: JSON.stringify(livePayload) },
    })

    await prepareIosStartup(queryClient)

    expect(mocks.awaitBootstrap).not.toHaveBeenCalled()
    expect(getBootstrapSyncState()).toMatchObject({ phase: 'ready', fromCache: false })

    renderIosApp(queryClient, '/')

    expect(await screen.findByText('Already-prefetched live task')).toBeInTheDocument()
    expect(screen.queryByText('Opening Gust')).not.toBeInTheDocument()
    expect(screen.queryByText('Aligning your task dates')).not.toBeInTheDocument()
    expect(screen.queryByText('Updating tasks…')).not.toBeInTheDocument()
  })

  it('renders cached tasks immediately while live bootstrap reconciles in the background', async () => {
    const queryClient = createAppQueryClient()
    const snapshot = makeBootstrapPayload({ csrf_token: null, cached_at: Date.now() - 10_000 })
    const live = makeBootstrapPayload({
      csrf_token: 'fresh-live-csrf',
      tasks: {
        items: [
          {
            ...snapshot.tasks!.items[0],
            id: 'task-fresh-1',
            title: 'Freshly synced task',
          },
        ],
        has_more: false,
        next_cursor: null,
      },
    })

    let resolveLive!: (value: { status: number; body: string }) => void
    mocks.bootstrap.mockResolvedValue({
      hasSession: true,
      snapshot: JSON.stringify(snapshot),
    })
    mocks.awaitBootstrap.mockReturnValue(
      new Promise<{ status: number; body: string }>((resolve) => {
        resolveLive = resolve
      })
    )

    await prepareIosStartup(queryClient)
    renderIosApp(queryClient, '/tasks?group=all')

    // Snapshot renders immediately without blocking session/timezone screens.
    expect(screen.getByText('Cached startup task')).toBeInTheDocument()
    expect(screen.getByText('Updating tasks…')).toBeInTheDocument()
    expect(screen.queryByText('Aligning your task dates')).not.toBeInTheDocument()
    // Native recorder/push calls wait until live verification finishes.
    expect(mocks.recordingState).not.toHaveBeenCalled()
    expect(mocks.takePushTask).not.toHaveBeenCalled()

    await act(async () => {
      resolveLive({ status: 200, body: JSON.stringify(live) })
      await Promise.resolve()
    })

    expect(await screen.findByText('Freshly synced task')).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByText('Updating tasks…')).not.toBeInTheDocument())
    await waitFor(() => expect(mocks.takePushTask).toHaveBeenCalled())
  })

  it('fails closed and wipes cached workspace data if live bootstrap rejects with 403 allowlist error', async () => {
    const queryClient = createAppQueryClient()
    const snapshot = makeBootstrapPayload({ csrf_token: null })
    let resolveLive!: (value: { status: number; body: string }) => void

    mocks.bootstrap.mockResolvedValue({
      hasSession: true,
      snapshot: JSON.stringify(snapshot),
    })
    mocks.awaitBootstrap.mockReturnValue(
      new Promise<{ status: number; body: string }>((resolve) => {
        resolveLive = resolve
      })
    )

    await prepareIosStartup(queryClient)
    const { router } = renderIosApp(queryClient, '/tasks?group=all')
    expect(screen.getByText('Cached startup task')).toBeInTheDocument()

    await act(async () => {
      resolveLive({
        status: 403,
        body: JSON.stringify({
          error: {
            code: 'auth_email_not_allowed',
            message: 'This account is not allowed.',
          },
        }),
      })
      await Promise.resolve()
    })

    await waitFor(() => expect(router.state.location.pathname).toBe('/login'))
    expect(router.state.location.search).toContain('auth_error=email_not_allowed')
    expect(queryClient.getQueryData(['groups'])).toBeUndefined()
  })

  it('keeps cached tasks browsable with an offline bar when live bootstrap cannot reach the server', async () => {
    const queryClient = createAppQueryClient()
    const snapshot = makeBootstrapPayload({ csrf_token: null })
    let rejectLive!: (reason: Error) => void

    mocks.bootstrap.mockResolvedValue({
      hasSession: true,
      snapshot: JSON.stringify(snapshot),
    })
    mocks.awaitBootstrap.mockReturnValue(
      new Promise((_resolve, reject) => {
        rejectLive = reject
      })
    )

    await prepareIosStartup(queryClient)
    renderIosApp(queryClient, '/tasks?group=all')
    expect(screen.getByText('Cached startup task')).toBeInTheDocument()

    await act(async () => {
      rejectLive(new Error('Gust could not reach the server.'))
      await Promise.resolve()
    })

    expect(await screen.findByText('Offline · Saved view')).toBeInTheDocument()
    expect(screen.getByText('Cached startup task')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Offline capture' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
  })

  it('persists sanitized zero-token workspace snapshots when backgrounded', () => {
    const queryClient = createAppQueryClient()
    const payload = makeBootstrapPayload({ csrf_token: 'secret-csrf-token' })
    hydrateBootstrapPayload(queryClient, payload, { isSnapshot: false })

    persistIosWorkspaceSnapshot(queryClient)

    expect(mocks.saveSnapshot).toHaveBeenCalledTimes(1)
    const saved = JSON.parse(mocks.saveSnapshot.mock.calls[0][0].body) as BootstrapPayload
    expect(saved.signed_in).toBe(true)
    expect(saved.csrf_token).toBeNull()
    expect(saved.tasks?.items[0]?.title).toBe('Cached startup task')
  })
})
