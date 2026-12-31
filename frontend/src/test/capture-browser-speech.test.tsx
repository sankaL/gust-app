import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const speech = vi.hoisted(() => ({
  transcribeInBrowser: vi.fn<(audio: Blob, hints: string[]) => Promise<string>>(), warmBrowserSpeech: vi.fn(),
}))
vi.mock('../lib/speech/webSpeech', () => speech)

import { AppShell } from '../components/AppShell'
import { SpeechError } from '../lib/speech/engines'
import { readWebDrafts, saveWebDraft } from '../lib/speech/webDrafts'
import { AppProviders } from '../providers'
import { CaptureRoute } from '../routes/CaptureRoute'

type TextBody = { text: string; client_capture_id: string; recorded_at: string; recorded_timezone: string; local_engine: string; retry_failed: boolean }

let textBodies: TextBody[]
let voiceUploads: number
let online: boolean
let failText: boolean

function json(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }))
}

class Recorder {
  ondataavailable: ((event: { data: Blob }) => void) | null = null
  onstop: (() => void) | null = null
  mimeType = 'audio/webm'
  state = 'inactive'
  constructor(readonly stream: MediaStream) {}
  start() { this.state = 'recording' }
  stop() {
    this.state = 'inactive'
    this.ondataavailable?.({ data: new Blob(['voice'], { type: this.mimeType }) })
    this.onstop?.()
  }
}

beforeEach(() => {
  textBodies = []; voiceUploads = 0; online = true; failText = false
  window.localStorage.clear()
  speech.transcribeInBrowser.mockReset().mockResolvedValue('Call Kalo tomorrow')
  vi.spyOn(navigator, 'onLine', 'get').mockImplementation(() => online)
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  vi.stubGlobal('MediaRecorder', Recorder)
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true, value: { getUserMedia: () => Promise.resolve({ getTracks: () => [{ stop: vi.fn() }] }) },
  })
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = input instanceof Request ? input.url : input.toString()
    if (url.includes('/auth/session')) {
      return json({ signed_in: true, user: { id: 'user-1', email: 'a@example.com', display_name: 'A' }, timezone: 'UTC', inbox_group_id: 'i', csrf_token: 'csrf' })
    }
    if (url.includes('/settings/voice')) return json({ hints: ['Kalo'] })
    if (url.includes('/captures/text')) {
      textBodies.push(JSON.parse(init?.body as string) as TextBody)
      return failText ? json({ error: { code: 'busy', message: 'Busy' } }, 503)
        : json({ capture_id: 'c1', status: 'ready_for_review', transcript_text: 'x', extracted_tasks: [], transcription: { provider: 'tinyasr', model: null, fallback_reason: null } })
    }
    if (url.includes('/captures/voice')) {
      voiceUploads += 1
      return json({ capture_id: 'c1', status: 'ready_for_review', transcript_text: 'x', extracted_tasks: [], transcription: { provider: 'openrouter', model: 'm', fallback_reason: 'quota_exceeded' } })
    }
    return json([])
  }))
})
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

const choose = (choice: object, owner = 'user-1') => window.localStorage.setItem(`gust_voice.${owner}`, JSON.stringify(choice))

function open() {
  const router = createMemoryRouter([
    { path: '/', element: <AppShell />, children: [{ path: 'capture', element: <CaptureRoute /> }, { path: 'tasks', element: <div /> }] },
  ], { initialEntries: ['/capture'] })
  render(<AppProviders><RouterProvider router={router} /></AppProviders>)
}

async function record(whileRecording?: () => void) {
  const user = userEvent.setup()
  open()
  await user.click(await screen.findByRole('button', { name: 'Start recording' }))
  const stop = await screen.findByRole('button', { name: 'Stop recording' })
  whileRecording?.()
  await user.click(stop)
  return user
}

