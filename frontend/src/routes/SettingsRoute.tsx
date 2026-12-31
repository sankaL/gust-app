import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, Mail, Palette } from 'lucide-react'

import { ScreenHeader } from '../components/AppShellView'
import { Button } from '../components/Button'
import { useNotifications } from '../components/Notifications'
import { ThemeSelector } from '../components/shell/AccountSheet'
import { AIAndVoiceSettings } from '../components/settings/AIAndVoiceSettings'
import { AgentAccessSection } from '../components/settings/AgentAccessSection'
import { AppleNotificationSettings } from '../components/settings/AppleNotificationSettings'
import { SettingsCard } from '../components/settings/SettingsCard'
import { InlineNotice, Switch } from '../components/ui/controls'
import {
  getNotificationSettings,
  getSessionStatus,
  updateNotificationSettings,
  type NotificationSettings,
} from '../lib/api'
import { iosBuild } from '../lib/ios'

function Toggle({ label, checked, disabled, onChange }: { label: string; checked: boolean; disabled?: boolean; onChange: (checked: boolean) => void }) {
  return <Switch label={label} checked={checked} disabled={disabled} onChange={onChange} />
}

export function SettingsRoute() {
  const queryClient = useQueryClient()
  const { notifyError, notifySuccess } = useNotifications()
  const settingsQuery = useQuery({
    queryKey: ['notification-settings'],
    queryFn: getNotificationSettings,
  })
  const { data: settings, refetch: refetchSettings } = settingsQuery
  const sessionQuery = useQuery({ queryKey: ['session-status'], queryFn: getSessionStatus, retry: false })
  const csrfToken = sessionQuery.data?.csrf_token

  const save = useMutation({
    mutationFn: (payload: Partial<NotificationSettings>) => updateNotificationSettings(payload, csrfToken ?? ''),
    onSuccess: (next) => { queryClient.setQueryData(['notification-settings'], next); notifySuccess('Notification settings saved.') },
    onError: () => notifyError('Could not save notification settings.'),
  })

  const update = (payload: Partial<NotificationSettings>) => save.mutate(payload)

  if (!settings) {
    if (settingsQuery.isError) {
      return (
        <section className="py-8">
          <InlineNotice
            tone="warning"
            role="alert"
            action={
              <Button variant="primary" size="sm" onClick={() => void refetchSettings()} disabled={settingsQuery.isFetching}>
                {settingsQuery.isFetching ? 'Retrying…' : 'Try again'}
              </Button>
            }
          >
            Could not refresh notification settings. Gust cannot confirm your current schedule settings yet.
          </InlineNotice>
        </section>
      )
    }
    return (
      <section className="space-y-4 py-8" aria-busy="true">
        <p className="sr-only">Loading settings…</p>
        <div className="skeleton-shimmer h-10 w-40 rounded-pill" />
        <div className="skeleton-shimmer h-36 rounded-[1.4rem]" />
        <div className="skeleton-shimmer h-48 rounded-[1.4rem]" />
      </section>
    )
  }

  return (
    <section className="mx-auto max-w-2xl space-y-4 pb-8">
      {settingsQuery.isError ? (
        <InlineNotice
          tone="warning"
          role="alert"
          action={
            <Button variant="primary" size="sm" onClick={() => void refetchSettings()} disabled={settingsQuery.isFetching}>
              {settingsQuery.isFetching ? 'Retrying…' : 'Try again'}
            </Button>
          }
        >
          Could not refresh notification settings. Some information may be out of date.
        </InlineNotice>
      ) : null}
      <ScreenHeader eyebrow="Account" title="Settings" showBell={false} />
      <h1 className="sr-only">Notification settings</h1>
      <p className="font-body text-sm leading-6 text-on-surface-variant">
        Digest schedules use Eastern time. Your date-only reminders use {settings.timezone}.
      </p>
      <SettingsCard icon={Palette} title="Appearance">
        <ThemeSelector />
      </SettingsCard>
      <SettingsCard icon={Mail} title="Email">
        <Toggle label="Daily brief email" checked={settings.email_daily_enabled} onChange={(email_daily_enabled) => update({ email_daily_enabled })} />
        <Toggle label="Weekly summary email" checked={settings.email_weekly_enabled} onChange={(email_weekly_enabled) => update({ email_weekly_enabled })} />
      </SettingsCard>
      {iosBuild ? (
        <AppleNotificationSettings
          csrf={csrfToken}
          time={settings.date_only_reminder_time}
          onTime={(date_only_reminder_time) => update({ date_only_reminder_time })}
        />
      ) : null}
      <AIAndVoiceSettings csrf={csrfToken} owner={sessionQuery.data?.user?.id} />
      <AgentAccessSection />
      <p className="flex items-center justify-center gap-2 text-center font-body text-xs text-on-surface-variant">
        <Check className="h-3.5 w-3.5 text-primary" />Changes save automatically.
      </p>
    </section>
  )
}
