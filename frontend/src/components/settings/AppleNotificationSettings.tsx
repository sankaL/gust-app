import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Bell } from 'lucide-react'

import { ApiError, getAppleSettings, saveAppleSettings, sendAppleTest, type AppleSettings } from '../../lib/api'
import { gustNative } from '../../lib/ios'
import { Button } from '../Button'
import { useNotifications } from '../Notifications'
import { Switch } from '../ui/controls'
import { SettingsCard } from './SettingsCard'

type ApplePatch = Partial<AppleSettings> & { token?: string; environment?: string }
type NativePushState = Awaited<ReturnType<typeof gustNative.pushState>>

function samePushState(a?: NativePushState, b?: NativePushState): boolean {
  return Boolean(
    a && b && a.allowed === b.allowed && a.token === b.token && a.environment === b.environment && a.error === b.error
  )
}

export function AppleNotificationSettings({ csrf, time, onTime }: {
  csrf?: string | null
  time: string
  onTime: (time: string) => void
}) {
  const client = useQueryClient()
  const { notifyError, notifySuccess } = useNotifications()
  const query = useQuery({ queryKey: ['apple-settings'], queryFn: getAppleSettings })
  const [native, setNative] = useState<NativePushState>()
  const [requested, setRequested] = useState(false)
  const [enabling, setEnabling] = useState(false)
  const syncedToken = useRef<string | null>(null)
  const failedToken = useRef<string | null>(null)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  const save = useMutation({
    mutationFn: (patch: ApplePatch) => saveAppleSettings(patch, csrf ?? ''),
    onMutate: async () => { await client.cancelQueries({ queryKey: ['apple-settings'] }) },
    onSuccess: (next, variables) => {
      if (variables.token) failedToken.current = null
      client.setQueryData(['apple-settings'], next)
    },
    onError: (error, variables) => {
      if (variables.token) {
        syncedToken.current = null
        failedToken.current = variables.token
      }
      notifyError(error instanceof ApiError ? error.message : 'Could not save Apple notification settings.')
    },
  })
  const { mutate: saveSettings } = save
  const test = useMutation({
    mutationFn: () => sendAppleTest(csrf ?? ''),
    onSuccess: () => notifySuccess('Test alert sent to Apple.'),
    onError: (error) => notifyError(error instanceof ApiError ? error.message : 'The test alert could not be sent.'),
  })
  useEffect(() => {
    let alive = true
    const sync = () => {
      if (document.visibilityState === 'hidden') return
      void gustNative.pushState().then((state) => {
        if (!alive) return
        setNative((previous) => (samePushState(previous, state) ? previous : state))
      }).catch(() => { if (alive) notifyError('Could not read iPhone notification permissions.') })
    }
    const subscription = gustNative.addListener('pushChanged', sync)
    void subscription.catch(() => { if (alive) notifyError('Could not watch iPhone notification settings.') })
    document.addEventListener('visibilitychange', sync)
    sync()
    return () => {
      alive = false
      document.removeEventListener('visibilitychange', sync)
      void subscription.then((handle) => handle.remove()).catch(() => undefined)
    }
  }, [notifyError])
  useEffect(() => {
    if (!csrf || !native?.allowed || !native.token || !query.data?.available ||
        (!requested && !query.data.connected) ||
        syncedToken.current === native.token || failedToken.current === native.token) return
    syncedToken.current = native.token
    saveSettings({
      token: native.token, environment: native.environment,
      ...(query.data.connected ? {} : { task_alerts: true }),
    })
  }, [csrf, native, query.data, requested, saveSettings])
  async function enable() {
    if (enabling) return
    setEnabling(true)
    setRequested(true)
    syncedToken.current = null
    failedToken.current = null
    try {
      const { allowed } = await gustNative.enablePush()
      if (!mounted.current) return
      if (!allowed) notifyError('Enable Gust notifications in iPhone Settings.')
      const next = await gustNative.pushState()
      if (mounted.current) setNative((previous) => (samePushState(previous, next) ? previous : next))
    } catch {
      if (mounted.current) notifyError('Could not request Apple notifications.')
    } finally {
      if (mounted.current) setEnabling(false)
    }
  }
  const connected = Boolean(query.data?.connected && native?.allowed)
  const controlsEnabled = Boolean(csrf && connected && !save.isPending)
  return <SettingsCard icon={Bell} title="iPhone notifications">
    {query.isError ? (
      <div className="space-y-2">
        <p className="text-sm text-on-surface-variant">Could not load Apple notification settings.</p>
        <Button variant="secondary" disabled={query.isFetching} onClick={() => void query.refetch()}>Retry loading notifications</Button>
      </div>
    ) : null}
    {query.data && !query.data.available ? <p className="text-sm">Apple push is unavailable on this server.</p> : null}
    {query.data?.available && !connected ? (
      <Button variant="secondary" disabled={!csrf || enabling || save.isPending} onClick={() => void enable()}>Connect this iPhone</Button>
    ) : null}
    {native?.error ? <p role="alert" className="text-sm">{native.error}</p> : null}
    {native && !native.allowed ? (
      <Button variant="ghost" onClick={() => void gustNative.openSettings().catch(() => notifyError('Could not open iPhone Settings.'))}>Open iPhone Settings</Button>
    ) : null}
    {query.data?.connected ? <>
      <Switch label="Task reminders" checked={query.data.task_alerts} disabled={!controlsEnabled}
        onChange={(task_alerts) => save.mutate({ task_alerts })} />
      <Switch label="Daily brief" checked={query.data.daily_alerts} disabled={!controlsEnabled}
        onChange={(daily_alerts) => save.mutate({ daily_alerts })} />
      <Switch label="Weekly summary" checked={query.data.weekly_alerts} disabled={!controlsEnabled}
        onChange={(weekly_alerts) => save.mutate({ weekly_alerts })} />
      <Switch label="Show task titles on the Lock Screen" checked={query.data.show_task_title} disabled={!controlsEnabled}
        onChange={(show_task_title) => save.mutate({ show_task_title })} />
      <label className="flex min-h-[3.25rem] items-center justify-between gap-4 rounded-card bg-surface-container-high px-4 py-2.5 font-body text-sm font-medium text-on-surface ring-1 ring-inset ring-outline/50">
        <span>Date-only reminder time</span>
        <input type="time" value={time.slice(0, 5)} disabled={!controlsEnabled}
          className="rounded-lg bg-surface-container-highest px-2.5 py-1 text-right font-body text-sm text-on-surface outline-none ring-1 ring-inset ring-outline/50 focus:ring-2 focus:ring-primary/60 disabled:opacity-55"
          onChange={(event) => { if (event.target.value) onTime(event.target.value) }} />
      </label>
      <Button variant="secondary" disabled={!controlsEnabled || test.isPending} onClick={() => test.mutate()}>Send test alert</Button>
    </> : null}
  </SettingsCard>
}
