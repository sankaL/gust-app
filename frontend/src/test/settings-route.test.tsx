import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AppProviders } from '../providers'
import { SettingsRoute } from '../routes/SettingsRoute'
import {
  getAISettings,
  getAgentAccess,
  getNotificationSettings,
  getSessionStatus,
  updateNotificationSettings,
  type NotificationSettings,
} from '../lib/api'
import { signedInSession } from './session-fixtures'

vi.mock('../lib/api', async () => {
  const actual = await vi.importActual<typeof import('../lib/api')>('../lib/api')
  return {
    ...actual,
    getAISettings: vi.fn(),
    getAgentAccess: vi.fn(),
    getNotificationSettings: vi.fn(),
    getSessionStatus: vi.fn(),
    updateNotificationSettings: vi.fn(),
  }
})

const mockedGetNotificationSettings = vi.mocked(getNotificationSettings)
const mockedUpdateNotificationSettings = vi.mocked(updateNotificationSettings)
const mockedGetSessionStatus = vi.mocked(getSessionStatus)
const mockedGetAgentAccess = vi.mocked(getAgentAccess)
const mockedGetAISettings = vi.mocked(getAISettings)

const settings: NotificationSettings = {
  email_daily_enabled: true,
  email_weekly_enabled: true,
  date_only_reminder_time: '08:00:00',
  timezone: 'America/Toronto',
}

beforeEach(() => {
  mockedGetNotificationSettings.mockReset()
  mockedUpdateNotificationSettings.mockReset()
  mockedGetSessionStatus.mockReset()
  mockedGetAISettings.mockReset()
  mockedGetNotificationSettings.mockResolvedValue(settings)
  mockedUpdateNotificationSettings.mockResolvedValue({
    ...settings,
    email_daily_enabled: false,
  })
  mockedGetSessionStatus.mockResolvedValue(signedInSession())
  mockedGetAISettings.mockResolvedValue({
    dictation: 'elevenlabs',
    extraction: 'muse',
    categorization: 'jev',
    email_summary: 'muse',
    options: {
      dictation: ['elevenlabs', 'openrouter_scribe'],
      extraction: ['muse', 'claude', 'gpt_terra'],
      categorization: ['jev', 'openai_decision', 'gemini_decision', 'extractor'],
      email_summary: ['muse', 'claude', 'gpt_terra', 'formatted'],
    },
  })
  mockedGetAgentAccess.mockResolvedValue({
    available: false,
    enabled: false,
    endpoint_url: null,
    max_active_tokens: 5,
    expiry_day_choices: [30, 90, 365],
    tokens: [],
  })
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('SettingsRoute', () => {
  it('renders email and AI settings and saves email digest changes', async () => {
    const user = userEvent.setup()
    const router = createMemoryRouter(
      [{ path: '/settings', element: <SettingsRoute /> }],
      { initialEntries: ['/settings'] }
    )

    render(
      <AppProviders>
        <RouterProvider router={router} />
      </AppProviders>
    )

    const dailyToggle = await screen.findByRole('switch', { name: 'Daily brief email' })
    expect(dailyToggle).toBeChecked()
    expect(await screen.findByText('AI & Voice')).toBeInTheDocument()

    await user.click(dailyToggle)
    expect(mockedUpdateNotificationSettings).toHaveBeenCalledWith(
      { email_daily_enabled: false },
      'csrf-token'
    )
    expect(await screen.findByText('Notification settings saved.')).toBeInTheDocument()
  })

  it('surfaces a failed settings load and allows retrying', async () => {
    const user = userEvent.setup()
    mockedGetNotificationSettings.mockRejectedValue(new Error('network unavailable'))
    const router = createMemoryRouter(
      [{ path: '/settings', element: <SettingsRoute /> }],
      { initialEntries: ['/settings'] }
    )

    render(
      <AppProviders>
        <RouterProvider router={router} />
      </AppProviders>
    )

    expect(
      await screen.findByText(
        'Could not refresh notification settings. Gust cannot confirm your current schedule settings yet.',
        {},
        { timeout: 3_000 }
      )
    ).toBeInTheDocument()

    mockedGetNotificationSettings.mockResolvedValue(settings)
    await user.click(screen.getByRole('button', { name: 'Try again' }))

    expect(await screen.findByRole('switch', { name: 'Daily brief email' })).toBeInTheDocument()
  })
})
