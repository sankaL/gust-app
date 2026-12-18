import { useCallback, useEffect, useRef, useState } from 'react'
import type { PluginListenerHandle } from '@capacitor/core'

import { gustNative, iosBuild, type NativeDraft } from '../../lib/ios'

export function useNativeRecorder(onSaved: (draft: NativeDraft) => void, signedIn: boolean, timezone?: string | null) {
  const [isRecording, setRecording] = useState(false)
  const [isLoading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [level, setLevel] = useState(0)
  const [seconds, setSeconds] = useState(0)
  const [drafts, setDrafts] = useState<NativeDraft[]>([])
  const busy = useRef(false)
  const saved = useRef(onSaved)
  useEffect(() => { saved.current = onSaved }, [onSaved])

  const refresh = useCallback(async () => {
    if (!iosBuild || !signedIn) return
    try {
      setDrafts((await gustNative.drafts()).drafts)
    } catch {
      setError('Saved recordings could not be loaded.')
    }
  }, [signedIn])

  useEffect(() => {
    if (!iosBuild || !signedIn) return
    let active = true
    const handles: PluginListenerHandle[] = []
    function attach(handle: PluginListenerHandle) {
      if (active) handles.push(handle)
      else void handle.remove()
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
    void gustNative.addListener('interrupted', () => {
      if (!active) return
      setRecording(false)
      setLevel(0)
      setError('Recording stopped. Check Saved recordings for recoverable audio.')
      void refresh()
    }).then(attach).catch(() => { if (active) setError('Recording updates could not reconnect.') })
    document.addEventListener('visibilitychange', reattach)
    return () => {
      active = false
      document.removeEventListener('visibilitychange', reattach)
      for (const handle of handles) void handle.remove()
    }
  }, [refresh, signedIn])

  async function start() {
    if (busy.current) return false
    busy.current = true
    setLoading(true)
    setError(null)
    try {
      const result = await gustNative.record({ timezone: timezone ?? undefined })
      setSeconds(0)
      setLevel(0)
      setRecording(result.recording)
      if (result.denied) setError('Allow microphone access in iPhone Settings or type your capture.')
      return result.recording
    } catch {
      setError('The iPhone microphone could not start. You can still type.')
      return false
    } finally {
      busy.current = false
      setLoading(false)
    }
  }

  function stop() {
    if (busy.current) return
    busy.current = true
    void gustNative.stop().then((draft) => {
      setRecording(false)
      setLevel(0)
      saved.current(draft)
    }).catch(() => {
      setRecording(false)
      setLevel(0)
      setError('The recording could not be finalized. Check Saved recordings.')
    }).finally(() => { busy.current = false; void refresh() })
  }

  function cancel() {
    if (busy.current) return
    busy.current = true
    void gustNative.interrupt().then(() => {
      setRecording(false)
      setLevel(0)
    }).catch(() => {
      setRecording(false)
      setLevel(0)
      setError('Check Saved recordings for recovered audio.')
    }).finally(() => { busy.current = false; void refresh() })
  }

  return { isRecording, isLoading, error, setError, start, stop, cancel, stream: null, level, seconds, drafts, refresh }
}
