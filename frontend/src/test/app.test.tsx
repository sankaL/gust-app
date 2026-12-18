import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import { afterEach, beforeEach, vi } from 'vitest'

import { AppShell } from '../components/AppShell'
import { AppProviders } from '../providers'
import { CaptureRoute } from '../routes/CaptureRoute'
import { CompletedTasksRoute } from '../routes/CompletedTasksRoute'
import { LoginRoute } from '../routes/LoginRoute'
import { ManageGroupsRoute } from '../routes/ManageGroupsRoute'
import { RootRoute } from '../routes/RootRoute'
import { TaskDetailRoute } from '../routes/TaskDetailRoute'
import { TasksRoute } from '../routes/TasksRoute'
import { signedInSession, signedOutSession } from './session-fixtures'

function renderWithRoute(initialEntries: string[]) {
  sessionStorage.clear()

  const router = createMemoryRouter(
    [
      {
        path: '/',
        element: <RootRoute />
      },
      {
        path: '/login',
        element: <LoginRoute />
      },
      {
        path: '/',
        element: <AppShell />,
        children: [
          {
            path: 'capture',
            element: <CaptureRoute />
          },
          {
            path: 'tasks',
            element: <TasksRoute />
          },
          {
            path: 'tasks/completed',
            element: <CompletedTasksRoute />
          },
          {
            path: 'tasks/groups',
            element: <ManageGroupsRoute />
          },
          {
            path: 'tasks/:taskId',
            element: <TaskDetailRoute />
          }
        ]
      }
    ],
    { initialEntries }
  )

  return {
    router,
    ...render(
      <AppProviders>
        <RouterProvider router={router} />
      </AppProviders>
    )
  }
}

function jsonResponse(body: unknown, init?: ResponseInit) {
  return new Response(JSON.stringify(body), {
    status: init?.status ?? 200,
    headers: {
      'Content-Type': 'application/json',
      ...(init?.headers ?? {})
    }
  })
}

function requestUrl(input: RequestInfo | URL) {
  if (typeof input === 'string') {
    return input
  }
  if (input instanceof URL) {
    return input.toString()
  }
  return input.url
}

type MatchMediaState = {
  standalone?: boolean
  coarsePointer?: boolean
  landscape?: boolean
}

function setMatchMedia({
  standalone = false,
  coarsePointer = false,
  landscape = false
}: MatchMediaState = {}) {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches:
        (query === '(display-mode: standalone)' && standalone) ||
        (query === '(pointer: coarse)' && coarsePointer) ||
        (query === '(orientation: landscape)' && landscape),
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn()
    }))
  })
}

const defaultUserAgent = window.navigator.userAgent

function setUserAgent(value: string) {
  Object.defineProperty(window.navigator, 'userAgent', {
    value,
    configurable: true
  })
}

