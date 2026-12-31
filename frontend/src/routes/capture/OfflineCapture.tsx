import { useState } from 'react'

import { Button } from '../../components/Button'
import { gustNative, nativeLocalPort, type NativeDraft } from '../../lib/ios'
import { asSpeechError } from '../../lib/speech/engines'
import { transcribeNativeDraft } from './captureSpeech'
import { useNativeRecorder } from './useNativeRecorder'

export function OfflineCapture({ onReconnect }: { onReconnect: () => void }) {
  const [unlocked, setUnlocked] = useState(false)
  const [unlocking, setUnlocking] = useState(false)
  const [savingText, setSavingText] = useState(false)
  const [text, setText] = useState('')
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [transcript, setTranscript] = useState('')
  const recorder = useNativeRecorder((draft) => void showSaved(draft), unlocked)

  async function showSaved(draft: NativeDraft) {
    setNotice('Recording saved on this iPhone.')
    setTranscript('')
    setError('')
    try {
      setTranscript((await transcribeNativeDraft(draft)).transcript ?? '')
    } catch (reason) {
      setError(asSpeechError(reason)?.message ?? 'The recording is saved, but it could not be turned into text yet.')
    }
  }

  async function unlock() {
    if (unlocking) return
    setUnlocking(true)
    setError('')
    try {
      await gustNative.unlock({ localPort: nativeLocalPort() })
      setUnlocked(true)
    } catch {
      setError('Sign in online before opening saved recordings on this iPhone.')
    } finally {
      setUnlocking(false)
    }
  }

  async function saveText() {
    if (savingText || !text.trim()) return
    setSavingText(true)
    setError('')
    try {
      await gustNative.saveText({ text })
      setText('')
      setNotice('Text saved on this iPhone.')
      await recorder.refresh()
    } catch {
      setError('The draft could not be saved.')
    } finally {
      setSavingText(false)
    }
  }

  return <main className="safe-area-shell mx-auto grid min-h-screen max-w-md content-center gap-4 px-5 pb-16 text-on-surface">
    <h1 className="font-display text-3xl font-bold">Offline capture</h1>
    <p className="text-sm text-on-surface-variant">Saved drafts will wait on this iPhone until Gust reconnects.</p>
    {!unlocked ? <Button variant="primary" disabled={unlocking} onClick={() => void unlock()}>{unlocking ? 'Unlocking…' : 'Unlock saved drafts'}</Button> : <>
      {recorder.isRecording ? <Button variant="primary" onClick={recorder.stop}>Stop &amp; Save</Button>
        : <Button variant="primary" disabled={recorder.isLoading} onClick={() => void recorder.start()}>Record</Button>}
      {recorder.error ? <p role="alert">{recorder.error}</p> : null}
      {!recorder.isRecording ? <>
        <label className="space-y-2">
          <span className="block text-sm">Type a brain dump</span>
          <textarea className="w-full rounded-card bg-surface-container-high px-3 py-2 text-on-surface"
            value={text} onChange={(event) => setText(event.target.value)} maxLength={20_000} rows={3} />
        </label>
        <Button variant="secondary" disabled={savingText || !text.trim()} onClick={() => void saveText()}>{savingText ? 'Saving…' : 'Save text on iPhone'}</Button>
      </> : null}
      {transcript ? <p className="whitespace-pre-wrap rounded-card bg-surface-container-high px-3 py-2 text-sm">{transcript}</p> : null}
      <p role="status" className="text-sm">{notice} {recorder.drafts.length} saved.</p>
    </>}
    <Button variant="secondary" disabled={recorder.isRecording} onClick={onReconnect}>Try reconnecting</Button>
    {error ? <p role="alert" className="text-sm">{error}</p> : null}
  </main>
}
