import { SpeechError } from './engines'
import { packReadiness } from './pack'
import { SAMPLE_RATE } from './tinyasr'
import type { SpeechJob, SpeechJobResult } from './tinyasr.worker'

export { cancelPackInstall, installPack, packReadiness, removePack } from './pack'

const RECOGNITION_TIMEOUT_MS = 120_000

let worker: Worker | null = null

/** Starts the recognizer's worker without loading the model. One worker is reused for the whole visit. */
export function warmBrowserSpeech(): Worker {
  worker ??= new Worker(new URL('./tinyasr.worker.ts', import.meta.url), { type: 'module' })
  return worker
}

function stopWorker() {
  worker?.terminate()
  worker = null
}

/** Browsers can only decode recorded audio on the page, but they do it off the main thread. */
async function decode(recording: Blob): Promise<Float32Array> {
  let audio: AudioBuffer
  try {
    audio = await new OfflineAudioContext(1, 1, SAMPLE_RATE).decodeAudioData(await recording.arrayBuffer())
  } catch {
    throw new SpeechError('failed')
  }
  const mono = new Float32Array(audio.getChannelData(0))
  for (let channel = 1; channel < audio.numberOfChannels; channel += 1) {
    const samples = audio.getChannelData(channel)
    for (let index = 0; index < mono.length; index += 1) mono[index] += samples[index]
  }
  if (audio.numberOfChannels > 1) {
    for (let index = 0; index < mono.length; index += 1) mono[index] /= audio.numberOfChannels
  }
  return mono
}

/** Turns one recording into text in this browser. The audio is never sent anywhere. */
export async function transcribeInBrowser(recording: Blob, hints: string[]): Promise<string> {
  if (await packReadiness() !== 'ready') throw new SpeechError('notInstalled')
  const samples = await decode(recording)
  const active = warmBrowserSpeech()
  const result = await new Promise<SpeechJobResult>((resolve) => {
    // A worker that crashed or hangs is replaced; the next recording starts with a fresh one.
    function giveUp() {
      stopWorker()
      resolve({ error: 'failed' })
    }
    const timer = setTimeout(giveUp, RECOGNITION_TIMEOUT_MS)
    active.onmessage = (event: MessageEvent<SpeechJobResult>) => { clearTimeout(timer); resolve(event.data) }
    active.onerror = () => { clearTimeout(timer); giveUp() }
    active.postMessage({ samples, hints } satisfies SpeechJob, [samples.buffer])
  })
  if ('error' in result) throw new SpeechError(result.error)
  return result.text
}
