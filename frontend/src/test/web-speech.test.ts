import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { SpeechJob, SpeechJobResult } from '../lib/speech/tinyasr.worker'

const engine = vi.hoisted(() => ({ recognize: vi.fn() }))
const pack = vi.hoisted(() => ({
  packReadiness: vi.fn(), readPackFile: vi.fn(), removePack: vi.fn(), installPack: vi.fn(), cancelPackInstall: vi.fn(),
  MODEL: { name: 'model' }, VOICE_ACTIVITY: { name: 'vad' },
}))
vi.mock('../lib/speech/pack', () => pack)
vi.mock('../lib/speech/tinyasr', () => ({ SAMPLE_RATE: 16_000, recognize: engine.recognize }))

let workers: FakeWorker[]
let reply: SpeechJobResult | 'crash'

class FakeWorker {
  onmessage: ((event: { data: SpeechJobResult }) => void) | null = null
  onerror: (() => void) | null = null
  terminate = vi.fn()
  jobs: SpeechJob[] = []
  constructor() { workers.push(this) }
  postMessage(job: SpeechJob) {
    this.jobs.push(job)
    queueMicrotask(() => { if (reply === 'crash') this.onerror?.(); else this.onmessage?.({ data: reply }) })
  }
}

beforeEach(() => {
  vi.resetModules()
  workers = []
  reply = { text: 'Call Kalo' }
  pack.packReadiness.mockReset().mockResolvedValue('ready')
  pack.readPackFile.mockReset().mockResolvedValue(new Uint8Array(1))
  pack.removePack.mockReset().mockResolvedValue(undefined)
  engine.recognize.mockReset().mockResolvedValue('Call Kalo')
  vi.stubGlobal('Worker', FakeWorker)
  vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response(new Uint8Array(4)))))
  vi.stubGlobal('OfflineAudioContext', class {
    decodeAudioData = () => Promise.resolve({
      numberOfChannels: 2, getChannelData: (channel: number) => Float32Array.of(channel === 0 ? 1 : 0, 0.5),
    })
  })
})
afterEach(() => vi.unstubAllGlobals())

const recording = { arrayBuffer: () => Promise.resolve(new ArrayBuffer(8)) } as Blob

describe('browser recognizer', () => {
  it('mixes the recording to mono and reuses one worker', async () => {
    const { transcribeInBrowser } = await import('../lib/speech/webSpeech')

    await expect(transcribeInBrowser(recording, ['Kalo'])).resolves.toBe('Call Kalo')
    await transcribeInBrowser(recording, [])

    expect(workers).toHaveLength(1)
    expect([...workers[0].jobs[0].samples]).toEqual([0.5, 0.5])
    expect(workers[0].jobs[0].hints).toEqual(['Kalo'])
  })

  it('replaces a crashed worker', async () => {
    const { transcribeInBrowser } = await import('../lib/speech/webSpeech')
    reply = 'crash'
    await expect(transcribeInBrowser(recording, [])).rejects.toMatchObject({ code: 'failed' })
    expect(workers[0].terminate).toHaveBeenCalledOnce()

    reply = { text: 'Again' }
    await expect(transcribeInBrowser(recording, [])).resolves.toBe('Again')
    expect(workers).toHaveLength(2)
  })

  it('reports an unreadable recording and missing files', async () => {
    const { transcribeInBrowser } = await import('../lib/speech/webSpeech')
    vi.stubGlobal('OfflineAudioContext', class { decodeAudioData = () => Promise.reject(new Error('bad')) })
    await expect(transcribeInBrowser(recording, [])).rejects.toMatchObject({ code: 'failed' })

    pack.packReadiness.mockResolvedValue('downloadable')
    await expect(transcribeInBrowser(recording, [])).rejects.toMatchObject({ code: 'notInstalled' })
  })
})

describe('speech worker', () => {
  async function send(job: SpeechJob) {
    const posted = new Promise<SpeechJobResult>((resolve) => vi.stubGlobal('postMessage', resolve))
    await import('../lib/speech/tinyasr.worker')
    self.onmessage?.(new MessageEvent('message', { data: job }))
    return posted
  }
  const job = () => ({ samples: new Float32Array(1), hints: ['Kalo'] })

  it('returns the recognized text', async () => {
    await expect(send(job())).resolves.toEqual({ text: 'Call Kalo' })
    expect(engine.recognize).toHaveBeenCalledWith(expect.objectContaining({ hints: ['Kalo'] }))
  })

  it('asks for the download when the files are gone', async () => {
    pack.readPackFile.mockResolvedValue(null)
    await expect(send(job())).resolves.toEqual({ error: 'notInstalled' })
  })

  it('removes a damaged download so it can be fetched again', async () => {
    engine.recognize.mockRejectedValue(Object.assign(new Error('bad'), { code: 'damagedPack' }))
    await expect(send(job())).resolves.toEqual({ error: 'damagedPack' })
    expect(pack.removePack).toHaveBeenCalledOnce()
  })

  it('hides unexpected failures behind a plain one', async () => {
    engine.recognize.mockRejectedValue(new Error('trap'))
    await expect(send(job())).resolves.toEqual({ error: 'failed' })
  })
})