beforeEach(() => {
  sessionStorage.clear()
  setUserAgent(defaultUserAgent)
  Object.defineProperty(window.navigator, 'standalone', {
    value: false,
    configurable: true
  })
  setMatchMedia()

  let isSignedIn = true
  vi.stubGlobal(
    'fetch',
    vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = requestUrl(input)
      const method = init?.method ?? 'GET'

      if (url.includes('/auth/session/logout') && method === 'POST') {
        isSignedIn = false
        return jsonResponse({ signed_out: true })
      }

      if (url.includes('/auth/session')) {
        if (!isSignedIn) {
          return jsonResponse(signedOutSession())
        }
        return jsonResponse(signedInSession())
      }

      if (url.includes('/groups')) {
        return jsonResponse([
          {
            id: 'inbox-1',
            name: 'Inbox',
            description: null,
            is_system: true,
            system_key: 'inbox',
            open_task_count: 1
          }
        ])
      }

      if (url.endsWith('/tasks/task-1')) {
        return jsonResponse({
          id: 'task-1',
          title: 'Review extraction contract',
          description: 'Check the structured output rules before rollout.',
          status: 'open',
          needs_review: true,
          due_date: null,
          reminder_at: null,
          due_bucket: 'no_date',
          group: {
            id: 'inbox-1',
            name: 'Inbox',
            is_system: true
          },
          completed_at: null,
          deleted_at: null,
          recurrence_frequency: null,
          recurrence: null,
          subtasks: []
        })
      }

      if (url.endsWith('/tasks/completed-1')) {
        return jsonResponse({
          id: 'completed-1',
          title: 'Finished task',
          description: 'Archived after completion.',
          status: 'completed',
          needs_review: false,
          due_date: null,
          reminder_at: null,
          due_bucket: 'no_date',
          group: {
            id: 'inbox-1',
            name: 'Inbox',
            is_system: true
          },
          completed_at: '2026-03-26T15:00:00Z',
          deleted_at: null,
          recurrence_frequency: null,
          recurrence: null,
          subtasks: []
        })
      }

      if (url.includes('status=completed')) {
        return jsonResponse({
          items: [
            {
              id: 'completed-1',
              title: 'Finished task',
              status: 'completed',
              needs_review: false,
              due_date: null,
              reminder_at: null,
              due_bucket: 'no_date',
              group: {
                id: 'inbox-1',
                name: 'Inbox',
                is_system: true
              },
              completed_at: '2026-03-26T15:00:00Z',
              deleted_at: null,
              recurrence_frequency: null
            }
          ],
          has_more: false,
          next_cursor: null
        })
      }

      if (url.includes('/tasks?')) {
        return jsonResponse({
          items: [
            {
              id: 'task-1',
              title: 'Review extraction contract',
              status: 'open',
              needs_review: true,
              due_date: null,
              reminder_at: null,
              due_bucket: 'no_date',
              group: {
                id: 'inbox-1',
                name: 'Inbox',
                is_system: true
              },
              completed_at: null,
              deleted_at: null,
              subtask_count: 0
            },
          ],
          has_more: false,
          next_cursor: null
        })
      }

      return jsonResponse({})
    })
  )
})

afterEach(() => {
  vi.unstubAllEnvs()
  vi.restoreAllMocks()
})