describe('on-device speech in the browser', () => {
  it('sends only text, with the original time, zone and engine', async () => {
    choose({ engine: 'tinyasr' })
    await record()

    expect(await screen.findByText('Transcribed with TinyASR on your device.')).toBeInTheDocument()
    expect(voiceUploads).toBe(0)
    expect(textBodies).toHaveLength(1)
    expect(textBodies[0]).toMatchObject({ text: 'Call Kalo tomorrow', recorded_timezone: 'UTC', local_engine: 'tinyasr', retry_failed: false })
    expect(Date.parse(textBodies[0].recorded_at)).toBeLessThanOrEqual(Date.now())
    expect(speech.transcribeInBrowser.mock.calls[0][1]).toEqual(['Kalo'])
    expect(readWebDrafts('user-1')).toEqual([])
  })

  it('keeps the engine chosen when recording started', async () => {
    choose({ engine: 'tinyasr' })
    await record(() => choose({ engine: 'cloud' }))

    await waitFor(() => expect(textBodies).toHaveLength(1))
    expect(voiceUploads).toBe(0)
  })

  it('ignores another account\'s choice and says when the backup provider was used', async () => {
    choose({ engine: 'tinyasr' }, 'someone-else')
    await record()

    expect(await screen.findByText(/Scribe v2 via OpenRouter because the ElevenLabs credits ran out/)).toBeInTheDocument()
    expect(speech.transcribeInBrowser).not.toHaveBeenCalled()
    expect(voiceUploads).toBe(1)
  })

  it('never uploads audio after a local failure until the owner asks for the cloud', async () => {
    choose({ engine: 'tinyasr' })
    speech.transcribeInBrowser.mockRejectedValue(new SpeechError('notInstalled'))
    const user = await record()

    await screen.findByText(/speech files are missing/)
    expect(voiceUploads).toBe(0)
    await user.click(screen.getByRole('button', { name: 'Retry Same Recording' }))
    await waitFor(() => expect(speech.transcribeInBrowser).toHaveBeenCalledTimes(2))
    expect(voiceUploads).toBe(0)

    await user.click(await screen.findByRole('button', { name: 'Use cloud instead' }))
    await waitFor(() => expect(voiceUploads).toBe(1))
    expect(textBodies).toHaveLength(0)
  })

  it('shows an editable transcript offline and sends it once back online', async () => {
    choose({ engine: 'cloud', offlineFallback: 'tinyasr' })
    const user = await record(() => { online = false })

    const transcript = await screen.findByRole('textbox', { name: /Transcript from/ })
    await user.type(transcript, ' at 9')
    expect(textBodies).toHaveLength(0)
    await user.click(document.body)
    online = true
    act(() => { window.dispatchEvent(new Event('online')) })

    await screen.findByText('Transcribed with TinyASR on your device.')
    expect(textBodies.map((body) => body.text)).toEqual(['Call Kalo tomorrow at 9'])
    expect(voiceUploads).toBe(0)
  })

  it('repeats the same capture after a failed send, never a new one', async () => {
    choose({ engine: 'tinyasr' })
    failText = true
    const user = await record()

    await screen.findByText(/waiting for a reply/)
    expect(screen.queryByRole('textbox', { name: /Transcript from/ })).not.toBeInTheDocument()
    expect(textBodies).toHaveLength(1)
    failText = false
    await user.click(screen.getByRole('button', { name: 'Retry' }))

    await waitFor(() => expect(textBodies).toHaveLength(2))
    expect(textBodies[1]).toEqual({ ...textBodies[0], retry_failed: true })
  })

  it('resumes a transcript from an earlier visit, and only for its own account', async () => {
    const draft = { id: 'old', text: 'Remind me tomorrow', recordedAt: '2026-12-31T04:55:00.000Z', timezone: 'America/Toronto', submitted: false }
    saveWebDraft('user-1', draft)
    saveWebDraft('someone-else', { ...draft, id: 'private', text: 'Private' })
    open()

    await waitFor(() => expect(textBodies).toHaveLength(1))
    expect(textBodies[0]).toMatchObject({ client_capture_id: 'old', recorded_at: draft.recordedAt, recorded_timezone: 'America/Toronto' })
    expect(readWebDrafts('someone-else')).toHaveLength(1)
  })

  it('discards a waiting transcript only after a confirmation', async () => {
    choose({ engine: 'tinyasr' })
    const user = await record(() => { online = false })
    await screen.findByText('Waiting to send (1)')

    vi.mocked(window.confirm).mockReturnValueOnce(false)
    await user.click(screen.getByRole('button', { name: 'Discard' }))
    expect(readWebDrafts('user-1')).toHaveLength(1)
    await user.click(screen.getByRole('button', { name: 'Discard' }))

    expect(readWebDrafts('user-1')).toEqual([])
    expect(screen.queryByText(/Waiting to send/)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Send now' })).not.toBeInTheDocument()
  })
})
