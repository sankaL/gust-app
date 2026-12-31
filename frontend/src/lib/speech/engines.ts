/** Where a recording is turned into text. The same names are used by the iPhone app and the API. */
export type SpeechEngine = 'cloud' | 'apple_speech' | 'tinyasr'
export type LocalEngine = Exclude<SpeechEngine, 'cloud'>
export type SpeechReadiness = 'ready' | 'downloadable' | 'downloading' | 'unsupported'

/** Speech choices and downloads that belong to this device, never to the account. */
export type DeviceVoice = Record<LocalEngine, SpeechReadiness> & {
  engine: SpeechEngine
  offlineFallback?: LocalEngine
}

export const LOCAL_ENGINES: LocalEngine[] = ['apple_speech', 'tinyasr']

const SPEECH_MESSAGES = {
  unavailable: 'This on-device recognizer is not available here.',
  notInstalled: 'The on-device speech files are missing. Download them in Settings, then retry.',
  noSpeech: 'No speech was detected in this recording.',
  damagedPack: 'The speech download was damaged and has been removed. Download it again in Settings.',
  lowStorage: 'Free up about 120 MB of space, then try the download again.',
  download: 'The speech download did not finish. Check your connection and try again.',
  cancelled: 'The speech download was cancelled.',
  needsTranscript: 'This recording is set to stay on this device. Transcribe it here first.',
  alreadySent: 'This recording was already sent. Retry it to finish.',
  failed: 'This device could not transcribe the recording. The recording is still saved.',
} as const

export type SpeechErrorCode = keyof typeof SPEECH_MESSAGES

export class SpeechError extends Error {
  readonly code: SpeechErrorCode

  constructor(code: SpeechErrorCode) {
    super(SPEECH_MESSAGES[code])
    this.name = 'SpeechError'
    this.code = code
  }
}

/** Recognizes an on-device speech failure from this app or from the iPhone plugin. */
export function asSpeechError(error: unknown): SpeechError | null {
  if (error instanceof SpeechError) return error
  const code = (error as { code?: unknown } | null)?.code
  return typeof code === 'string' && Object.hasOwn(SPEECH_MESSAGES, code)
    ? new SpeechError(code as SpeechErrorCode)
    : null
}
