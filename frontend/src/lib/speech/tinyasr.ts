import { SpeechError } from './engines'

const LANGUAGE = 'en'
const ERROR_BYTES = 512
export const SAMPLE_RATE = 16_000
// Speech that starts on the very first sample can be missed, so every recording gets a short lead-in.
const LEAD_SAMPLES = SAMPLE_RATE * 0.3
const CHUNK_SAMPLES = SAMPLE_RATE

type TinyAsrExports = {
  memory: WebAssembly.Memory
  tinyasr_alloc(size: number): number
  tinyasr_dealloc(pointer: number, size: number): void
  tinyasr_load(asr: number, asrSize: number, vad: number, vadSize: number, error: number, errorSize: number): number
  tinyasr_free(models: number): void
  tinyasr_file_new(models: number, language: number, beam: number, error: number, errorSize: number): number
  tinyasr_file_set_context(file: number, title: number, description: number, caption: number, score: number): void
  tinyasr_file_push(file: number, samples: number, count: number): void
  tinyasr_file_finish(file: number): void
  tinyasr_file_next(file: number): number
  tinyasr_file_free(file: number): void
}

/** Runs the pinned TinyASR build over one recording. Meant for a worker: it blocks while it works. */
export async function recognize(input: {
  wasm: BufferSource
  model: Uint8Array
  voiceActivity: Uint8Array
  samples: Float32Array
  hints: string[]
}): Promise<string> {
  const { instance } = await WebAssembly.instantiate(input.wasm, { env: { now: () => performance.now() / 1000 } })
  const engine = instance.exports as unknown as TinyAsrExports

  // The heap can move whenever it grows, so views are always taken fresh.
  function copyIn(bytes: Uint8Array) {
    const pointer = engine.tinyasr_alloc(bytes.byteLength)
    if (!pointer) throw new SpeechError('failed')
    new Uint8Array(engine.memory.buffer, pointer, bytes.byteLength).set(bytes)
    return { pointer, size: bytes.byteLength, free: () => engine.tinyasr_dealloc(pointer, bytes.byteLength) }
  }
  const text = (value: string) => copyIn(new TextEncoder().encode(`${value}\0`))
  function readString(pointer: number) {
    const heap = new Uint8Array(engine.memory.buffer)
    return new TextDecoder().decode(heap.slice(pointer, heap.indexOf(0, pointer)))
  }

  const error = copyIn(new Uint8Array(ERROR_BYTES))
  const model = copyIn(input.model)
  const voiceActivity = copyIn(input.voiceActivity)
  const models = engine.tinyasr_load(
    model.pointer, model.size, voiceActivity.pointer, voiceActivity.size, error.pointer, error.size,
  )
  model.free()
  voiceActivity.free()
  if (!models) throw new SpeechError('damagedPack')

  const language = text(LANGUAGE)
  const file = engine.tinyasr_file_new(models, language.pointer, 0, error.pointer, error.size)
  if (!file) throw new SpeechError('failed')
  if (input.hints.length > 0) {
    const context = text(input.hints.join(', '))
    engine.tinyasr_file_set_context(file, context.pointer, 0, 0, 0)
    context.free()
  }

  const words: string[] = []
  function drain() {
    for (let next = engine.tinyasr_file_next(file); next; next = engine.tinyasr_file_next(file)) {
      const pieces = JSON.parse(readString(next)) as Array<{ text: string }>
      words.push(...pieces.map((piece) => piece.text))
    }
  }
  function push(samples: Float32Array) {
    const chunk = copyIn(new Uint8Array(samples.buffer, samples.byteOffset, samples.byteLength))
    engine.tinyasr_file_push(file, chunk.pointer, samples.length)
    chunk.free()
    drain()
  }
  push(new Float32Array(LEAD_SAMPLES))
  for (let start = 0; start < input.samples.length; start += CHUNK_SAMPLES) {
    push(input.samples.subarray(start, start + CHUNK_SAMPLES))
  }
  engine.tinyasr_file_finish(file)
  drain()
  engine.tinyasr_file_free(file)
  engine.tinyasr_free(models)

  const transcript = words.join(' ').trim()
  if (!transcript) throw new SpeechError('noSpeech')
  return transcript
}
