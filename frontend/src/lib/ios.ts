import { registerPlugin, type PluginListenerHandle } from '@capacitor/core'

import { getAppConfig } from './config'

export const iosBuild = import.meta.env.MODE === 'ios'

export type NativeDraft = {
  id: string
  recordedAt: string
  kind: 'voice' | 'text'
  state: 'interrupted' | 'saved' | 'review'
  captureId?: string
}
type NativeResponse = { status: number; body: string; requestId?: string }
type PushState = { allowed: boolean; token?: string; error?: string; environment: "development" | "production" }

export const gustNative = registerPlugin<{
  request(options: { path: string; method: string; body?: string; localPort?: number }): Promise<NativeResponse>
  record(options: { timezone?: string }): Promise<{ recording: boolean; denied?: boolean }>
  stop(): Promise<NativeDraft>
  interrupt(): Promise<void>
  recordingState(): Promise<{ recording: boolean; seconds: number }>
  drafts(): Promise<{ drafts: NativeDraft[]; storageBytes?: number }>
  saveText(options: { text: string; timezone?: string }): Promise<NativeDraft>
  useDraft(options: { id: string }): Promise<NativeDraft>
  upload(options: { id: string; retryFailed?: boolean }): Promise<NativeResponse>
  discard(options: { id: string }): Promise<void>
  shareDraft(options: { id: string }): Promise<void>
  play(options: { id: string }): Promise<void>
  unlock(options: { localPort?: number }): Promise<unknown>
  openSettings(): Promise<void>
  enablePush(): Promise<{ allowed: boolean }>
  takePushTask(): Promise<{ taskId?: string; openReview?: boolean }>
  pushState(): Promise<PushState>
  haptic(options: { style: 'success' | 'error' | 'warning' | 'light' }): Promise<void>
  addListener(event: 'interrupted' | 'level' | 'pushChanged', listener: (event: { level?: number; seconds?: number; saveError?: boolean }) => void): Promise<PluginListenerHandle>
}>('GustNative')

export function nativeLocalPort() {
  const config = getAppConfig()
  return config.devMode ? Number(new URL(config.apiBaseUrl).port || '8000') : undefined
}
