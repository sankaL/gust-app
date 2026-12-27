import { useCallback, useEffect, useRef, useState } from 'react'
import type { PluginListenerHandle } from '@capacitor/core'

import { waitForLiveBootstrap } from '../../lib/bootstrap'
import { gustNative, iosBuild, type NativeDraft } from '../../lib/ios'

export function useNativeRecorder(onSaved: (draft: NativeDraft) => void, signedIn: boolean, timezone?: string | null) {
  const [isRecording, setRecording] = useState(false)
  const [isLoading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [level, setLevel] = useState(0)
  const [seconds, setSeconds] = useState(0)
  const [drafts, setDrafts] = useState<NativeDraft[]>([])
  const busy = useRef(false)
  const cancelRequested = useRef(false)
  const mounted = useRef(true)
  const refreshSeq = useRef(0)
  const saved = useRef(onSaved)
  useEffect(() => { saved.current = onSaved }, [onSaved])
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  const refresh = useCallback(async () => {
    if (!iosBuild || !signedIn) return
    const seq = ++refreshSeq.current
    try {
      const result = await gustNative.drafts({ includeBytes: false })
      if (mounted.current && seq === refreshSeq.current) setDrafts(result.drafts)
    } catch {
      if (mounted.current && seq === refreshSeq.current) setError('Saved recordings could not be loaded.')
    }
  }, [signedIn])

  useEffect(() => {
    if (!iosBuild || !signedIn) {
      refreshSeq.current += 1
      setRecording(false)
      setLevel(0)
      setSeconds(0)
      setDrafts([])
      setError(null)
      return
    }
    let active = true
    const handles: PluginListenerHandle[] = []
    function attach(handle: PluginListenerHandle) {
      if (active) handles.push(handle)
      else void handle.remove().catch(() => undefined)
    }
    function reattach() {
      if (document.visibilityState === 'hidden') return
      void gustNative.recordingState().then(({ recording, seconds: recorded }) => {
        if (active) { setRecording(recording); setSeconds(recorded) }
      }).catch(() => { if (active) setError('The microphone state could not be restored.') })
      void refresh()
    }
    reattach()
    void gustNative.addListener('level', (event) => { if (active) { setLevel(event.level ?? 0); setSeconds(event.seconds ?? 0) } })
      .then(attach).catch(() => { if (active) setLevel(0) })
    void gustNative.addListener('interrupted', (event) => {
      if (!active) return
      setRecording(false)
      setLevel(0)
      setError(
        event.saveError
          ? 'Recording stopped and could not be saved.'
          : 'Recording stopped. Check Saved recordings for recoverable audio.'
      )
      void refresh()
    }).then(attach).catch(() => { if (active) setError('Recording updates could not reconnect.') })
    document.addEventListener('visibilitychange', reattach)
    return () => {
      active = false
      document.removeEventListener('visibilitychange', reattach)
      for (const handle of handles) void handle.remove().catch(() => undefined)
    }
  }, [refresh, signedIn])

  async function start() {
    if (busy.current) return false
    busy.current = true
    cancelRequested.current = false
    setLoading(true)
    setError(null)
    try {
      if (!signedIn) {
        await waitForLiveBootstrap()
      }
      const result = await gustNative.record({ timezone: timezone ?? undefined })
      if (!mounted.current || cancelRequested.current) {
        if (result.recording) void gustNative.interrupt().catch(() => undefined)
        return false
      }
      setSeconds(0)
      setLevel(0)
      setRecording(result.recording)
      if (result.denied) setError('Allow microphone access in iPhone Settings or type your capture.')
      return result.recording
    } catch {
      if (mounted.current) setError('The iPhone microphone could not start. You can still type.')
      return false
    } finally {
      busy.current = false
      cancelRequested.current = false
      if (mounted.current) setLoading(false)
    }
  }

  function stop() {
    if (busy.current) {
      cancelRequested.current = true
      return
    }
    busy.current = true
    setLoading(true)
    void gustNative.stop().then((draft) => {
      if (!mounted.current) return
      setRecording(false)
      setLevel(0)
      saved.current(draft)
    }).catch(() => {
      if (!mounted.current) return
      setRecording(false)
      setLevel(0)
      setError('The recording could not be finalized. Check Saved recordings.')
      void gustNative.recordingState().then(({ recording, seconds: recorded }) => {
        if (mounted.current) { setRecording(recording); setSeconds(recorded) }
      }).catch(() => undefined)
    }).finally(() => {
      busy.current = false
      if (mounted.current) setLoading(false)
      void refresh()
    })
  }

  function cancel() {
    if (busy.current) {
      cancelRequested.current = true
      return
    }
    busy.current = true
    setLoading(true)
    void gustNative.interrupt().then(() => {
      if (!mounted.current) return
      setRecording(false)
      setLevel(0)
    }).catch(() => {
      if (!mounted.current) return
      setRecording(false)
      setLevel(0)
      setError('Check Saved recordings for recovered audio.')
    }).finally(() => {
      busy.current = false
      if (mounted.current) setLoading(false)
      void refresh()
    })
  }

  return { isRecording, isLoading, error, setError, start, stop, cancel, stream: null, level, seconds, drafts, refresh }
}
