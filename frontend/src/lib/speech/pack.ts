import { SpeechError, type SpeechReadiness } from './engines'

type PackFile = { name: string; packedSize: number; size: number; sha256: string }

// Keep in step with GustSpeechPack in frontend/ios/App/App/GustSpeech.swift.
const REVISION = '0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239'
const SOURCE = `https://huggingface.co/TelegramMessenger/TinyASR/resolve/${REVISION}/models/`
export const MODEL: PackFile = {
  name: 'en-ru-uk.tzf', packedSize: 33_400_935, size: 38_257_705,
  sha256: '5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53',
}
export const VOICE_ACTIVITY: PackFile = {
  name: 'silero_vad.onnx', packedSize: 1_936_861, size: 2_204_103,
  sha256: '4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13',
}
const CACHE_PREFIX = 'gust-speech-'
const CACHE_NAME = CACHE_PREFIX + REVISION
const NEEDED_BYTES = 120_000_000
const STALL_TIMEOUT_MS = 30_000
// The smallest module that uses a SIMD instruction; browsers without SIMD reject it.
const SIMD_PROBE = new Uint8Array([
  0, 97, 115, 109, 1, 0, 0, 0, 1, 5, 1, 96, 0, 1, 123, 3, 2, 1, 0, 10, 10, 1, 8, 0, 65, 0, 253, 15, 253, 98, 11,
])

let installing: { controller: AbortController; done: Promise<void> } | null = null

function isSupported() {
  return typeof caches !== 'undefined' && typeof Worker !== 'undefined' && typeof DecompressionStream !== 'undefined'
    && typeof OfflineAudioContext !== 'undefined' && typeof crypto?.subtle !== 'undefined'
    && typeof WebAssembly !== 'undefined' && WebAssembly.validate(SIMD_PROBE)
}

const entry = (file: PackFile) => `/speech-pack/${REVISION}/${file.name}`

/** Reads one verified file, or null when it was never downloaded or the browser cleared it. */
export async function readPackFile(file: PackFile): Promise<Uint8Array | null> {
  const stored = await (await caches.open(CACHE_NAME)).match(entry(file))
  if (!stored) return null
  const bytes = new Uint8Array(await stored.arrayBuffer())
  return bytes.byteLength === file.size ? bytes : null
}

export async function removePack(): Promise<void> {
  installing?.controller.abort()
  const names = await caches.keys()
  await Promise.all(names.filter((name) => name.startsWith(CACHE_PREFIX)).map((name) => caches.delete(name)))
}

export async function packReadiness(): Promise<SpeechReadiness> {
  if (!isSupported()) return 'unsupported'
  if (installing) return 'downloading'
  // Checked every time: a browser may clear stored files when the device runs low on space.
  if (!await caches.has(CACHE_NAME)) return 'downloadable'
  const cache = await caches.open(CACHE_NAME)
  const found = await Promise.all([MODEL, VOICE_ACTIVITY].map(async (file) => {
    const stored = await cache.match(entry(file))
    return stored?.headers.get('Content-Length') === String(file.size)
  }))
  return found.every(Boolean) ? 'ready' : 'downloadable'
}

async function readBody(response: Response, limit: number, controller: AbortController, onBytes: (count: number) => void) {
  if (!response.ok || !response.body) throw new SpeechError('download')
  const bytes = new Uint8Array(limit)
  const reader = response.body.getReader()
  let received = 0
  let stall = setTimeout(() => controller.abort(new SpeechError('download')), STALL_TIMEOUT_MS)
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      if (received + value.byteLength > limit) throw new SpeechError('damagedPack')
      bytes.set(value, received)
      received += value.byteLength
      onBytes(received)
      clearTimeout(stall)
      stall = setTimeout(() => controller.abort(new SpeechError('download')), STALL_TIMEOUT_MS)
    }
  } finally {
    clearTimeout(stall)
    reader.cancel().catch(() => undefined)
  }
  if (received !== limit) throw new SpeechError('download')
  return bytes
}

/** Downloads one file and returns its contents only if the bytes are exactly the pinned ones. */
async function fetchVerified(file: PackFile, controller: AbortController, onBytes: (count: number) => void) {
  const url = `${SOURCE}${file.name}.gz`
  // A public file at a pinned address: no cookies, no referrer, nothing about the account.
  // fallow-ignore-next-line security-sink
  const response = await fetch(url, {
    signal: controller.signal, credentials: 'omit', referrerPolicy: 'no-referrer', cache: 'no-store',
  })
  const packed = await readBody(response, file.packedSize, controller, onBytes)
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', packed))
  const actual = Array.from(digest, (byte) => byte.toString(16).padStart(2, '0')).join('')
  if (actual !== file.sha256) throw new SpeechError('damagedPack')
  const unpacked = await new Response(
    new Blob([packed]).stream().pipeThrough(new DecompressionStream('gzip')),
  ).arrayBuffer()
  if (unpacked.byteLength !== file.size) throw new SpeechError('damagedPack')
  return unpacked
}

async function requireSpace() {
  const estimate = await navigator.storage?.estimate?.()
  if (estimate?.quota !== undefined && estimate.quota - (estimate.usage ?? 0) < NEEDED_BYTES) {
    throw new SpeechError('lowStorage')
  }
  // Asking to persist lowers the chance of eviction; a refusal is fine. Never awaited: Firefox asks the
  // user first, and an unanswered question must not hold up the download or its Cancel button.
  void navigator.storage?.persist?.().catch(() => false)
}

async function download(controller: AbortController, onPercent: (percent: number) => void) {
  const total = MODEL.packedSize + VOICE_ACTIVITY.packedSize
  const report = (bytes: number) => onPercent(Math.floor((bytes / total) * 100))
  try {
    await requireSpace()
    const voiceActivity = await fetchVerified(VOICE_ACTIVITY, controller, report)
    const model = await fetchVerified(MODEL, controller, (count) => report(VOICE_ACTIVITY.packedSize + count))
    const names = await caches.keys()
    await Promise.all(names.filter((name) => name.startsWith(CACHE_PREFIX)).map((name) => caches.delete(name)))
    controller.signal.throwIfAborted()
    // Nothing is stored until both files are verified, and the model goes last.
    const cache = await caches.open(CACHE_NAME)
    for (const [file, bytes] of [[VOICE_ACTIVITY, voiceActivity], [MODEL, model]] as const) {
      await cache.put(entry(file), new Response(bytes, { headers: { 'Content-Length': String(file.size) } }))
    }
  } catch (error) {
    await caches.delete(CACHE_NAME)
    if (error instanceof SpeechError) throw error
    if (controller.signal.reason instanceof SpeechError) throw controller.signal.reason
    if (controller.signal.aborted) throw new SpeechError('cancelled')
    throw new SpeechError((error as { name?: string } | null)?.name === 'QuotaExceededError' ? 'lowStorage' : 'download')
  }
}

export async function installPack(onPercent: (percent: number) => void): Promise<void> {
  if (!isSupported()) throw new SpeechError('unavailable')
  if (!installing) {
    if (await packReadiness() === 'ready') return
    const controller = new AbortController()
    const done = download(controller, onPercent).finally(() => { installing = null })
    installing = { controller, done }
  }
  await installing.done
}

export function cancelPackInstall() {
  installing?.controller.abort()
}