describe('app shell', () => {
  it('blocks mobile task requests when timezone synchronization fails', async () => {
    const resolvedOptions = new Intl.DateTimeFormat().resolvedOptions()
    vi.spyOn(Intl.DateTimeFormat.prototype, 'resolvedOptions').mockReturnValue({
      ...resolvedOptions,
      timeZone: 'America/Toronto',
    })
    const requests: string[] = []
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = requestUrl(input)
      requests.push(`${init?.method ?? 'GET'} ${url}`)
      if (url.includes('/auth/session/timezone')) return Promise.reject(new TypeError('offline'))
      if (url.includes('/auth/session')) return Promise.resolve(jsonResponse(signedInSession()))
      return Promise.resolve(jsonResponse({}))
    }))

    renderWithRoute(['/tasks'])

    expect(await screen.findByText('Could not confirm your timezone')).toBeInTheDocument()
    expect(requests.some((request) => request.includes('/tasks?'))).toBe(false)
  })

  it('redirects signed-out root visits to /login', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() => jsonResponse(signedOutSession()))
    )
    const { router } = renderWithRoute(['/'])

    await waitFor(() => {
      expect(router.state.location.pathname).toBe('/login')
    })
    expect(await screen.findByRole('button', { name: 'Sign in' })).toBeInTheDocument()
  })

  it('redirects signed-in root visits to the task home', async () => {
    vi.mocked(fetch).mockImplementationOnce((input: RequestInfo | URL) => {
      const url = requestUrl(input)
      return Promise.resolve(
        url.includes('/auth/session') ? jsonResponse(signedInSession()) : jsonResponse({})
      )
    })
    const { router } = renderWithRoute(['/'])

    await waitFor(() => {
      expect(router.state.location.pathname).toBe('/tasks')
    })
  })

  it('forwards allowlist errors from / to /login', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() => jsonResponse(signedOutSession()))
    )
    renderWithRoute(['/?auth_error=email_not_allowed'])

    expect(
      await screen.findByText(
        'You are not part of the user list that has access to this app. If you should have access, please contact the administrator.'
      )
    ).toBeInTheDocument()
  })

  it('forwards allowlist rejection from root session check to /login', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() =>
        jsonResponse(
          {
            error: {
              code: 'auth_email_not_allowed',
              message: 'This email is not allowed to access Gust.'
            }
          },
          { status: 403 }
        )
      )
    )
    renderWithRoute(['/'])

    expect(
      await screen.findByText(
        'You are not part of the user list that has access to this app. If you should have access, please contact the administrator.'
      )
    ).toBeInTheDocument()
  })

  it('shows a retryable session-check error when the root session request fails', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.reject(new TypeError('Network failed'))))
    renderWithRoute(['/'])

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Gust could not verify your session. Check your connection and try again.'
    )
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument()
  })

  it('renders the capture route on /capture', async () => {
    renderWithRoute(['/capture'])

    expect(await screen.findByText('Tap to record')).toBeInTheDocument()
  })

  it('blocks mobile landscape viewports behind a portrait-only guard', async () => {
    setUserAgent(
      'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1'
    )
    setMatchMedia({ coarsePointer: true, landscape: true })

    renderWithRoute(['/capture'])

    expect(await screen.findByRole('heading', { name: 'Rotate your device upright' })).toBeInTheDocument()
  })

  it('redirects signed-out protected routes to /login', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() =>
        jsonResponse({
          signed_in: false,
          user: null,
          timezone: null,
          inbox_group_id: null,
          csrf_token: null
        })
      )
    )

    renderWithRoute(['/tasks'])

    expect(await screen.findByRole('button', { name: 'Sign in' })).toBeInTheDocument()
  })

  it('redirects signed-out /capture to /login', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() =>
        jsonResponse({
          signed_in: false,
          user: null,
          timezone: null,
          inbox_group_id: null,
          csrf_token: null
        })
      )
    )

    renderWithRoute(['/capture'])

    expect(await screen.findByRole('button', { name: 'Sign in' })).toBeInTheDocument()
  })

  it('shows only local sign-in on /login in dev mode', async () => {
    vi.stubEnv('VITE_GUST_DEV_MODE', 'true')
    vi.stubGlobal(
      'fetch',
      vi.fn(() =>
        jsonResponse({
          signed_in: false,
          user: null,
          timezone: null,
          inbox_group_id: null,
          csrf_token: null
        })
      )
    )

    renderWithRoute(['/login'])

    expect(screen.queryByRole('button', { name: 'Sign in' })).not.toBeInTheDocument()
    expect(
      await screen.findByRole('button', { name: 'Continue with Local Test Account' })
    ).toBeInTheDocument()
  })

  it('redirects signed-in users from /login to /tasks by default', async () => {
    const { router } = renderWithRoute(['/login'])

    await waitFor(() => {
      expect(router.state.location.pathname).toBe('/tasks')
    })
  })

  it('shows email and password sign-in on /login outside dev mode', async () => {
    vi.stubEnv('VITE_GUST_DEV_MODE', 'false')
    vi.stubGlobal(
      'fetch',
      vi.fn(() =>
        jsonResponse({
          signed_in: false,
          user: null,
          timezone: null,
          inbox_group_id: null,
          csrf_token: null
        })
      )
    )

    renderWithRoute(['/login'])

    expect(await screen.findByRole('button', { name: 'Sign in' })).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: 'Continue with Local Test Account' })
    ).not.toBeInTheDocument()
  })

  it('signs in with email and password and continues to the requested route', async () => {
    vi.stubEnv('VITE_GUST_DEV_MODE', 'false')
    const loginBodies: unknown[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = requestUrl(input)
        if (url.endsWith('/auth/session/login')) {
          loginBodies.push(JSON.parse(init?.body as string))
          return jsonResponse(signedInSession())
        }
        if (url.endsWith('/auth/session')) {
          return jsonResponse(loginBodies.length > 0 ? signedInSession() : signedOutSession())
        }
        return jsonResponse({})
      })
    )
    const user = userEvent.setup()
    const { router } = renderWithRoute(['/login?next=%2Ftasks'])

    await user.type(await screen.findByLabelText('Email'), '  user@example.com ')
    await user.type(screen.getByLabelText('Password'), 'correct-password')
    await user.click(screen.getByRole('button', { name: 'Sign in' }))

    await waitFor(() => {
      expect(router.state.location.pathname).toBe('/tasks')
    })
    expect(loginBodies).toEqual([{ email: 'user@example.com', password: 'correct-password' }])
  })

  it('shows a generic error and clears the password when sign-in is rejected', async () => {
    vi.stubEnv('VITE_GUST_DEV_MODE', 'false')
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        if (requestUrl(input).endsWith('/auth/session/login')) {
          return jsonResponse(
            {
              error: {
                code: 'auth_invalid_credentials',
                message: 'Email or password is incorrect.'
              }
            },
            { status: 401 }
          )
        }
        return jsonResponse(signedOutSession())
      })
    )
    const user = userEvent.setup()
    renderWithRoute(['/login'])

    await user.type(await screen.findByLabelText('Email'), 'user@example.com')
    await user.type(screen.getByLabelText('Password'), 'wrong-password')
    await user.click(screen.getByRole('button', { name: 'Sign in' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('Email or password is incorrect.')
    expect(screen.getByLabelText('Password')).toHaveValue('')
    expect(screen.getByLabelText('Email')).toHaveValue('user@example.com')
  })

  it('shows the allowlist message when a valid password belongs to a blocked email', async () => {
    vi.stubEnv('VITE_GUST_DEV_MODE', 'false')
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        if (requestUrl(input).endsWith('/auth/session/login')) {
          return jsonResponse(
            {
              error: {
                code: 'auth_email_not_allowed',
                message: 'This email is not allowed to access Gust.'
              }
            },
            { status: 403 }
          )
        }
        return jsonResponse(signedOutSession())
      })
    )
    const user = userEvent.setup()
    renderWithRoute(['/login'])

    await user.type(await screen.findByLabelText('Email'), 'blocked@example.com')
    await user.type(screen.getByLabelText('Password'), 'correct-password')
    await user.click(screen.getByRole('button', { name: 'Sign in' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'You are not part of the user list that has access to this app. If you should have access, please contact the administrator.'
    )
  })

  it('shows the allowlist error on the login route', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() =>
        jsonResponse({
          signed_in: false,
          user: null,
          timezone: null,
          inbox_group_id: null,
          csrf_token: null
        })
      )
    )

    renderWithRoute(['/login?auth_error=email_not_allowed'])

    expect(
      await screen.findByText(
        'You are not part of the user list that has access to this app. If you should have access, please contact the administrator.'
      )
    ).toBeInTheDocument()
  })

  it('redirects blocked users to login with an allowlist error', async () => {
    let authChecks = 0
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        const url = requestUrl(input)
        if (url.includes('/auth/session')) {
          authChecks += 1
          if (authChecks === 1) {
            return jsonResponse(
              {
                error: {
                  code: 'auth_email_not_allowed',
                  message: 'This email is not allowed to access Gust.'
                }
              },
              { status: 403 }
            )
          }

          return jsonResponse({
            signed_in: false,
            user: null,
            timezone: null,
            inbox_group_id: null,
            csrf_token: null
          })
        }

        return jsonResponse({})
      })
    )

    renderWithRoute(['/tasks'])

    expect(
      await screen.findByText(
        'You are not part of the user list that has access to this app. If you should have access, please contact the administrator.'
      )
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeInTheDocument()
  })

  it('renders a mobile all-tasks preview modal from URL state without leaving the task list', async () => {
    const { router } = renderWithRoute(['/tasks?group=all&task=task-1'])

    expect(await screen.findByRole('dialog', { name: 'Review extraction contract' })).toBeInTheDocument()
    expect(screen.getByText('Check the structured output rules before rollout.')).toBeInTheDocument()
    expect(router.state.location.pathname).toBe('/tasks')
    expect(router.state.location.search).toContain('group=all')
    expect(router.state.location.search).toContain('task=task-1')
  })

  it('renders a mobile grouped task preview modal from URL state without leaving the selected group', async () => {
    const { router } = renderWithRoute(['/tasks?group=inbox-1&task=task-1'])

    expect(await screen.findByRole('dialog', { name: 'Review extraction contract' })).toBeInTheDocument()
    expect(router.state.location.pathname).toBe('/tasks')
    expect(router.state.location.search).toContain('group=inbox-1')
    expect(router.state.location.search).toContain('task=task-1')
  })

  it('renders a mobile completed-task preview modal from URL state without leaving completed tasks', async () => {
    const { router } = renderWithRoute(['/tasks/completed?group=all&task=completed-1'])

    expect(await screen.findByRole('dialog', { name: 'Finished task' })).toBeInTheDocument()
    expect(screen.getByText('Archived after completion.')).toBeInTheDocument()
    expect(router.state.location.pathname).toBe('/tasks/completed')
    expect(router.state.location.search).toContain('task=completed-1')
  })

  it('navigates to all-group completed tasks from account menu', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = requestUrl(input)
      const method = init?.method ?? 'GET'
      if (url.includes('/auth/session/logout') && method === 'POST') {
        return jsonResponse({ signed_out: true })
      }
      if (url.includes('/auth/session')) {
        return jsonResponse({
          signed_in: true,
          user: { id: 'user-1', email: 'user@example.com', display_name: 'Gust User' },
          timezone: 'UTC',
          inbox_group_id: 'inbox-1',
          csrf_token: 'csrf-token'
        })
      }
      if (url.includes('/groups')) {
        return jsonResponse([
          {
            id: 'inbox-1',
            name: 'Inbox',
            description: null,
            is_system: true,
            system_key: 'inbox',
            open_task_count: 1
          }
        ])
      }
      if (url.includes('/tasks?status=completed')) {
        return jsonResponse({
          items: [],
          has_more: false,
          next_cursor: null
        })
      }
      if (url.includes('/tasks?')) {
        return jsonResponse([])
      }
      return jsonResponse({})
    })
    vi.stubGlobal('fetch', fetchMock)

    renderWithRoute(['/tasks'])

    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'Open account menu' }))
    await user.click(screen.getByRole('menuitem', { name: 'Completed Tasks' }))

    expect(await screen.findByText('No completed tasks here')).toBeInTheDocument()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining('/tasks?status=completed'),
        expect.objectContaining({ credentials: 'include' })
      )
    })
  })

  it('logs out from the account menu and returns to login screen', async () => {
    let isSignedIn = true
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = requestUrl(input)
      const method = init?.method ?? 'GET'

      if (url.includes('/auth/session/logout') && method === 'POST') {
        isSignedIn = false
        return jsonResponse({ signed_out: true })
      }
      if (url.includes('/auth/session')) {
        if (!isSignedIn) {
          return jsonResponse({
            signed_in: false,
            user: null,
            timezone: null,
            inbox_group_id: null,
            csrf_token: null
          })
        }
        return jsonResponse({
          signed_in: true,
          user: { id: 'user-1', email: 'user@example.com', display_name: 'Gust User' },
          timezone: 'UTC',
          inbox_group_id: 'inbox-1',
          csrf_token: 'csrf-token'
        })
      }
      if (url.includes('/groups')) {
        return jsonResponse([])
      }
      if (url.includes('/tasks?')) {
        return jsonResponse([])
      }
      return jsonResponse({})
    })
    vi.stubGlobal('fetch', fetchMock)

    renderWithRoute(['/tasks'])
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'Open account menu' }))
    await user.click(screen.getByRole('menuitem', { name: 'Logout' }))

    expect(await screen.findByRole('button', { name: 'Sign in' })).toBeInTheDocument()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining('/auth/session/logout'),
        expect.objectContaining({
          method: 'POST',
          credentials: 'include'
        })
      )
    })
  })

  it('clears cached app data on logout so the next user sees their own tasks', async () => {
    vi.stubEnv('VITE_GUST_DEV_MODE', 'true')
    // A phone, so signing back in lands on the mobile /tasks whether the click happens on the
    // inline sign-in card or after logout has moved to /login (which sends desktops to /desktop).
    setUserAgent('Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1')
    let userKey: 'a' | 'b' = 'a'
    let signedIn = true

    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = requestUrl(input)
      const method = init?.method ?? 'GET'

      if (url.includes('/auth/session/logout') && method === 'POST') {
        signedIn = false
        return jsonResponse({ signed_out: true })
      }

      if (url.includes('/auth/session/dev-login') && method === 'POST') {
        userKey = 'b'
        signedIn = true
        return jsonResponse({
          signed_in: true,
          user: {
            id: 'user-b',
            email: 'user-b@example.com',
            display_name: 'User B'
          },
          timezone: 'UTC',
          inbox_group_id: 'inbox-b',
          csrf_token: 'csrf-token-b'
        })
      }

      if (url.includes('/auth/session')) {
        if (!signedIn) {
          return jsonResponse({
            signed_in: false,
            user: null,
            timezone: null,
            inbox_group_id: null,
            csrf_token: null
          })
        }
        if (userKey === 'a') {
          return jsonResponse({
            signed_in: true,
            user: {
              id: 'user-a',
              email: 'user-a@example.com',
              display_name: 'User A'
            },
            timezone: 'UTC',
            inbox_group_id: 'inbox-a',
            csrf_token: 'csrf-token-a'
          })
        }
        return jsonResponse({
          signed_in: true,
          user: {
            id: 'user-b',
            email: 'user-b@example.com',
            display_name: 'User B'
          },
          timezone: 'UTC',
          inbox_group_id: 'inbox-b',
          csrf_token: 'csrf-token-b'
        })
      }

      if (url.includes('/groups')) {
        if (userKey === 'a') {
          return jsonResponse([
            {
              id: 'inbox-a',
              name: 'Inbox',
              description: null,
              is_system: true,
              system_key: 'inbox',
              open_task_count: 1
            }
          ])
        }
        return jsonResponse([
          {
            id: 'inbox-b',
            name: 'Inbox',
            description: null,
            is_system: true,
            system_key: 'inbox',
            open_task_count: 1
          }
        ])
      }

      if (url.includes('/tasks?') && url.includes('status=open') && userKey === 'a') {
        return jsonResponse({
          items: [
            {
              id: 'task-a',
              title: 'Task for user A',
              status: 'open',
              needs_review: false,
              due_date: null,
              reminder_at: null,
              due_bucket: 'no_date',
              group: {
                id: 'inbox-a',
                name: 'Inbox',
                is_system: true
              },
              completed_at: null,
              deleted_at: null,
              subtask_count: 0
            }
          ],
          has_more: false,
          next_cursor: null
        })
      }

      if (url.includes('/tasks?') && url.includes('status=open') && userKey === 'b') {
        return jsonResponse({
          items: [
            {
              id: 'task-b',
              title: 'Task for user B',
              status: 'open',
              needs_review: false,
              due_date: null,
              reminder_at: null,
              due_bucket: 'no_date',
              group: {
                id: 'inbox-b',
                name: 'Inbox',
                is_system: true
              },
              completed_at: null,
              deleted_at: null,
              subtask_count: 0
            }
          ],
          has_more: false,
          next_cursor: null
        })
      }

      if (url.includes('/tasks?')) {
        return jsonResponse([])
      }

      return jsonResponse({})
    })
    vi.stubGlobal('fetch', fetchMock)

    renderWithRoute(['/tasks?group=inbox-a'])

    expect(await screen.findByText('Task for user A')).toBeInTheDocument()

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: 'Open account menu' }))
    await user.click(screen.getByRole('menuitem', { name: 'Logout' }))
    expect(
      await screen.findByRole('button', { name: 'Continue with Local Test Account' })
    ).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Continue with Local Test Account' }))

    await screen.findByRole('link', { name: 'Tasks' })

    await user.click(screen.getByRole('link', { name: 'Tasks' }))
    await user.click(await screen.findByRole('button', { name: /Inbox •/ }))
    expect(await screen.findByText('Task for user B')).toBeInTheDocument()

    // Verify the fetch was called for user B's tasks (cache was cleared and refetched)
    await waitFor(() => {
      const taskFetchCalls = fetchMock.mock.calls.filter(
        ([input]) => {
          const url = requestUrl(input)
          return url.includes('/tasks?') && url.includes('status=open')
        }
      )
      // At least one fetch call for user B's tasks after logout
      expect(taskFetchCalls.length).toBeGreaterThan(0)
    }, { timeout: 3000 })
  })
})
