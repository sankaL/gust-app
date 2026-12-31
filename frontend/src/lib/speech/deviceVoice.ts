import type { CaptureReviewResponse } from '../api'
import { gustNative, iosBuild } from '../ios'
import { type DeviceVoice, type LocalEngine, type SpeechEngine } from './engines'

type VoicePreference = { engine: SpeechEngine; offlineFallback?: LocalEngine }
type VoiceChange = { engine?: SpeechEngine; offlineFallback?: LocalEngine | 'none' }

// './webSpeech' is always imported on demand. The iPhone build leaves it out and uses native engines.
const preferenceKey = (owner: string) => `gust_voice.${owner}`

/** The browser's saved choice for one account. It holds engine names only, never speech or tokens. */
export function readWebPreference(owner: string | null | undefined): VoicePreference {
  if (!owner) return { engine: 'cloud' }
  try {
    const stored = JSON.parse(window.localStorage.getItem(preferenceKey(owner)) ?? '{}') as Partial<VoicePreference>
    return {
      engine: stored.engine === 'tinyasr' ? 'tinyasr' : 'cloud',
      offlineFallback: stored.offlineFallback === 'tinyasr' ? 'tinyasr' : undefined,
    }
  } catch {
    return { engine: 'cloud' }
  }
}

/** Gets the browser recognizer's code ready while online, only for accounts that use it here. */
export async function warmDeviceSpeech(owner: string | null): Promise<boolean> {
  const { engine, offlineFallback } = readWebPreference(owner)
  if (iosBuild || (engine === 'cloud' && !offlineFallback)) return false
  const { warmBrowserSpeech } = await import('./webSpeech')
  warmBrowserSpeech()
  return true
}

export async function getDeviceVoice(owner: string): Promise<DeviceVoice> {
  if (iosBuild) return gustNative.voiceState()
  const { packReadiness } = await import('./webSpeech')
  return { ...readWebPreference(owner), apple_speech: 'unsupported', tinyasr: await packReadiness() }
}

export async function saveDeviceVoice(owner: string, change: VoiceChange): Promise<DeviceVoice> {
  if (iosBuild) return gustNative.setVoiceConfig(change)
  const next = { ...readWebPreference(owner) }
  if (change.engine) next.engine = change.engine
  if (change.offlineFallback) next.offlineFallback = change.offlineFallback === 'none' ? undefined : change.offlineFallback
  window.localStorage.setItem(preferenceKey(owner), JSON.stringify(next))
  return getDeviceVoice(owner)
}

/** Keeps the latest names on the iPhone, so on-device speech knows them without a connection. */
export async function rememberHints(hints: string[]): Promise<void> {
  if (iosBuild) await gustNative.setVoiceConfig({ hints })
}

export async function downloadVoice(engine: LocalEngine, onPercent: (percent: number) => void): Promise<void> {
  if (!iosBuild) {
    const { installPack } = await import('./webSpeech')
    return installPack(onPercent)
  }
  const listener = await gustNative.addListener('voiceDownload', (event) => {
    if (event.engine === engine && event.percent !== undefined) onPercent(event.percent)
  })
  try {
    await gustNative.downloadVoice({ engine })
  } finally {
    await listener.remove()
  }
}

export async function cancelVoiceDownload(): Promise<void> {
  if (iosBuild) return gustNative.cancelVoiceDownload()
  const { cancelPackInstall } = await import('./webSpeech')
  cancelPackInstall()
}

export async function removeVoice(): Promise<void> {
  if (iosBuild) {
    await gustNative.removeVoice()
    return
  }
  const { removePack } = await import('./webSpeech')
  await removePack()
}

const PROVIDER_NAMES: Record<string, string> = {
  apple_speech: 'Apple speech on this iPhone',
  tinyasr: 'TinyASR on your device',
  elevenlabs: 'ElevenLabs Scribe v3',
  openrouter: 'Scribe v2 via OpenRouter',
}

/** Says which engine really produced the text, including when the backup stepped in. */
export function describeTranscription(source: CaptureReviewResponse['transcription']): string | null {
  if (!source) return null
  const name = PROVIDER_NAMES[source.provider] ?? source.provider
  return source.fallback_reason
    ? `Transcribed with ${name} because the ElevenLabs credits ran out.`
    : `Transcribed with ${name}.`
}
