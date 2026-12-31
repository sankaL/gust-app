import { useCallback, useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { useNotifications } from '../../components/Notifications'
import {
  approveAllExtractedTasks,
  approveExtractedTask,
  completeCapture,
  createTextCapture,
  discardAllExtractedTasks,
  discardExtractedTask,
  reExtractNativeCapture,
  listExtractedTasks,
  listGroups,
  listPendingTasks,
  type CaptureReviewResponse,
  type ExtractedTask,
  type SubmitCaptureResponse,
} from '../../lib/api'
import { fetchSessionStatusForQuery, waitForLiveBootstrap } from '../../lib/bootstrap'
import { ensureCsrfToken, requireCsrfToken } from '../../lib/sessionSecurity'
import { TASK_SCREEN_GC_TIME_MS, TASK_SCREEN_STALE_TIME_MS } from '../../lib/taskScreenCache'
import type { RecordedAudio } from '../../lib/microphone'
import { buildVoiceCaptureError, captureErrorMessage, resolveCaptureId, uniqueCaptureIds, type CaptureErrorState } from './captureModel'
import { gustNative, iosBuild, type NativeDraft } from '../../lib/ios'
import { describeTranscription } from '../../lib/speech/deviceVoice'
import { OfflineCaptureError, processNativeDraft } from './captureSpeech'
import { useBrowserVoice, type BrowserVoiceJob } from './useBrowserVoice'
import { useNativeRecorder } from './useNativeRecorder'
import { useCaptureRecorder } from './useCaptureRecorder'

function useCaptureState() {
  const [textExpanded, setTextExpanded] = useState(false)
  const [textDraft, setTextDraft] = useState('')
  const [transcript, setTranscript] = useState('')
  const [source, setSource] = useState<string | null>(null)
  const [reviewCaptureId, setReviewCaptureId] = useState<string | null>(null)
  const [showStaging, setShowStaging] = useState(false)
  const [transcriptionError, setTranscriptionError] = useState<CaptureErrorState | null>(null)
  const [textCaptureError, setTextCaptureError] = useState<string | null>(null)
  const [summary, setSummary] = useState<SubmitCaptureResponse | null>(null)
  const [editTask, setEditTask] = useState<ExtractedTask | null>(null)
  return { transcript, setTranscript, source, setSource, textExpanded, setTextExpanded, textDraft, setTextDraft, reviewCaptureId, setReviewCaptureId, showStaging, setShowStaging, transcriptionError, setTranscriptionError, textCaptureError, setTextCaptureError, summary, setSummary, editTask, setEditTask }
}

const EMPTY_EXTRACTED_TASKS: ExtractedTask[] = []

function asTaskList(data: unknown): ExtractedTask[] {
  return Array.isArray(data) ? (data as ExtractedTask[]) : EMPTY_EXTRACTED_TASKS
}

function useCaptureQueries(reviewCaptureId: string | null, showStaging: boolean, needsGroups: boolean) {
  const queryClient = useQueryClient()
  const session = useQuery({
    queryKey: ['session-status'],
    queryFn: () => fetchSessionStatusForQuery(queryClient),
    retry: false,
  })
  const pending = useQuery({
    queryKey: ['pending-tasks'],
    queryFn: listPendingTasks,
    enabled: !!session.data?.signed_in,
    staleTime: TASK_SCREEN_STALE_TIME_MS,
    gcTime: TASK_SCREEN_GC_TIME_MS,
  })
  const extracted = useQuery({ queryKey: ['extracted-tasks', reviewCaptureId], queryFn: () => listExtractedTasks(reviewCaptureId!), enabled: !!reviewCaptureId && showStaging })
  // Groups only matter while capture or review UI is on screen; other routes load them lazily themselves.
  const groups = useQuery({
    queryKey: ['groups'],
    queryFn: listGroups,
    enabled: !!session.data?.signed_in && needsGroups,
    staleTime: TASK_SCREEN_STALE_TIME_MS,
    gcTime: TASK_SCREEN_GC_TIME_MS,
  })
  // The shell reads these lists on every screen, so an unexpected payload must not take it down.
  const pendingTasks = asTaskList(pending.data).filter((task) => task.status === 'pending')
  const extractedTasks = asTaskList(extracted.data)
  const visiblePending = showStaging && reviewCaptureId
    ? pendingTasks.filter((task) => task.capture_id !== reviewCaptureId)
    : pendingTasks
  return { session, pending, extracted, groups, pendingTasks, extractedTasks, visiblePending }
}

function useCaptureMutations(
  state: ReturnType<typeof useCaptureState>,
  session: ReturnType<typeof useCaptureQueries>['session'],
  refs: {
    activeDraft: React.MutableRefObject<string | null>
    attempted: React.MutableRefObject<Set<string>>
    reviewCaptureId: React.MutableRefObject<string | null>
    showStaging: React.MutableRefObject<boolean>
  },
  browser: ReturnType<typeof useBrowserVoice>,
) {
  const queryClient = useQueryClient()
  const reExtractResetRef = useRef<() => void>(() => undefined)
  const beginReview = ({ capture_id: captureId, extracted_tasks: extractedTasks, transcript_text, transcription }: CaptureReviewResponse) => {
    // The capture response already carries the staged tasks; seeding skips a second round trip.
    queryClient.setQueryData(['extracted-tasks', captureId], extractedTasks)
    reExtractResetRef.current()
    state.setTranscript(transcript_text); state.setSource(describeTranscription(transcription)); state.setSummary(null); state.setTextCaptureError(null); state.setTranscriptionError(null)
    state.setReviewCaptureId(captureId); state.setShowStaging(true)
    void queryClient.invalidateQueries({ queryKey: ['pending-tasks'] })
  }
  // Captures work on the device before any request, so being offline must not pause them.
  const text = useMutation({
    networkMode: iosBuild ? 'always' : 'online',
    mutationFn: async (value: string) => {
      if (iosBuild) {
        if (!session.data?.csrf_token) await waitForLiveBootstrap()
        const draft = await gustNative.saveText({ text: value, timezone: session.data?.timezone ?? undefined })
        refs.activeDraft.current = draft.id
        refs.attempted.current.add(draft.id)
        return processNativeDraft(draft, false, queryClient)
      }
      return createTextCapture(value, await ensureCsrfToken(session.data, queryClient))
    },
    onSuccess: (response) => {
      beginReview(response)
      if (iosBuild && response.status === 'extraction_failed') {
        state.setTranscriptionError({
          message: 'Processing stopped. Your saved draft is available to retry.',
          requestId: null, canRetry: true,
        })
      }
    },
    onError: (error) => {
      if (error instanceof OfflineCaptureError) {
        state.setTextDraft('')
        state.setTranscriptionError(buildVoiceCaptureError(error))
        return
      }
      state.setTextCaptureError(captureErrorMessage(error, 'Text capture could not be prepared.'))
    },
  })
  const voice = useMutation({
    networkMode: 'always',
    mutationFn: (job: BrowserVoiceJob) => browser.process(job),
    onSuccess: (response) => {
      beginReview(response)
      if (response.status !== 'extraction_failed') { browser.lastJob.current = null; return }
      state.setTranscriptionError({
        message: 'Processing stopped. Your saved transcript is available to retry.',
        requestId: null, canRetry: true,
      })
    },
    onError: (error) => state.setTranscriptionError(buildVoiceCaptureError(error)),
  })
  const nativeVoice = useMutation({
    networkMode: 'always',
    mutationFn: async ({ id, draft, retryFailed = false }: { id: string; draft?: NativeDraft; retryFailed?: boolean }) =>
      processNativeDraft(draft ?? await gustNative.useDraft({ id }), retryFailed, queryClient),
    onSuccess: (response) => {
      if (!refs.showStaging.current || refs.reviewCaptureId.current === response.capture_id) beginReview(response)
      else void queryClient.invalidateQueries({ queryKey: ['pending-tasks'] })
      if (response.status === 'extraction_failed' || response.status === 'transcription_failed') {
        state.setTranscriptionError({
          message: 'Processing stopped. Your saved recording is available to retry.',
          requestId: null, canRetry: true,
        })
      }
    },
    onError: (error) => state.setTranscriptionError(buildVoiceCaptureError(error)),
  })
  const reExtract = useMutation({
    mutationFn: ({ captureId, text: nextText }: { captureId: string; text: string }) =>
      reExtractNativeCapture(captureId, nextText, requireCsrfToken(session.data)),
    onSuccess: (proposals, variables) => {
      queryClient.setQueryData(['extracted-tasks', variables.captureId], proposals)
      if (refs.reviewCaptureId.current === variables.captureId) {
        state.setTranscript(variables.text)
        state.setTranscriptionError(null)
      }
      void queryClient.invalidateQueries({ queryKey: ['extracted-tasks', variables.captureId] })
      void queryClient.invalidateQueries({ queryKey: ['pending-tasks'] })
    },
  })
  reExtractResetRef.current = reExtract.reset
  return { text, voice, nativeVoice, reExtract }
}

type ReviewContext = {
  state: ReturnType<typeof useCaptureState>
  queries: ReturnType<typeof useCaptureQueries>
  notifyError: (message: string) => string
  notifySuccess: (message: string) => string
}

function availableTasks(tasks: unknown) {
  return asTaskList(tasks)
}

function taskCaptureId(context: ReviewContext, taskId: string) {
  return resolveCaptureId(
    taskId,
    availableTasks(context.queries.pending.data),
    availableTasks(context.queries.extracted.data),
    context.state.reviewCaptureId,
  )
}

function useCaptureReviewActions(context: ReviewContext) {
  const queryClient = useQueryClient()
  const refresh = async (captureId?: string | null) => {
    const work = [queryClient.invalidateQueries({ queryKey: ['pending-tasks'] }), queryClient.invalidateQueries({ queryKey: ['tasks'] })]
    if (captureId) work.unshift(queryClient.invalidateQueries({ queryKey: ['extracted-tasks', captureId] }))
    await Promise.all(work)
  }
  const taskAction = async (taskId: string, action: (captureId: string, taskId: string, csrfToken: string) => Promise<unknown>, success: string, fallback: string) => {
    const captureId = taskCaptureId(context, taskId)
    if (!captureId) return void context.notifyError('Task context is unavailable. Refresh and try again.')
    try { await action(captureId, taskId, requireCsrfToken(context.queries.session.data)); await refresh(captureId); context.notifySuccess(success) }
    catch (error) { context.notifyError(captureErrorMessage(error, fallback)) }
  }
  const captureAction = async (action: (captureId: string, csrfToken: string) => Promise<unknown>, success: string) => {
    if (!context.state.reviewCaptureId) return
    await action(context.state.reviewCaptureId, requireCsrfToken(context.queries.session.data)); await refresh(context.state.reviewCaptureId); context.notifySuccess(success)
  }
  const pendingAction = async (action: (captureId: string, csrfToken: string) => Promise<unknown>, success: string) => {
    if (!context.queries.visiblePending.length) return
    const csrf = requireCsrfToken(context.queries.session.data)
    await Promise.all(uniqueCaptureIds(context.queries.visiblePending).map((id) => action(id, csrf)))
    await refresh(null); context.notifySuccess(success)
  }
  const everyPendingAction = async (action: (captureId: string, csrfToken: string) => Promise<unknown>, success: string) => {
    const pending = availableTasks(context.queries.pending.data)
    if (!pending.length) return
    const csrf = requireCsrfToken(context.queries.session.data)
    await Promise.all(uniqueCaptureIds(pending).map((id) => action(id, csrf)))
    await refresh(context.state.reviewCaptureId); context.notifySuccess(success)
  }
  return {
    approveEverything: () => everyPendingAction(approveAllExtractedTasks, 'Approved all pending tasks.'),
    discardEverything: () => everyPendingAction(discardAllExtractedTasks, 'Discarded all pending tasks.'), refresh, approve: (id: string) => taskAction(id, approveExtractedTask, 'Task approved.', 'Failed to approve task.'), discard: (id: string) => taskAction(id, discardExtractedTask, 'Task discarded.', 'Failed to discard task.'), approveAll: () => captureAction(approveAllExtractedTasks, 'Approved all extracted tasks.'), discardAll: () => captureAction(discardAllExtractedTasks, 'Discarded all extracted tasks.'), approvePending: () => pendingAction(approveAllExtractedTasks, 'Approved all older pending tasks.'), discardPending: () => pendingAction(discardAllExtractedTasks, 'Discarded all older pending tasks.') }
}

export function useCaptureController({ isActive = true }: { isActive?: boolean } = {}) {
  const state = useCaptureState()
  const queries = useCaptureQueries(state.reviewCaptureId, state.showStaging, isActive || state.editTask !== null)
  const { notifyError, notifySuccess } = useNotifications()
  const activeDraft = useRef<string | null>(null)
  const attempted = useRef(new Set<string>())
  const reviewCaptureIdRef = useRef<string | null>(state.reviewCaptureId)
  const showStagingRef = useRef(state.showStaging)
  reviewCaptureIdRef.current = state.reviewCaptureId
  showStagingRef.current = state.showStaging
  const browser = useBrowserVoice(queries.session.data)
  const mutations = useCaptureMutations(state, queries.session, {
    activeDraft, attempted, reviewCaptureId: reviewCaptureIdRef, showStaging: showStagingRef,
  }, browser)
  const draftBusy = useRef(false)
  const completingCapture = useRef<string | null>(null)
  const onAudio = useCallback((audio: RecordedAudio) => {
    if (!audio.blob.size) return state.setTranscriptionError({ message: 'No audio was captured. Try again or use text capture.', requestId: null, canRetry: false })
    const job = browser.finish(audio)
    attempted.current.add(job.recording.id)
    mutations.voice.mutate(job)
  }, [browser, mutations.voice, state])
  const browserRecorder = useCaptureRecorder(onAudio)
  const nativeVoiceRef = useRef(mutations.nativeVoice)
  const textPendingRef = useRef(mutations.text.isPending)
  nativeVoiceRef.current = mutations.nativeVoice
  textPendingRef.current = mutations.text.isPending
  const onNativeSaved = useCallback((draft: NativeDraft) => {
    activeDraft.current = draft.id
    attempted.current.add(draft.id)
    nativeVoiceRef.current.mutate({ id: draft.id, draft })
  }, [])
  const sessionVerified = queries.session.data?.signed_in === true && (!iosBuild || Boolean(queries.session.data?.csrf_token))
  const native = useNativeRecorder(onNativeSaved, sessionVerified, queries.session.data?.timezone)
  const recorder = iosBuild ? native : browserRecorder
  const refreshDrafts = native.refresh
  useEffect(() => {
    if (mutations.nativeVoice.isSuccess || mutations.nativeVoice.isError || mutations.text.isSuccess || mutations.text.isError) void refreshDrafts()
  }, [mutations.nativeVoice.isSuccess, mutations.nativeVoice.isError, mutations.text.isSuccess, mutations.text.isError, refreshDrafts])
  useEffect(() => {
    if (!iosBuild) return
    function flush() {
      if (!navigator.onLine || nativeVoiceRef.current.isPending || textPendingRef.current ||
          draftBusy.current || showStagingRef.current || document.visibilityState === 'hidden') return
      const next = native.drafts.find((draft) => draft.state === 'saved' && !attempted.current.has(draft.id))
      if (next) onNativeSaved(next)
    }
    function handleOnline() {
      attempted.current.clear()
      flush()
    }
    flush()
    window.addEventListener('online', handleOnline)
    document.addEventListener('visibilitychange', flush)
    return () => {
      window.removeEventListener('online', handleOnline)
      document.removeEventListener('visibilitychange', flush)
    }
  }, [native.drafts, mutations.nativeVoice.isPending, mutations.text.isPending, state.showStaging, onNativeSaved])
  // Transcripts that waited out a lost connection, or an earlier visit, are sent once Gust is reachable.
  const browserVoiceRef = useRef(mutations.voice)
  browserVoiceRef.current = mutations.voice
  const editingDraft = useRef(false)
  useEffect(() => {
    if (iosBuild) return
    function flush() {
      if (!navigator.onLine || browserVoiceRef.current.isPending || textPendingRef.current ||
          showStagingRef.current || editingDraft.current || browserRecorder.isRecording) return
      const next = browser.drafts.find((draft) => !attempted.current.has(draft.id))
      if (!next || !queries.session.data?.csrf_token) return
      attempted.current.add(next.id)
      browserVoiceRef.current.mutate({ draftId: next.id })
    }
    function handleOnline() {
      attempted.current.clear()
      flush()
    }
    flush()
    window.addEventListener('online', handleOnline)
    return () => window.removeEventListener('online', handleOnline)
  }, [browser.drafts, browserRecorder.isRecording, mutations.voice.isPending, mutations.text.isPending, state.showStaging, queries.session.data?.csrf_token])
  const processDraft = async (draft: Pick<NativeDraft, 'id'>, useCloud = false) => {
    if (draftBusy.current || nativeVoiceRef.current.isPending) return
    draftBusy.current = true
    try {
      if (useCloud) await gustNative.switchToCloud({ id: draft.id })
      const prepared = await gustNative.useDraft({ id: draft.id })
      activeDraft.current = draft.id
      attempted.current.add(draft.id)
      state.setShowStaging(false)
      state.setTranscriptionError(null)
      nativeVoiceRef.current.mutate({ id: draft.id, draft: prepared, retryFailed: true })
    } catch (error) {
      notifyError(captureErrorMessage(error, 'This saved recording could not be recovered.'))
    } finally {
      draftBusy.current = false
    }
  }
  const sendBrowserJob = (job: BrowserVoiceJob) => {
    state.setTranscriptionError(null); state.setShowStaging(false)
    mutations.voice.mutate(job)
  }
  const discardDraft = async (id: string) => {
    try {
      await gustNative.discard({ id })
      attempted.current.delete(id)
      if (activeDraft.current === id) activeDraft.current = null
      await native.refresh()
    } catch (error) {
      notifyError(captureErrorMessage(error, 'This recording could not be discarded.'))
    }
  }

  const review = useCaptureReviewActions({ state, queries, notifyError, notifySuccess })
  const startRecording = async () => {
    state.setTranscriptionError(null); state.setTextCaptureError(null); state.setReviewCaptureId(null); state.setSummary(null)
    browser.begin(); activeDraft.current = null
    const started = await recorder.start(); if (!started) state.setTextExpanded(true)
  }
  const cancelRecording = () => { browser.lastJob.current = null; activeDraft.current = null; recorder.cancel() }
  const retryVoice = () => {
    if (iosBuild && activeDraft.current) {
      if (mutations.nativeVoice.isPending) return
      state.setTranscriptionError(null)
      mutations.nativeVoice.mutate({ id: activeDraft.current, retryFailed: true })
      return
    }
    if (browser.lastJob.current && !mutations.voice.isPending) sendBrowserJob(browser.lastJob.current)
  }
  /** The only way a recording made for on-device speech reaches the cloud: its owner asks for it. */
  const useCloudInstead = () => {
    if (!window.confirm('Send this recording to Gust for cloud transcription? The audio will leave this device.')) return
    if (iosBuild) {
      if (activeDraft.current) void processDraft({ id: activeDraft.current }, true)
      return
    }
    const job = browser.lastJob.current
    if (job && 'recording' in job && !mutations.voice.isPending) sendBrowserJob({ ...job, useCloud: true })
  }
  const completeReview = async () => {
    const captureId = state.reviewCaptureId
    if (!captureId || completingCapture.current === captureId) return
    completingCapture.current = captureId
    try {
      await completeCapture(captureId, requireCsrfToken(queries.session.data))
      if (reviewCaptureIdRef.current === captureId) {
        mutations.reExtract.reset()
        state.setShowStaging(false); state.setReviewCaptureId(null); state.setTranscript('')
      }
      if (iosBuild) {
        try {
          const draft = (await gustNative.drafts()).drafts.find((item) => item.captureId === captureId)
          if (draft) await discardDraft(draft.id)
        } catch {
          // Capture is already completed server-side; local file remains removable in Saved recordings.
        }
      }
      notifySuccess('Capture review completed.')
    }
    catch (error) { notifyError(captureErrorMessage(error, 'Failed to complete capture.')) }
    finally {
      if (completingCapture.current === captureId) completingCapture.current = null
    }
  }
  return { state, queries, mutations, recorder, native, browser, editingDraft, sendBrowserJob, useCloudInstead, processDraft, discardDraft, review, retryVoice, canRetry: iosBuild ? activeDraft.current !== null : browser.lastJob.current !== null, startRecording, cancelRecording, completeReview }
}
