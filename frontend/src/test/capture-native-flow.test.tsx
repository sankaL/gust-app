import type { ReactNode } from 'react'
import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const native = vi.hoisted(() => ({
  request: vi.fn(), transcribe: vi.fn(), upload: vi.fn(), voiceState: vi.fn(), setVoiceConfig: vi.fn(),
  record: vi.fn(), stop: vi.fn(), drafts: vi.fn(), useDraft: vi.fn(), switchToCloud: vi.fn(), saveText: vi.fn(),
  recordingState: vi.fn(), addListener: vi.fn(), setTheme: vi.fn(), haptic: vi.fn(), interrupt: vi.fn(),
}))
vi.mock('../lib/ios', () => ({ iosBuild: true, nativeLocalPort: () => undefined, gustNative: native }))
vi.mock('../lib/bootstrap', async (original) => ({
  ...await original<typeof import('../lib/bootstrap')>(),
  fetchSessionStatusForQuery: () => Promise.resolve(signedInSession()),
}))

import type { NativeDraft } from '../lib/ios'
import { AppProviders } from '../providers'
import { useCaptureController } from '../routes/capture/useCaptureController'
import { signedInSession } from './session-fixtures'

const local: NativeDraft = { id: 'draft-1', recordedAt: '2026-12-31T23:30:00Z', kind: 'voice', state: 'saved', engine: 'tinyasr' }
const wrapper = ({ children }: { children: ReactNode }) => <AppProviders>{children}</AppProviders>

beforeEach(() => {
  for (const mock of Object.values(native)) mock.mockReset().mockResolvedValue({})
  native.addListener.mockResolvedValue({ remove: () => Promise.resolve() })
  native.recordingState.mockResolvedValue({ recording: false, seconds: 0 })
  native.drafts.mockResolvedValue({ drafts: [] })
  native.record.mockResolvedValue({ recording: true })
  native.stop.mockResolvedValue(local)
  native.request.mockResolvedValue({ status: 200, body: '[]' })
  native.upload.mockResolvedValue({ status: 200, body: JSON.stringify({ capture_id: 'c1', status: 'ready_for_review', transcript_text: 'x', extracted_tasks: [] }) })
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(true)
})
afterEach(() => vi.restoreAllMocks())

async function controller() {
  const { result } = renderHook(() => useCaptureController(), { wrapper })
  await waitFor(() => expect(result.current.queries.session.data?.signed_in).toBe(true))
  return result
}

describe('iPhone capture flow', () => {
  it('offers the cloud after a local failure and uses it only when asked', async () => {
    native.transcribe.mockRejectedValue(Object.assign(new Error('native'), { code: 'failed' }))
    const result = await controller()
    await act(async () => { await result.current.startRecording() })
    act(() => result.current.recorder.stop())

    await waitFor(() => expect(result.current.state.transcriptionError?.offerCloud).toBe(true))
    expect(native.upload).not.toHaveBeenCalled()
    expect(native.switchToCloud).not.toHaveBeenCalled()

    native.useDraft.mockResolvedValue({ ...local, engine: 'cloud' })
    act(() => result.current.useCloudInstead())
    await waitFor(() => expect(native.upload).toHaveBeenCalledWith({ id: 'draft-1', retryFailed: true }))
    expect(native.switchToCloud).toHaveBeenCalledWith({ id: 'draft-1' })
    expect(native.transcribe).toHaveBeenCalledTimes(1)
  })

  it('sends drafts saved offline once the connection returns', async () => {
    const connection = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false)
    native.transcribe.mockResolvedValue({ ...local, transcript: 'Call Kalo' })
    native.drafts.mockResolvedValue({ drafts: [{ ...local, transcript: 'Call Kalo' }] })
    const result = await controller()
    await act(async () => { await result.current.startRecording() })
    act(() => result.current.recorder.stop())
    await waitFor(() => expect(result.current.state.transcriptionError?.waiting).toBe(true))
    expect(native.upload).not.toHaveBeenCalled()

    connection.mockReturnValue(true)
    act(() => { window.dispatchEvent(new Event('online')) })
    await waitFor(() => expect(native.upload).toHaveBeenCalledTimes(1))
    expect(native.transcribe).toHaveBeenCalledTimes(1)
  })

  it('saves typed text on the iPhone while offline instead of holding it in memory', async () => {
    vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false)
    native.saveText.mockResolvedValue({ ...local, id: 'text-1', kind: 'text', engine: undefined })
    const result = await controller()
    act(() => result.current.mutations.text.mutate('Buy milk'))

    await waitFor(() => expect(result.current.state.transcriptionError?.waiting).toBe(true))
    expect(native.saveText).toHaveBeenCalledWith({ text: 'Buy milk', timezone: signedInSession().timezone })
    expect(native.upload).not.toHaveBeenCalled()
  })
})
