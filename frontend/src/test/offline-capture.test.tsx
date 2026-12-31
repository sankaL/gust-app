import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

const native = vi.hoisted(() => ({
  unlock: vi.fn(), record: vi.fn(), stop: vi.fn(), drafts: vi.fn(), recordingState: vi.fn(), addListener: vi.fn(),
  voiceState: vi.fn(), transcribe: vi.fn(), setVoiceConfig: vi.fn(),
}))
vi.mock('../lib/ios', () => ({ iosBuild: true, nativeLocalPort: () => undefined, gustNative: native }))

import { OfflineCapture } from '../routes/capture/OfflineCapture'

const draft = { id: 'd', recordedAt: '2026-12-31T00:00:00Z', kind: 'voice', state: 'saved', engine: 'cloud' }

beforeEach(() => {
  for (const mock of Object.values(native)) mock.mockReset().mockResolvedValue({})
  native.addListener.mockResolvedValue({ remove: () => Promise.resolve() })
  native.recordingState.mockResolvedValue({ recording: false, seconds: 0 })
  native.drafts.mockResolvedValue({ drafts: [draft] })
  native.record.mockResolvedValue({ recording: true })
  native.stop.mockResolvedValue(draft)
  native.voiceState.mockResolvedValue({ engine: 'cloud', offlineFallback: 'apple_speech', apple_speech: 'ready', tinyasr: 'downloadable' })
  vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false)
})
afterEach(() => vi.restoreAllMocks())

async function record() {
  const user = userEvent.setup()
  render(<OfflineCapture onReconnect={vi.fn()} />)
  await user.click(screen.getByRole('button', { name: 'Unlock saved drafts' }))
  await user.click(await screen.findByRole('button', { name: 'Record' }))
  await user.click(await screen.findByRole('button', { name: 'Stop & Save' }))
}

it('shows what was heard with the offline backup', async () => {
  native.transcribe.mockResolvedValue({ ...draft, engine: 'apple_speech', transcript: 'Buy milk' })
  await record()

  expect(await screen.findByText('Buy milk')).toBeInTheDocument()
  expect(native.transcribe).toHaveBeenCalledWith({ id: 'd', engine: 'apple_speech' })
})

it('says the recording is safe when it cannot be read yet', async () => {
  native.transcribe.mockRejectedValue(new Error('unexpected'))
  await record()

  expect(await screen.findByRole('alert')).toHaveTextContent('The recording is saved')
  expect(screen.getByRole('status')).toHaveTextContent('Recording saved on this iPhone.')
})
