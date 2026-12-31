import { render, screen, waitFor, within } from '@testing-library/react'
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
  getVoiceSettings,
  saveVoiceSettings,
  updateNotificationSettings,
  type NotificationSettings,
  type VoiceSettings,
} from '../lib/api'
import { SpeechError } from '../lib/speech/engines'
import { signedInSession } from './session-fixtures'

vi.mock('../lib/api', async () => {
  const actual = await vi.importActual<typeof import('../lib/api')>('../lib/api')
  return {
    ...actual,
    getAISettings: vi.fn(),
    getAgentAccess: vi.fn(),
    getNotificationSettings: vi.fn(),
    getSessionStatus: vi.fn(),
    getVoiceSettings: vi.fn(),
    saveVoiceSettings: vi.fn(),
    updateNotificationSettings: vi.fn(),
  }
})

const mockedGetNotificationSettings = vi.mocked(getNotificationSettings)
const mockedUpdateNotificationSettings = vi.mocked(updateNotificationSettings)
const mockedGetSessionStatus = vi.mocked(getSessionStatus)
const mockedGetAgentAccess = vi.mocked(getAgentAccess)
const mockedGetAISettings = vi.mocked(getAISettings)
const mockedGetVoiceSettings = vi.mocked(getVoiceSettings)
const mockedSaveVoiceSettings = vi.mocked(saveVoiceSettings)

const pack = vi.hoisted(() => ({
  packReadiness: vi.fn(), installPack: vi.fn(), cancelPackInstall: vi.fn(), removePack: vi.fn(), warmBrowserSpeech: vi.fn(),
}))
vi.mock('../lib/speech/webSpeech', () => pack)

const voice: VoiceSettings = {
  cloud_fallback: true, personalized_vocabulary: true, saved_terms: ['Kalo', 'Parley'],
  cloud_fallback_available: true, local_speech_enabled: false, hints: ['Kalo', 'Parley'],
}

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
  window.localStorage.clear()
  mockedGetVoiceSettings.mockReset().mockResolvedValue(voice)
  mockedSaveVoiceSettings.mockReset().mockImplementation((next) => Promise.resolve({ ...voice, ...next }))
  pack.packReadiness.mockReset().mockResolvedValue('downloadable')
  pack.installPack.mockReset()
  pack.removePack.mockReset()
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

  function renderSettings() {
    const router = createMemoryRouter([{ path: '/settings', element: <SettingsRoute /> }], { initialEntries: ['/settings'] })
    render(<AppProviders><RouterProvider router={router} /></AppProviders>)
    return userEvent.setup()
  }

  it('turns the backup provider off without touching the rest', async () => {
    const user = renderSettings()

    await user.click(await screen.findByRole('switch', { name: 'Use backup cloud speech' }))

    expect(mockedSaveVoiceSettings).toHaveBeenCalledWith(
      { cloud_fallback: false, personalized_vocabulary: true, saved_terms: ['Kalo', 'Parley'] }, 'csrf-token'
    )
    expect(screen.queryByText(/on this iPhone/)).not.toBeInTheDocument()
  })

  it('hides the backup switch when only one cloud provider is set up', async () => {
    mockedGetVoiceSettings.mockResolvedValue({ ...voice, cloud_fallback_available: false })
    renderSettings()

    await screen.findByRole('switch', { name: 'Recognize my names' })
    expect(screen.queryByRole('switch', { name: 'Use backup cloud speech' })).not.toBeInTheDocument()
  })

  it('adds, removes and resets saved words', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    const user = renderSettings()

    await user.type(await screen.findByRole('textbox', { name: 'Add a name or word' }), 'Gust{Enter}')
    await waitFor(() => expect(mockedSaveVoiceSettings.mock.lastCall?.[0].saved_terms).toEqual(['Kalo', 'Parley', 'Gust']))
    await user.click(await screen.findByRole('button', { name: 'Remove Kalo' }))
    await waitFor(() => expect(mockedSaveVoiceSettings.mock.lastCall?.[0].saved_terms).toEqual(['Parley', 'Gust']))
    await user.click(screen.getByRole('button', { name: 'Reset saved words' }))
    await waitFor(() => expect(mockedSaveVoiceSettings.mock.lastCall?.[0].saved_terms).toEqual([]))
  })

  it('locks speech settings until the session is verified', async () => {
    mockedGetSessionStatus.mockResolvedValue({ ...signedInSession(), csrf_token: null })
    renderSettings()

    expect(await screen.findByRole('switch', { name: 'Use backup cloud speech' })).toBeDisabled()
  })

  it('keeps on-device speech hidden until it is switched on for the service', async () => {
    renderSettings()

    await screen.findByRole('switch', { name: 'Recognize my names' })
    await waitFor(() => expect(pack.packReadiness).toHaveBeenCalled())
    expect(screen.queryByRole('combobox', { name: 'Speech to text' })).not.toBeInTheDocument()
  })

  it('downloads only on request, then lets this account choose on-device speech', async () => {
    mockedGetVoiceSettings.mockResolvedValue({ ...voice, local_speech_enabled: true })
    pack.installPack.mockImplementation(() => { pack.packReadiness.mockResolvedValue('ready'); return Promise.resolve() })
    const user = renderSettings()

    const engine = await screen.findByRole('combobox', { name: 'Speech to text' })
    expect(within(engine).getByRole('option', { name: 'TinyASR, on device' })).toBeDisabled()
    expect(pack.installPack).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: 'Download' }))
    await screen.findByText('Ready to use without a connection.')
    await user.selectOptions(engine, 'tinyasr')

    await waitFor(() => expect(engine).toHaveValue('tinyasr'))
    const owner = signedInSession().user?.id ?? ''
    expect(JSON.parse(window.localStorage.getItem(`gust_voice.${owner}`) ?? '{}')).toEqual({ engine: 'tinyasr' })
  })

  it('warns when the chosen on-device files are gone instead of switching to the cloud', async () => {
    window.localStorage.setItem(`gust_voice.${signedInSession().user?.id}`, JSON.stringify({ engine: 'tinyasr' }))
    renderSettings()

    expect(await screen.findByText(/files for TinyASR, on device are missing/)).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Speech to text' })).toHaveValue('tinyasr')
  })

  it.each([
    ['lowStorage', /Free up about 120 MB/],
    ['damagedPack', /download was damaged/],
  ] as const)('explains a failed speech download (%s) and leaves the engine off', async (code, message) => {
    mockedGetVoiceSettings.mockResolvedValue({ ...voice, local_speech_enabled: true })
    pack.installPack.mockRejectedValue(new SpeechError(code))
    const user = renderSettings()

    await user.click(await screen.findByRole('button', { name: 'Download' }))

    expect(await screen.findByText(message)).toBeInTheDocument()
    expect(await screen.findByRole('button', { name: 'Download' })).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Speech to text' })).toHaveValue('cloud')
  })
})
