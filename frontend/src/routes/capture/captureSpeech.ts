import type { QueryClient } from '@tanstack/react-query'

import { createTextCapture, createVoiceCapture, getVoiceSettings, uploadNativeCapture, type CaptureReviewResponse, type VoiceSettings } from '../../lib/api'
import { gustNative, type NativeDraft } from '../../lib/ios'
import type { RecordedAudio } from '../../lib/microphone'
import { readWebPreference, rememberHints } from '../../lib/speech/deviceVoice'
import type { SpeechEngine } from '../../lib/speech/engines'
import { readWebDrafts, removeWebDraft, saveWebDraft, type WebVoiceDraft } from '../../lib/speech/webDrafts'

const HINT_STALE_MS = 5 * 60 * 1000
const HINT_WAIT_MS = 3_000

/** The capture is safe on this device and will be sent when the connection returns. */
export class OfflineCaptureError extends Error {
  constructor(message = 'Saved on this device. Gust will send it when you are back online.') {
    super(message)
    this.name = 'OfflineCaptureError'
  }
}

/** Names worth listening for. They only help, so a slow or failed lookup never holds up a recording. */
export async function loadHints(queryClient: QueryClient): Promise<string[] | undefined> {
  const cached = () => queryClient.getQueryData<VoiceSettings>(['voice-settings'])?.hints
  if (!navigator.onLine) return cached()
  let timer: ReturnType<typeof setTimeout> | undefined
  try {
    return await Promise.race([
      queryClient.fetchQuery({ queryKey: ['voice-settings'], queryFn: getVoiceSettings, staleTime: HINT_STALE_MS })
        .then((settings) => settings.hints),
      new Promise<string[] | undefined>((resolve) => { timer = setTimeout(() => resolve(cached()), HINT_WAIT_MS) }),
    ])
  } catch {
    return cached()
  } finally {
    clearTimeout(timer)
  }
}

/* --- iPhone --------------------------------------------------------------- */

/**
 * Reads the recording on the iPhone when it was recorded for on-device speech, or when a cloud recording
 * is stuck offline and its owner picked a backup. Anything else is returned unchanged for upload.
 */
export async function transcribeNativeDraft(draft: NativeDraft, queryClient?: QueryClient): Promise<NativeDraft> {
  if (draft.kind === 'text' || draft.transcript || draft.state === 'review') return draft
  let engine: SpeechEngine = draft.engine ?? 'cloud'
  if (engine === 'cloud') {
    // Once a request may have reached Gust, only the same request may be repeated.
    if (navigator.onLine || draft.uploadStarted) return draft
    const voice = await gustNative.voiceState()
    if (!voice.offlineFallback || voice[voice.offlineFallback] !== 'ready') return draft
    engine = voice.offlineFallback
  }
  const hints = queryClient ? await loadHints(queryClient) : undefined
  if (hints) await rememberHints(hints)
  return gustNative.transcribe({ id: draft.id, engine })
}

export async function processNativeDraft(draft: NativeDraft, retryFailed: boolean, queryClient: QueryClient) {
  await transcribeNativeDraft(draft, queryClient)
  if (!navigator.onLine) throw new OfflineCaptureError('Saved on this iPhone. Gust will send it when you are back online.')
  return uploadNativeCapture(draft.id, retryFailed)
}

/* --- Browser -------------------------------------------------------------- */

export type BrowserRecording = { id: string; owner: string | null; engine: SpeechEngine; recordedAt: string; audio: RecordedAudio }
type BrowserContext = { owner: string; timezone: string; csrf: () => string; queryClient: QueryClient }

/** Fixes the engine, time and ID when recording starts, so later changes cannot redirect it. */
export function beginBrowserRecording(owner: string | null): Omit<BrowserRecording, 'audio'> {
  return { id: crypto.randomUUID(), owner, engine: readWebPreference(owner).engine, recordedAt: new Date().toISOString() }
}

export async function sendBrowserDraft(id: string, context: BrowserContext): Promise<CaptureReviewResponse> {
  const draft = readWebDrafts(context.owner).find((item) => item.id === id)
  if (!draft) throw new Error('This transcript is no longer on this device.')
  if (!navigator.onLine) throw new OfflineCaptureError()
  const csrf = context.csrf()
  saveWebDraft(context.owner, { ...draft, submitted: true })
  const response = await createTextCapture(draft.text, csrf, {
    client_capture_id: draft.id, recorded_at: draft.recordedAt, recorded_timezone: draft.timezone,
    local_engine: 'tinyasr', retry_failed: draft.submitted,
  })
  if (response.status !== 'extraction_failed') removeWebDraft(context.owner, draft.id)
  return response
}

/** Returns the saved transcript, or null when this recording belongs to the cloud. */
export async function transcribeBrowserRecording(recording: BrowserRecording, context: BrowserContext): Promise<WebVoiceDraft | null> {
  const offline = !navigator.onLine
  if (recording.engine === 'cloud' && !(offline && readWebPreference(context.owner).offlineFallback)) return null
  const { transcribeInBrowser } = await import('../../lib/speech/webSpeech')
  const text = await transcribeInBrowser(recording.audio.blob, await loadHints(context.queryClient) ?? [])
  const draft = { id: recording.id, text, recordedAt: recording.recordedAt, timezone: context.timezone, submitted: false }
  saveWebDraft(context.owner, draft)
  return draft
}

export async function sendBrowserAudio(recording: BrowserRecording, context: BrowserContext): Promise<CaptureReviewResponse> {
  if (!navigator.onLine) throw new OfflineCaptureError('You are offline. Keep Gust open and retry this recording when you are back online.')
  return createVoiceCapture(recording.audio.blob, recording.audio.filename, context.csrf())
}
