import { useEffect, useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { X } from 'lucide-react'

import { ApiError, getVoiceSettings, saveVoiceSettings, type VoicePreferences, type VoiceSettings as VoiceSettingsData } from '../../lib/api'
import { iosBuild } from '../../lib/ios'
import { cancelVoiceDownload, downloadVoice, getDeviceVoice, rememberHints, removeVoice, saveDeviceVoice } from '../../lib/speech/deviceVoice'
import { LOCAL_ENGINES, asSpeechError, type DeviceVoice, type LocalEngine, type SpeechEngine } from '../../lib/speech/engines'
import { Button } from '../Button'
import { useNotifications } from '../Notifications'
import { InlineNotice, Switch } from '../ui/controls'
import { SelectRow } from './SettingsCard'

const MAX_SAVED_TERMS = 40
const DEVICE = iosBuild ? 'this iPhone' : 'this browser'
const ENGINE_NAMES: Record<SpeechEngine, string> = {
  cloud: 'Cloud',
  apple_speech: 'Apple speech, on device',
  tinyasr: 'TinyASR, on device',
}

function engineStatus(engine: LocalEngine, device: DeviceVoice, percent: number | null) {
  switch (device[engine]) {
    case 'ready': return engine === 'apple_speech' ? 'Ready to use without a connection. It may not follow your saved words.' : 'Ready to use without a connection.'
    case 'downloading': return percent === null ? 'Downloading…' : `Downloading… ${percent}%`
    case 'downloadable': return engine === 'tinyasr' ? 'English. About 35 MB to download, 40 MB once stored.' : 'Uses your iPhone language. iOS manages the download.'
    case 'unsupported': return engine === 'apple_speech' ? 'Needs iOS 26 or later.' : 'Not supported here.'
  }
}

function EngineDownload({ engine, device, onChanged }: { engine: LocalEngine; device: DeviceVoice; onChanged: () => void }) {
  const { notifyError } = useNotifications()
  const [percent, setPercent] = useState<number | null>(null)
  const install = useMutation({
    networkMode: 'always',
    mutationFn: () => downloadVoice(engine, setPercent),
    onMutate: () => setPercent(0),
    onError: (error) => {
      const failure = asSpeechError(error)
      if (failure?.code !== 'cancelled') notifyError(failure?.message ?? 'The speech download did not finish.')
    },
    onSettled: () => { setPercent(null); onChanged() },
  })
  const remove = useMutation({
    networkMode: 'always',
    mutationFn: removeVoice,
    onError: () => notifyError('The speech download could not be removed.'),
    onSettled: onChanged,
  })
  const shown = install.isPending ? { ...device, [engine]: 'downloading' as const } : device
  const inUse = device.engine === engine || device.offlineFallback === engine

  return (
    <div className="flex min-h-12 items-center justify-between gap-3 rounded-card bg-surface-container-high px-3 py-2 text-sm">
      <div className="min-w-0">
        <p>{ENGINE_NAMES[engine]}</p>
        <p className="text-xs text-on-surface-variant" role="status">{engineStatus(engine, shown, percent)}</p>
      </div>
      {shown[engine] === 'downloadable' ? <Button variant="secondary" size="sm" onClick={() => install.mutate()}>Download</Button> : null}
      {shown[engine] === 'downloading' && engine === 'tinyasr' ? <Button variant="ghost" size="sm" onClick={() => void cancelVoiceDownload().catch(() => undefined)}>Cancel</Button> : null}
      {shown[engine] === 'ready' && engine === 'tinyasr' && !inUse ? <Button variant="ghost" size="sm" disabled={remove.isPending} onClick={() => remove.mutate()}>Remove</Button> : null}
    </div>
  )
}

function DeviceSpeech({ owner, enabled, hints }: { owner: string; enabled: boolean; hints: string[] }) {
  const queryClient = useQueryClient()
  const { notifyError } = useNotifications()
  const queryKey = ['device-voice', owner]
  const query = useQuery({
    queryKey,
    networkMode: 'always',
    queryFn: () => getDeviceVoice(owner),
    refetchInterval: ({ state }) => LOCAL_ENGINES.some((engine) => state.data?.[engine] === 'downloading') ? 2_000 : false,
  })
  const save = useMutation({
    networkMode: 'always',
    mutationFn: (change: Parameters<typeof saveDeviceVoice>[1]) => saveDeviceVoice(owner, change),
    onSuccess: (next) => queryClient.setQueryData(queryKey, next),
    onError: (error) => notifyError(asSpeechError(error)?.message ?? 'Could not save the speech setting on this device.'),
  })
  useEffect(() => { void rememberHints(hints).catch(() => undefined) }, [hints])
  const device = query.data
  // A device that already chose on-device speech keeps its controls, so recordings never switch silently.
  if (!device) return query.isError ? <p className="text-sm text-on-surface-variant">On-device speech settings could not be loaded.</p> : null
  if (!enabled && device.engine === 'cloud' && !device.offlineFallback) return null

  const engines = LOCAL_ENGINES.filter((engine) => iosBuild || engine !== 'apple_speech')
  const ready = engines.filter((engine) => device[engine] === 'ready')
  const option = (engine: LocalEngine) => ({ value: engine, label: ENGINE_NAMES[engine], disabled: device[engine] !== 'ready' })
  const selected = [device.engine, device.offlineFallback].find((engine) => engine && engine !== 'cloud' && device[engine] !== 'ready')

  return (
    <div className="space-y-3">
      <h3 className="text-sm font-semibold">Speech on {DEVICE}</h3>
      <SelectRow label="Speech to text" value={device.engine} disabled={save.isPending}
        options={[{ value: 'cloud', label: ENGINE_NAMES.cloud }, ...engines.map(option)]}
        onChange={(engine) => save.mutate({ engine: engine as SpeechEngine })} />
      {device.engine === 'cloud' ? (
        <SelectRow label="When offline" value={device.offlineFallback ?? 'none'} disabled={save.isPending || (ready.length === 0 && !device.offlineFallback)}
          options={[{ value: 'none', label: 'Keep the recording for later' }, ...engines.map(option)]}
          onChange={(engine) => save.mutate({ offlineFallback: engine as LocalEngine | 'none' })} />
      ) : null}
      {selected ? <InlineNotice tone="warning" role="alert">The files for {ENGINE_NAMES[selected]} are missing. Download them again, or choose another option.</InlineNotice> : null}
      {engines.map((engine) => <EngineDownload key={engine} engine={engine} device={device} onChanged={() => void query.refetch()} />)}
      <p className="text-xs leading-5 text-on-surface-variant">
        These choices apply only to {DEVICE}. On-device speech keeps the audio here. The text still goes to Gust, which uses its AI services to find your tasks.
      </p>
    </div>
  )
}

function Vocabulary({ settings, disabled, onSave }: { settings: VoiceSettingsData; disabled: boolean; onSave: (change: Partial<VoicePreferences>) => void }) {
  const [term, setTerm] = useState('')
  const terms = settings.saved_terms

  function add(event: FormEvent) {
    event.preventDefault()
    const next = term.trim()
    if (!next) return
    if (!terms.some((saved) => saved.toLowerCase() === next.toLowerCase())) onSave({ saved_terms: [...terms, next] })
    setTerm('')
  }

  return (
    <div className="space-y-3">
      <Switch label="Recognize my names" checked={settings.personalized_vocabulary} disabled={disabled}
        description="Uses your group names and saved words so speech spells them correctly. ElevenLabs receives them with cloud recordings, at a small extra charge."
        onChange={(personalized_vocabulary) => onSave({ personalized_vocabulary })} />
      {settings.personalized_vocabulary ? (
        <>
          <form className="flex items-center gap-2" onSubmit={add}>
            <input aria-label="Add a name or word" placeholder="Add a name or word" value={term} maxLength={50}
              className="h-11 min-w-0 flex-1 rounded-card bg-surface-container-high px-3 text-base text-on-surface"
              onChange={(event) => setTerm(event.target.value)} />
            <Button type="submit" variant="secondary" disabled={disabled || !term.trim() || terms.length >= MAX_SAVED_TERMS}>Add</Button>
          </form>
          {terms.length > 0 ? (
            <>
              <ul className="flex flex-wrap gap-2" aria-label="Saved words">
                {terms.map((saved) => (
                  <li key={saved} className="flex min-h-9 items-center gap-1 rounded-pill bg-surface-container-high pl-3 text-sm">
                    {saved}
                    <button type="button" aria-label={`Remove ${saved}`} disabled={disabled}
                      className="flex h-9 w-9 items-center justify-center rounded-full text-on-surface-variant outline-none focus-visible:ring-2 focus-visible:ring-primary/60"
                      onClick={() => onSave({ saved_terms: terms.filter((item) => item !== saved) })}>
                      <X className="h-3.5 w-3.5" strokeWidth={2.2} />
                    </button>
                  </li>
                ))}
              </ul>
              <Button variant="ghost" size="sm" disabled={disabled} onClick={() => { if (window.confirm('Remove all saved words?')) onSave({ saved_terms: [] }) }}>Reset saved words</Button>
            </>
          ) : null}
        </>
      ) : null}
    </div>
  )
}

function SpeechNotices() {
  const [open, setOpen] = useState(false)
  const notices = useQuery({
    queryKey: ['speech-notices'],
    queryFn: async () => (await import('../../lib/speech/notices.txt?raw')).default,
    enabled: open,
    staleTime: Infinity,
  })
  return (
    <details className="text-xs text-on-surface-variant" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary className="min-h-8 cursor-pointer">Speech software licenses</summary>
      <pre className="max-h-64 overflow-auto whitespace-pre-wrap font-body">{notices.isError ? 'The licenses could not be loaded.' : notices.data ?? 'Loading…'}</pre>
    </details>
  )
}

export function VoiceSettings({ csrf, owner }: { csrf?: string | null; owner?: string | null }) {
  const queryClient = useQueryClient()
  const { notifyError, notifySuccess } = useNotifications()
  const query = useQuery({ queryKey: ['voice-settings'], queryFn: getVoiceSettings })
  const save = useMutation({
    mutationFn: (preferences: VoicePreferences) => saveVoiceSettings(preferences, csrf ?? ''),
    onMutate: () => queryClient.cancelQueries({ queryKey: ['voice-settings'] }),
    onSuccess: (next) => { queryClient.setQueryData(['voice-settings'], next); notifySuccess('Speech settings saved.') },
    onError: (error) => notifyError(error instanceof ApiError ? error.message : 'Could not save speech settings.'),
  })
  const settings = query.data
  const disabled = !csrf || save.isPending
  function update(change: Partial<VoicePreferences>) {
    if (!settings) return
    const { cloud_fallback, personalized_vocabulary, saved_terms } = settings
    save.mutate({ cloud_fallback, personalized_vocabulary, saved_terms, ...change })
  }

  if (query.isError) {
    return (
      <div className="space-y-2">
        <p className="text-sm text-on-surface-variant">Could not load speech settings.</p>
        <Button variant="secondary" size="sm" disabled={query.isFetching} onClick={() => void query.refetch()}>Retry loading speech settings</Button>
      </div>
    )
  }
  if (!settings) return <div className="skeleton-shimmer h-28 rounded-card" aria-busy="true" />
  return (
    <>
      {settings.cloud_fallback_available ? (
        <Switch label="Use backup cloud speech" checked={settings.cloud_fallback} disabled={disabled}
          description="If the ElevenLabs credits run out, Gust uses Scribe v2 through OpenRouter, which is billed separately."
          onChange={(cloud_fallback) => update({ cloud_fallback })} />
      ) : null}
      <Vocabulary settings={settings} disabled={disabled} onSave={update} />
      {owner ? <DeviceSpeech owner={owner} enabled={settings.local_speech_enabled} hints={settings.hints} /> : null}
      <SpeechNotices />
    </>
  )
}
