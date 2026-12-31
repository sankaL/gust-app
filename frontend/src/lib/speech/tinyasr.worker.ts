import { SpeechError, asSpeechError, type SpeechErrorCode } from './engines'
import { MODEL, VOICE_ACTIVITY, readPackFile, removePack } from './pack'
import { recognize } from './tinyasr'
import wasmUrl from './tinyasr.wasm?url'

export type SpeechJob = { samples: Float32Array; hints: string[] }
export type SpeechJobResult = { text: string } | { error: SpeechErrorCode }

let wasm: Promise<ArrayBuffer> | null = null

/** Fetched as soon as the worker starts, so a recording that ends offline can still be read. */
function loadWasm() {
  wasm ??= fetch(wasmUrl).then((response) => {
    if (!response.ok) throw new SpeechError('failed')
    return response.arrayBuffer()
  }).catch((error: unknown) => {
    wasm = null
    throw error
  })
  return wasm
}

async function run({ samples, hints }: SpeechJob): Promise<SpeechJobResult> {
  try {
    const [model, voiceActivity, engine] = await Promise.all([
      readPackFile(MODEL), readPackFile(VOICE_ACTIVITY), loadWasm(),
    ])
    if (!model || !voiceActivity) throw new SpeechError('notInstalled')
    return { text: await recognize({ wasm: engine, model, voiceActivity, samples, hints }) }
  } catch (error) {
    const code = asSpeechError(error)?.code ?? 'failed'
    if (code === 'damagedPack') await removePack()
    return { error: code }
  }
}

loadWasm().catch(() => undefined) // Tried again with the first recording.
self.onmessage = (event: MessageEvent<SpeechJob>) => {
  void run(event.data).then((result) => self.postMessage(result))
}
