import { useCallback, useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'

import type { SessionStatus } from '../../lib/api'
import { iosBuild } from '../../lib/ios'
import type { RecordedAudio } from '../../lib/microphone'
import { requireCsrfToken } from '../../lib/sessionSecurity'
import { warmDeviceSpeech } from '../../lib/speech/deviceVoice'
import { readWebDrafts, removeWebDraft, saveWebDraft, type WebVoiceDraft } from '../../lib/speech/webDrafts'
import { beginBrowserRecording, loadHints, sendBrowserAudio, sendBrowserDraft, transcribeBrowserRecording, type BrowserRecording } from './captureSpeech'

export type BrowserVoiceJob = { recording: BrowserRecording; useCloud?: boolean } | { draftId: string }

/** Browser recordings and transcripts that wait for a connection, kept apart for each account. */
export function useBrowserVoice(session: SessionStatus | undefined) {
  const queryClient = useQueryClient()
  const owner = session?.user?.id ?? null
  const [drafts, setDrafts] = useState<WebVoiceDraft[]>([])
  const started = useRef<ReturnType<typeof beginBrowserRecording> | null>(null)
  const lastJob = useRef<BrowserVoiceJob | null>(null)
  const refresh = useCallback(() => setDrafts(iosBuild ? [] : readWebDrafts(owner)), [owner])
  useEffect(() => {
    lastJob.current = null
    refresh()
  }, [refresh])

  /** Called when the capture sheet opens, never at launch. A failure surfaces when a recording needs it. */
  const warm = useCallback(() => {
    void warmDeviceSpeech(owner).then((used) => used ? loadHints(queryClient) : undefined).catch(() => undefined)
  }, [owner, queryClient])

  function begin() {
    lastJob.current = null
    started.current = beginBrowserRecording(owner)
  }

  function finish(audio: RecordedAudio) {
    return { recording: { ...(started.current ?? beginBrowserRecording(owner)), audio } }
  }

  async function process(job: BrowserVoiceJob) {
    lastJob.current = job
    const context = {
      owner: owner ?? '', queryClient, csrf: () => requireCsrfToken(session),
      timezone: session?.timezone ?? Intl.DateTimeFormat().resolvedOptions().timeZone,
    }
    try {
      if ('recording' in job) {
        if (job.recording.owner && job.recording.owner !== owner) throw new Error('This recording belongs to another account.')
        const draft = job.useCloud ? null : await transcribeBrowserRecording(job.recording, context)
        if (!draft) return await sendBrowserAudio(job.recording, context)
        // From here on a retry repeats the saved words; the audio is no longer needed.
        lastJob.current = { draftId: draft.id }
        refresh()
        return await sendBrowserDraft(draft.id, context)
      }
      return await sendBrowserDraft(job.draftId, context)
    } finally {
      refresh()
    }
  }

  function edit(draft: WebVoiceDraft, text: string) {
    if (!owner || draft.submitted) return
    setDrafts(saveWebDraft(owner, { ...draft, text }))
  }

  function discard(id: string) {
    if (!owner) return
    if (lastJob.current && 'draftId' in lastJob.current && lastJob.current.draftId === id) lastJob.current = null
    setDrafts(removeWebDraft(owner, id))
  }

  return { drafts, lastJob, warm, begin, finish, process, edit, discard }
}
