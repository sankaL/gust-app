import { registerPlugin, type PluginListenerHandle } from '@capacitor/core'

import { getAppConfig } from './config'
import type { DeviceVoice, LocalEngine, SpeechEngine } from './speech/engines'

export const iosBuild = import.meta.env.MODE === 'ios'

export type NativeDraft = {
  id: string
  recordedAt: string
  kind: 'voice' | 'text'
  state: 'interrupted' | 'saved' | 'review'
  captureId?: string
  /** Chosen when the recording started. Only voice drafts have one. */
  engine?: SpeechEngine
  transcript?: string
  /** True once a request for this draft may have reached the server. */
  uploadStarted?: boolean
}
type NativeEvent = { level?: number; seconds?: number; saveError?: boolean; engine?: LocalEngine; percent?: number }
export type NativeResponse = { status: number; body: string; requestId?: string }
export type NativeBootstrapPeek = {
  hasSession: boolean
  snapshot?: string
  live?: NativeResponse
}
type PushState = { allowed: boolean; token?: string; error?: string; environment: "development" | "production" }

export const gustNative = registerPlugin<{
  request(options: { path: string; method: string; body?: string; localPort?: number }): Promise<NativeResponse>
  bootstrap(options: { localPort?: number }): Promise<NativeBootstrapPeek>
  awaitBootstrap(options: { localPort?: number }): Promise<NativeResponse>
  saveSnapshot(options: { body: string }): Promise<void>
  setTheme(options: { preference: 'light' | 'dark' | 'system' }): Promise<void>
  record(options: { timezone?: string }): Promise<{ recording: boolean; denied?: boolean }>
  stop(): Promise<NativeDraft>
  interrupt(): Promise<void>
  recordingState(): Promise<{ recording: boolean; seconds: number }>
  drafts(options?: { includeBytes?: boolean }): Promise<{ drafts: NativeDraft[]; storageBytes?: number }>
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
  voiceState(): Promise<DeviceVoice>
  setVoiceConfig(options: { engine?: SpeechEngine; offlineFallback?: LocalEngine | 'none'; hints?: string[] }): Promise<DeviceVoice>
  downloadVoice(options: { engine: LocalEngine }): Promise<DeviceVoice>
  cancelVoiceDownload(): Promise<void>
  removeVoice(): Promise<DeviceVoice>
  transcribe(options: { id: string; engine?: LocalEngine }): Promise<NativeDraft>
  switchToCloud(options: { id: string }): Promise<NativeDraft>
  addListener(event: 'interrupted' | 'level' | 'pushChanged' | 'voiceDownload', listener: (event: NativeEvent) => void): Promise<PluginListenerHandle>
}>('GustNative')

export function nativeLocalPort() {
  const config = getAppConfig()
  return config.devMode ? Number(new URL(config.apiBaseUrl).port || '8000') : undefined
}
