import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Mic } from 'lucide-react'

import { ApiError, getAISettings, saveAISettings, type AISelection } from '../../lib/api'
import { gustNative, iosBuild } from '../../lib/ios'
import { Button } from '../Button'
import { useNotifications } from '../Notifications'
import { SettingsCard } from './SettingsCard'

const labels: Record<keyof AISelection, string> = {
  dictation: 'Dictation',
  extraction: 'Task extraction',
  categorization: 'Group assignment',
  email_summary: 'Email summary',
}

const models: Record<string, string> = {
  elevenlabs: 'ElevenLabs Scribe v3',
  openrouter_scribe: 'ElevenLabs Scribe v2 via OpenRouter',
  muse: 'Muse Ember 1.1 via OpenRouter',
  claude: 'Claude Haiku 5.5 via OpenRouter',
  gpt_terra: 'GPT Terra Latest via OpenRouter',
  jev: 'TypeSafe Jev via OpenRouter',
  openai_decision: 'OpenAI GPT-6 Luna Decisions',
  gemini_decision: 'Google Gemini Decision 2',
  extractor: 'Use the extraction model',
  formatted: 'Formatted task list',
}

function formatStorage(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

export function AIAndVoiceSettings({ csrf }: { csrf?: string | null }) {
  const queryClient = useQueryClient()
  const { notifyError, notifySuccess } = useNotifications()
  const query = useQuery({ queryKey: ['ai-settings'], queryFn: getAISettings })
  const [storage, setStorage] = useState<{ count: number; bytes: number } | null>(null)
  const save = useMutation({
    mutationFn: (selection: AISelection) => saveAISettings(selection, csrf ?? ''),
    onMutate: async () => { await queryClient.cancelQueries({ queryKey: ['ai-settings'] }) },
    onSuccess: (next) => {
      queryClient.setQueryData(['ai-settings'], next)
      notifySuccess('Model settings saved.')
    },
    onError: (error) => notifyError(error instanceof ApiError ? error.message : 'Could not save model settings.'),
  })

  useEffect(() => {
    if (!iosBuild) return
    let active = true
    void gustNative.drafts().then((result) => {
      if (active) setStorage({ count: result.drafts.length, bytes: result.storageBytes ?? 0 })
    }).catch(() => undefined)
    return () => { active = false }
  }, [])

  return (
    <SettingsCard icon={Mic} title="AI & Voice">
      <p className="text-sm text-on-surface-variant">Gust saves audio on this iPhone, then sends it for transcription. Direct ElevenLabs Scribe v3 automatically falls back to OpenRouter Scribe v2 if monthly credits run out.</p>
      {query.isLoading ? <div className="skeleton-shimmer h-28 rounded-card" aria-busy="true" /> : null}
      {query.isError ? (
        <div className="space-y-2">
          <p className="text-sm text-on-surface-variant">Could not load AI and voice model settings.</p>
          <Button variant="secondary" size="sm" disabled={query.isFetching} onClick={() => void query.refetch()}>Retry loading model settings</Button>
        </div>
      ) : null}
      {query.data ? (Object.keys(labels) as Array<keyof AISelection>).map((job) => {
        const { options, ...selection } = query.data
        const selected = selection[job]
        const choices = options[job] ?? []
        const updateSelection = (nextValue: string) => {
          const normalized: AISelection = {
            dictation: options.dictation?.includes(selection.dictation) ? selection.dictation : (options.dictation?.[0] ?? selection.dictation),
            extraction: options.extraction?.includes(selection.extraction) ? selection.extraction : (options.extraction?.[0] ?? selection.extraction),
            categorization: options.categorization?.includes(selection.categorization) ? selection.categorization : (options.categorization?.[0] ?? selection.categorization),
            email_summary: options.email_summary?.includes(selection.email_summary) ? selection.email_summary : (options.email_summary?.[0] ?? selection.email_summary),
            [job]: nextValue,
          }
          save.mutate(normalized)
        }
        return <label key={job} className="flex min-h-12 items-center justify-between gap-3 rounded-card bg-surface-container-high px-3 text-sm">
          <span>{labels[job]}</span>
          <select className="min-w-0 max-w-[60%] bg-transparent text-right text-primary" value={selected}
            disabled={!csrf || save.isPending} onChange={(event) => updateSelection(event.target.value)}>
            {!choices.includes(selected) ? <option value={selected} disabled>{models[selected] ?? selected} · unavailable</option> : null}
            {choices.map((choice) => <option key={choice} value={choice}>{models[choice] ?? choice}</option>)}
          </select>
        </label>
      }) : null}
      {storage ? (
        <div className="flex min-h-11 items-center justify-between gap-3 rounded-card bg-surface-container-high px-3 text-sm">
          <span className="text-on-surface-variant">Unresolved local drafts</span>
          <span className="font-medium tabular-nums text-on-surface">{storage.count} · {formatStorage(storage.bytes)}</span>
        </div>
      ) : null}
    </SettingsCard>
  )
}
