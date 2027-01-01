import { readFileSync } from 'node:fs'
import path from 'node:path'
import { DecompressionStream } from 'node:stream/web'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { cancelPackInstall, installPack, packReadiness, removePack } from '../lib/speech/pack'
import { recognize } from '../lib/speech/tinyasr'

class FakeCaches {
  stores = new Map<string, Map<string, Response>>()
  has = (name: string) => Promise.resolve(this.stores.has(name))
  keys = () => Promise.resolve([...this.stores.keys()])
  delete = (name: string) => Promise.resolve(this.stores.delete(name))
  open = (name: string) => {
    const store = this.stores.get(name) ?? new Map<string, Response>()
    this.stores.set(name, store)
    return Promise.resolve({
      match: (key: string) => Promise.resolve(store.get(key)),
      put: (key: string, response: Response) => { store.set(key, response); return Promise.resolve() },
    })
  }
}

let fakeCaches: FakeCaches
let quota: number

function respondWith(bytes: Uint8Array) {
  const fetchMock = vi.fn(() => Promise.resolve(new Response(bytes)))
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

beforeEach(() => {
  fakeCaches = new FakeCaches()
  quota = 1_000_000_000
  vi.stubGlobal('caches', fakeCaches)
  vi.stubGlobal('Worker', class {})
  vi.stubGlobal('OfflineAudioContext', class {})
  vi.stubGlobal('DecompressionStream', DecompressionStream)
  vi.stubGlobal('navigator', {
    onLine: true,
    storage: { estimate: () => Promise.resolve({ quota, usage: 0 }), persist: () => Promise.resolve(true) },
  })
})

afterEach(() => vi.unstubAllGlobals())

describe('speech download', () => {
  it('stores nothing when the bytes are not the pinned ones', async () => {
    const fetchMock = respondWith(new Uint8Array(1_936_861))

    await expect(installPack(vi.fn())).rejects.toMatchObject({ code: 'damagedPack' })

    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fakeCaches.stores.size).toBe(0)
    expect(await packReadiness()).toBe('downloadable')
  })

  it('reports a cut-off download and allows another try', async () => {
    respondWith(new Uint8Array(100))
    await expect(installPack(vi.fn())).rejects.toMatchObject({ code: 'download' })
    await expect(installPack(vi.fn())).rejects.toMatchObject({ code: 'download' })
  })

  it('asks a public host for a pinned revision without account details', async () => {
    const fetchMock = respondWith(new Uint8Array(1))
    await expect(installPack(vi.fn())).rejects.toBeTruthy()

    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit]
    expect(url).toMatch(/^https:\/\/huggingface\.co\/TelegramMessenger\/TinyASR\/resolve\/[0-9a-f]{40}\//)
    expect(init).toMatchObject({ credentials: 'omit', referrerPolicy: 'no-referrer' })
  })

  it('does not wait for a browser that asks before keeping files', async () => {
    vi.stubGlobal('navigator', {
      storage: { estimate: () => Promise.resolve({ quota, usage: 0 }), persist: () => new Promise<boolean>(() => {}) },
    })
    const fetchMock = respondWith(new Uint8Array(100))
    await expect(installPack(vi.fn())).rejects.toMatchObject({ code: 'download' })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('refuses to start without enough free space', async () => {
    quota = 1_000_000
    const fetchMock = respondWith(new Uint8Array(1))

    await expect(installPack(vi.fn())).rejects.toMatchObject({ code: 'lowStorage' })
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('stops when cancelled and leaves nothing behind', async () => {
    vi.stubGlobal('fetch', vi.fn((_url: string, init: RequestInit) => new Promise((_resolve, reject) => {
      init.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
    })))
    const install = installPack(vi.fn())
    await vi.waitFor(() => expect(fetch).toHaveBeenCalled())
    expect(await packReadiness()).toBe('downloading')
    cancelPackInstall()

    await expect(install).rejects.toMatchObject({ code: 'cancelled' })
    expect(await packReadiness()).toBe('downloadable')
  })

  it('notices files the browser cleared or cut short', async () => {
    const revision = '0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239'
    const cache = await fakeCaches.open(`gust-speech-${revision}`)
    await cache.put(`/speech-pack/${revision}/en-ru-uk.tzf`, new Response('', { headers: { 'Content-Length': '38257705' } }))
    expect(await packReadiness()).toBe('downloadable')
    await cache.put(`/speech-pack/${revision}/silero_vad.onnx`, new Response('', { headers: { 'Content-Length': '2204103' } }))
    expect(await packReadiness()).toBe('ready')

    await removePack()
    expect(await packReadiness()).toBe('downloadable')
  })

  it('is unsupported where the browser lacks a needed feature', async () => {
    vi.stubGlobal('DecompressionStream', undefined)
    expect(await packReadiness()).toBe('unsupported')
    await expect(installPack(vi.fn())).rejects.toMatchObject({ code: 'unavailable' })
  })
})

it('refuses a damaged model instead of guessing', async () => {
  const wasm = readFileSync(path.resolve(import.meta.dirname, '../lib/speech/tinyasr.wasm'))
  await expect(recognize({
    wasm, model: new Uint8Array(1000), voiceActivity: new Uint8Array(1000), samples: new Float32Array(16_000), hints: [],
  })).rejects.toMatchObject({ code: 'damagedPack' })
})
