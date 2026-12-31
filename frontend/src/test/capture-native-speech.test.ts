import { QueryClient } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const native = vi.hoisted(() => ({
  request: vi.fn(), transcribe: vi.fn(), upload: vi.fn(), voiceState: vi.fn(), setVoiceConfig: vi.fn(),
}))
vi.mock('../lib/ios', () => ({ iosBuild: true, nativeLocalPort: () => undefined, gustNative: native }))

import type { NativeDraft } from '../lib/ios'
import { buildVoiceCaptureError } from '../routes/capture/captureModel'
import { OfflineCaptureError, processNativeDraft } from '../routes/capture/captureSpeech'

const draft = (overrides: Partial<NativeDraft> = {}): NativeDraft => ({
  id: 'draft-1', recordedAt: '2026-12-31T23:30:00Z', kind: 'voice', state: 'saved', engine: 'tinyasr', ...overrides,
})
const review = { capture_id: 'capture-1', status: 'ready_for_review', transcript_text: 'Call Kalo', extracted_tasks: [] }

let queryClient: QueryClient

beforeEach(() => {
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  for (const mock of Object.values(native)) mock.mockReset()
  native.request.mockResolvedValue({ status: 200, body: JSON.stringify({ hints: ['Kalo'] }) })
  native.transcribe.mockImplementation(({ id, engine }: NativeDraft) => Promise.resolve(draft({ id, engine, transcript: 'Call Kalo' })))
  native.upload.mockResolvedValue({ status: 200, body: JSON.stringify(review) })
  native.voiceState.mockResolvedValue({ engine: 'cloud', offlineFallback: 'tinyasr', apple_speech: 'unsupported', tinyasr: 'ready' })
  vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(true)
})
afterEach(() => vi.restoreAllMocks())

const offline = () => vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false)

describe('iPhone speech routing', () => {
  it('reads a local recording on the iPhone before sending its text', async () => {
    await expect(processNativeDraft(draft(), false, queryClient)).resolves.toMatchObject({ capture_id: 'capture-1' })

    expect(native.setVoiceConfig).toHaveBeenCalledWith({ hints: ['Kalo'] })
    expect(native.transcribe).toHaveBeenCalledWith({ id: 'draft-1', engine: 'tinyasr' })
    expect(native.transcribe.mock.invocationCallOrder[0]).toBeLessThan(native.upload.mock.invocationCallOrder[0])
  })

  it('never uploads when on-device speech fails', async () => {
    native.transcribe.mockRejectedValue(Object.assign(new Error('native'), { code: 'damagedPack' }))

    const error: unknown = await processNativeDraft(draft(), false, queryClient).catch((reason: unknown) => reason)

    expect(native.upload).not.toHaveBeenCalled()
    expect(buildVoiceCaptureError(error)).toMatchObject({ canRetry: true, offerCloud: true })
  })

  it('leaves cloud recordings to the cloud while online', async () => {
    await processNativeDraft(draft({ engine: 'cloud' }), true, queryClient)

    expect(native.transcribe).not.toHaveBeenCalled()
    expect(native.upload).toHaveBeenCalledWith({ id: 'draft-1', retryFailed: true })
  })

  it('uses the chosen backup when a cloud recording ends offline, then waits', async () => {
    offline()
    const error: unknown = await processNativeDraft(draft({ engine: 'cloud' }), false, queryClient).catch((reason: unknown) => reason)

    expect(native.transcribe).toHaveBeenCalledWith({ id: 'draft-1', engine: 'tinyasr' })
    expect(native.upload).not.toHaveBeenCalled()
    expect(error).toBeInstanceOf(OfflineCaptureError)
    expect(buildVoiceCaptureError(error)).toMatchObject({ waiting: true })
  })

  it('keeps an offline cloud recording as audio when its backup is not ready', async () => {
    offline()
    native.voiceState.mockResolvedValue({ engine: 'cloud', offlineFallback: 'tinyasr', apple_speech: 'unsupported', tinyasr: 'downloadable' })

    await expect(processNativeDraft(draft({ engine: 'cloud' }), false, queryClient)).rejects.toBeInstanceOf(OfflineCaptureError)
    expect(native.transcribe).not.toHaveBeenCalled()
  })

  it('never changes a cloud recording that Gust may already have', async () => {
    offline()
    await expect(processNativeDraft(draft({ engine: 'cloud', uploadStarted: true }), false, queryClient)).rejects.toBeInstanceOf(OfflineCaptureError)
    expect(native.transcribe).not.toHaveBeenCalled()
  })

  it('sends a saved transcript again without listening twice', async () => {
    await processNativeDraft(draft({ transcript: 'Call Kalo', uploadStarted: true }), true, queryClient)
    expect(native.transcribe).not.toHaveBeenCalled()
    expect(native.upload).toHaveBeenCalledOnce()
  })

  it('still transcribes when the vocabulary cannot be loaded', async () => {
    native.request.mockRejectedValue(new Error('down'))
    await processNativeDraft(draft(), false, queryClient)
    expect(native.setVoiceConfig).not.toHaveBeenCalled()
    expect(native.upload).toHaveBeenCalledOnce()
  })
})
