import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Bell } from 'lucide-react'

import { getAppleSettings, saveAppleSettings, sendAppleTest, type AppleSettings } from '../../lib/api'
import { gustNative } from '../../lib/ios'
import { Button } from '../Button'
import { useNotifications } from '../Notifications'
import { Switch } from '../ui/controls'
import { SettingsCard } from './SettingsCard'

type ApplePatch = Partial<AppleSettings> & { token?: string; environment?: string }

export function AppleNotificationSettings({ csrf, time, onTime }: {
  csrf?: string | null
  time: string
  onTime: (time: string) => void
}) {
  const client = useQueryClient()
  const { notifyError, notifySuccess } = useNotifications()
  const query = useQuery({ queryKey: ['apple-settings'], queryFn: getAppleSettings })
  const [native, setNative] = useState<Awaited<ReturnType<typeof gustNative.pushState>>>()
  const [requested, setRequested] = useState(false)
  const usedToken = useRef<string | null>(null)
  const save = useMutation({
    mutationFn: (patch: ApplePatch) => saveAppleSettings(patch, csrf ?? ''),
    onSuccess: (next) => client.setQueryData(['apple-settings'], next),
    onError: (_error, variables) => {
      if (variables.token) usedToken.current = null
      notifyError('Could not save Apple notification settings.')
    },
  })
  const { mutate: saveSettings } = save
  const test = useMutation({
    mutationFn: () => sendAppleTest(csrf ?? ''),
    onSuccess: () => notifySuccess('Test alert sent to Apple.'),
    onError: () => notifyError('The test alert could not be sent.'),
  })
  useEffect(() => {
    let alive = true
    const sync = () => void gustNative.pushState().then((state) => {
      if (alive) setNative(state)
    }).catch(() => { if (alive) notifyError('Could not read iPhone notification permissions.') })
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
        (!requested && !query.data.connected) || usedToken.current === native.token) return
    usedToken.current = native.token
    saveSettings({
      token: native.token, environment: native.environment,
      ...(query.data.connected ? {} : { task_alerts: true }),
    })
  }, [csrf, native, query.data, requested, saveSettings])
  async function enable() {
    setRequested(true)
    usedToken.current = null
    try {
      const { allowed } = await gustNative.enablePush()
      if (!allowed) notifyError('Enable Gust notifications in iPhone Settings.')
      setNative(await gustNative.pushState())
    } catch {
      notifyError('Could not request Apple notifications.')
    }
  }
  const connected = Boolean(query.data?.connected && native?.allowed)
  const controlsEnabled = Boolean(connected && !save.isPending)
  return <SettingsCard icon={Bell} title="iPhone notifications">
    {query.isError ? <Button variant="secondary" onClick={() => void query.refetch()}>Retry loading notifications</Button> : null}
    {query.data && !query.data.available ? <p className="text-sm">Apple push is unavailable on this server.</p> : null}
    {query.data?.available && !connected ? (
      <Button variant="secondary" disabled={save.isPending} onClick={() => void enable()}>Connect this iPhone</Button>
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
      <label className="flex min-h-11 items-center justify-between text-sm">
        <span>Date-only reminder time</span>
        <input type="time" value={time.slice(0, 5)} disabled={!controlsEnabled}
          onChange={(event) => { if (event.target.value) onTime(event.target.value) }} />
      </label>
      <Button variant="secondary" disabled={!controlsEnabled || test.isPending} onClick={() => test.mutate()}>Send test alert</Button>
    </> : null}
  </SettingsCard>
}
