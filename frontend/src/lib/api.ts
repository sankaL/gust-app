import { getAppConfig } from './config'
import { gustNative, iosBuild, nativeLocalPort } from './ios'

export type SessionStatus = {
  signed_in: boolean
  user: {
    id: string
    email: string
    display_name: string | null
  } | null
  timezone: string | null
  inbox_group_id: string | null
  csrf_token: string | null
}

export type CaptureReviewResponse = {
  capture_id: string
  status: string
  transcript_text: string
  extracted_tasks: ExtractedTask[]
}

export type SubmitCaptureResponse = {
  capture_id: string
  status: string
  tasks_created_count: number
  tasks_flagged_for_review_count: number
  tasks_skipped_count: number
  zero_actionable: boolean
  skipped_items: Array<{
    code: string
    message: string
    title: string | null
  }>
}

export type GroupSummary = {
  id: string
  name: string
  description: string | null
  is_system: boolean
  system_key: string | null
  open_task_count: number
  completed_task_count: number
}

export type TaskGroupRef = {
  id: string
  name: string
  is_system: boolean
}

export type TaskRecurrence = {
  frequency: 'daily' | 'weekly' | 'monthly' | 'yearly'
  weekday: number | null
  day_of_month: number | null
  month: number | null
}

export type TaskSubtask = {
  id: string
  title: string
  is_completed: boolean
  completed_at: string | null
}

export type TaskSummary = {
  id: string
  title: string
  description: string | null
  series_id: string | null
  recurrence_frequency: 'daily' | 'weekly' | 'monthly' | 'yearly' | null
  status: 'open' | 'completed'
  needs_review: boolean
  due_date: string | null
  reminder_at: string | null
  reminder_date?: string | null
  due_bucket: 'overdue' | 'due_soon' | 'no_date'
  group: TaskGroupRef
  completed_at: string | null
  deleted_at: string | null
  created_at: string
  updated_at: string
  subtask_count: number
}

export type TaskDetail = TaskSummary & {
  recurrence: TaskRecurrence | null
  subtasks: TaskSubtask[]
}

export type TaskDeleteScope = 'occurrence' | 'series'

export type ExtractedTask = {
  id: string
  capture_id: string
  title: string
  description: string | null
  group_id: string
  group_name: string | null
  due_date: string | null
  reminder_at: string | null
  reminder_date?: string | null
  recurrence_frequency: string | null
  recurrence_weekday: number | null
  recurrence_day_of_month: number | null
  recurrence_month: number | null
  top_confidence: number
  needs_review: boolean
  status: 'pending' | 'approved' | 'discarded'
  subtask_titles: string[]
  created_at: string
  updated_at: string
}

type ApiErrorPayload = {
  request_id?: string
  error?: {
    code?: string
    message?: string
  }
}

export class ApiError extends Error {
  code: string
  status: number
  requestId: string | null

  constructor(message: string, code: string, status: number, requestId: string | null = null) {
    super(message)
    this.name = 'ApiError'
    this.code = code
    this.status = status
    this.requestId = requestId
  }
}

async function apiRequest<T>(
  path: string,
  init: RequestInit = {},
  csrfToken?: string | null
): Promise<T> {
  if (iosBuild) {
    if (init.body !== undefined && typeof init.body !== 'string') {
      throw new ApiError('Use the iPhone recorder for audio uploads.', 'native_request_invalid', 422)
    }
    return parseNativeResponse<T>(await gustNative.request({
      path, method: init.method ?? 'GET', body: init.body, localPort: nativeLocalPort(),
    }))
  }
  const config = getAppConfig()
  const headers = new Headers(init.headers)

  if (csrfToken) {
    headers.set('X-CSRF-Token', csrfToken)
  }

  if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }

  const url = buildApiUrl(config.apiBaseUrl, path)
  // fallow-ignore-next-line security-sink
  const response = await fetch(url, {
    ...init,
    headers,
    credentials: 'include'
  })

  const isJson = response.headers.get('content-type')?.includes('application/json') ?? false
  const payload = isJson ? ((await response.json()) as T | ApiErrorPayload) : null

  if (!response.ok) {
    const errorPayload = payload as ApiErrorPayload | null
    const requestId =
      (typeof errorPayload?.request_id === 'string' ? errorPayload.request_id : null) ??
      response.headers.get('X-Request-ID')
    throw new ApiError(
      errorPayload?.error?.message ?? 'Request failed.',
      errorPayload?.error?.code ?? 'request_failed',
      response.status,
      requestId
    )
  }

  return payload as T
}

function parseNativeResponse<T>(response: { status: number; body: string; requestId?: string }): T {
  let payload: T | ApiErrorPayload | null = null
  if (response.body) {
    try {
      payload = JSON.parse(response.body) as T | ApiErrorPayload
    } catch {
      throw new ApiError('Gust received an unreadable response.', 'native_response_invalid', response.status, response.requestId)
    }
  }
  if (response.status < 200 || response.status >= 300) {
    const error = payload as ApiErrorPayload | null
    throw new ApiError(error?.error?.message ?? 'Request failed.', error?.error?.code ?? 'request_failed',
      response.status, error?.request_id ?? response.requestId)
  }
  return payload as T
}

export async function uploadNativeCapture(id: string, retryFailed = false): Promise<CaptureReviewResponse> {
  return parseNativeResponse<CaptureReviewResponse>(await gustNative.upload({ id, retryFailed }))
}

function buildApiUrl(apiBaseUrl: string, path: string): string {
  if (!path.startsWith('/') || path.startsWith('//')) {
    throw new Error('API request paths must be root-relative.')
  }

  const baseUrl = new URL(apiBaseUrl)
  const requestUrl = new URL(path, baseUrl)
  if (requestUrl.origin !== baseUrl.origin) {
    throw new Error('API request URL escaped the configured API origin.')
  }
  return requestUrl.toString()
}

export function signInWithPassword(email: string, password: string): Promise<SessionStatus> {
  return apiRequest<SessionStatus>('/auth/session/login', {
    method: 'POST',
    body: JSON.stringify({ email, password })
  })
}

export function getSessionStatus(): Promise<SessionStatus> {
  return apiRequest<SessionStatus>('/auth/session')
}

export function updateSessionTimezone(
  timezone: string,
  csrfToken: string,
  signal?: AbortSignal
): Promise<SessionStatus> {
  return apiRequest<SessionStatus>(
    '/auth/session/timezone',
    {
      method: 'PUT',
      body: JSON.stringify({ timezone }),
      signal
    },
    csrfToken
  )
}

export function signInWithLocalDevAccount(): Promise<SessionStatus> {
  return apiRequest<SessionStatus>('/auth/session/dev-login', { method: 'POST' })
}

export function logoutSession(csrfToken: string): Promise<{ signed_out: boolean }> {
  return apiRequest<{ signed_out: boolean }>(
    '/auth/session/logout',
    { method: 'POST' },
    csrfToken
  )
}

export function createTextCapture(
  text: string,
  csrfToken: string
): Promise<CaptureReviewResponse> {
  return apiRequest<CaptureReviewResponse>(
    '/captures/text',
    {
      method: 'POST',
      body: JSON.stringify({ text })
    },
    csrfToken
  )
}

export function createVoiceCapture(
  blob: Blob,
  filename: string,
  csrfToken: string
): Promise<CaptureReviewResponse> {
  const formData = new FormData()
  formData.append('audio', blob, filename)

  return apiRequest<CaptureReviewResponse>(
    '/captures/voice',
    {
      method: 'POST',
      body: formData
    },
    csrfToken
  )
}

export function listGroups(): Promise<GroupSummary[]> {
  return apiRequest<GroupSummary[]>('/groups')
}

export function createGroup(
  payload: { name: string; description: string | null },
  csrfToken: string
): Promise<GroupSummary> {
  return apiRequest<GroupSummary>(
    '/groups',
    {
      method: 'POST',
      body: JSON.stringify(payload)
    },
    csrfToken
  )
}

export function updateGroup(
  groupId: string,
  payload: { name?: string; description?: string | null },
  csrfToken: string
): Promise<GroupSummary> {
  return apiRequest<GroupSummary>(
    `/groups/${groupId}`,
    {
      method: 'PATCH',
      body: JSON.stringify(payload)
    },
    csrfToken
  )
}

export function deleteGroup(
  groupId: string,
  destinationGroupId: string,
  csrfToken: string
): Promise<{ deleted: boolean }> {
  return apiRequest<{ deleted: boolean }>(
    `/groups/${groupId}`,
    {
      method: 'DELETE',
      body: JSON.stringify({ destination_group_id: destinationGroupId })
    },
    csrfToken
  )
}

export type PaginatedTasksResponse = {
  items: TaskSummary[]
  has_more: boolean
  next_cursor: string | null
}

export function listTasks(
  groupId: string,
  statusValue: 'open' | 'completed' = 'open',
  cursor: string | null = null,
  limit: number = 50,
  completedStart: string | null = null,
  completedEnd: string | null = null,
  searchQuery: string | null = null
): Promise<PaginatedTasksResponse> {
  const params = new URLSearchParams({
    group_id: groupId,
    status: statusValue,
    limit: limit.toString()
  })
  if (cursor) {
    params.set('cursor', cursor)
  }
  if (completedStart) {
    params.set('completed_start', completedStart)
  }
  if (completedEnd) {
    params.set('completed_end', completedEnd)
  }
  if (searchQuery?.trim()) {
    params.set('q', searchQuery.trim())
  }
  return apiRequest<PaginatedTasksResponse>(`/tasks?${params.toString()}`)
}

export function listAllTasks(
  statusValue: 'open' | 'completed' = 'open',
  cursor: string | null = null,
  limit: number = 50,
  completedStart: string | null = null,
  completedEnd: string | null = null,
  searchQuery: string | null = null
): Promise<PaginatedTasksResponse> {
  const params = new URLSearchParams({
    status: statusValue,
    limit: limit.toString()
  })
  if (cursor) {
    params.set('cursor', cursor)
  }
  if (completedStart) {
    params.set('completed_start', completedStart)
  }
  if (completedEnd) {
    params.set('completed_end', completedEnd)
  }
  if (searchQuery?.trim()) {
    params.set('q', searchQuery.trim())
  }
  return apiRequest<PaginatedTasksResponse>(`/tasks?${params.toString()}`)
}

export function getTaskDetail(taskId: string): Promise<TaskDetail> {
  return apiRequest<TaskDetail>(`/tasks/${taskId}`)
}

export function updateTask(
  taskId: string,
  payload: {
    title: string
    description: string | null
    group_id: string
    due_date: string | null
    reminder_at: string | null
    reminder_date?: string | null
    recurrence: TaskRecurrence | null
  },
  csrfToken: string
): Promise<TaskDetail> {
  return apiRequest<TaskDetail>(
    `/tasks/${taskId}`,
    {
      method: 'PATCH',
      body: JSON.stringify(payload)
    },
    csrfToken
  )
}

export function createTask(
  payload: {
    title: string
    description: string | null
    group_id: string
    due_date: string | null
    reminder_at: string | null
    reminder_date?: string | null
    recurrence: TaskRecurrence | null
  },
  csrfToken: string
): Promise<TaskDetail> {
  return apiRequest<TaskDetail>(
    '/tasks',
    {
      method: 'POST',
      body: JSON.stringify(payload)
    },
    csrfToken
  )
}

export function completeTask(taskId: string, csrfToken: string): Promise<TaskDetail> {
  return apiRequest<TaskDetail>(
    `/tasks/${taskId}/complete`,
    { method: 'POST' },
    csrfToken
  )
}

export function reopenTask(taskId: string, csrfToken: string): Promise<TaskDetail> {
  return apiRequest<TaskDetail>(
    `/tasks/${taskId}/reopen`,
    { method: 'POST' },
    csrfToken
  )
}

export function deleteTask(
  taskId: string,
  csrfToken: string,
  scope: TaskDeleteScope = 'occurrence'
): Promise<TaskDetail> {
  const params = new URLSearchParams({ scope })
  return apiRequest<TaskDetail>(
    `/tasks/${taskId}?${params.toString()}`,
    { method: 'DELETE' },
    csrfToken
  )
}

export function restoreTask(taskId: string, csrfToken: string): Promise<TaskDetail> {
  return apiRequest<TaskDetail>(
    `/tasks/${taskId}/restore`,
    { method: 'POST' },
    csrfToken
  )
}

export function createSubtask(
  taskId: string,
  title: string,
  csrfToken: string
): Promise<TaskSubtask> {
  return apiRequest<TaskSubtask>(
    `/tasks/${taskId}/subtasks`,
    {
      method: 'POST',
      body: JSON.stringify({ title })
    },
    csrfToken
  )
}

export function updateSubtask(
  taskId: string,
  subtaskId: string,
  payload: { title?: string; is_completed?: boolean },
  csrfToken: string
): Promise<TaskSubtask> {
  return apiRequest<TaskSubtask>(
    `/tasks/${taskId}/subtasks/${subtaskId}`,
    {
      method: 'PATCH',
      body: JSON.stringify(payload)
    },
    csrfToken
  )
}

export function deleteSubtask(
  taskId: string,
  subtaskId: string,
  csrfToken: string
): Promise<{ deleted: boolean }> {
  return apiRequest<{ deleted: boolean }>(
    `/tasks/${taskId}/subtasks/${subtaskId}`,
    { method: 'DELETE' },
    csrfToken
  )
}

export function reExtractNativeCapture(captureId: string, transcript: string, csrf: string): Promise<ExtractedTask[]> {
  return apiRequest(`/captures/${captureId}/re-extract`, {
    method: 'POST', body: JSON.stringify({ transcript_text: transcript }),
  }, csrf)
}

export function listExtractedTasks(captureId: string): Promise<ExtractedTask[]> {
  return apiRequest<ExtractedTask[]>(`/captures/${captureId}/extracted-tasks`)
}

export function listPendingTasks(): Promise<ExtractedTask[]> {
  return apiRequest<ExtractedTask[]>('/captures/pending-tasks')
}

export function approveExtractedTask(
  captureId: string,
  taskId: string,
  csrfToken: string
): Promise<TaskDetail> {
  return apiRequest<TaskDetail>(
    `/captures/${captureId}/extracted-tasks/${taskId}/approve`,
    { method: 'POST' },
    csrfToken
  )
}

export function discardExtractedTask(
  captureId: string,
  taskId: string,
  csrfToken: string
): Promise<{ success: boolean }> {
  return apiRequest<{ success: boolean }>(
    `/captures/${captureId}/extracted-tasks/${taskId}/discard`,
    { method: 'POST' },
    csrfToken
  )
}

export function approveAllExtractedTasks(
  captureId: string,
  csrfToken: string
): Promise<{ approved_count: number }> {
  return apiRequest<{ approved_count: number }>(
    `/captures/${captureId}/extracted-tasks/approve-all`,
    { method: 'POST' },
    csrfToken
  )
}

export function discardAllExtractedTasks(
  captureId: string,
  csrfToken: string
): Promise<{ discarded_count: number }> {
  return apiRequest<{ discarded_count: number }>(
    `/captures/${captureId}/extracted-tasks/discard-all`,
    { method: 'POST' },
    csrfToken
  )
}

export function completeCapture(
  captureId: string,
  csrfToken: string
): Promise<{ status: string }> {
  return apiRequest<{ status: string }>(
    `/captures/${captureId}/complete`,
    { method: 'POST' },
    csrfToken
  )
}

export type ExtractedTaskUpdates = {
  title?: string
  description?: string | null
  group_id?: string
  due_date?: string | null
  reminder_at?: string | null
  reminder_date?: string | null
  recurrence_frequency?: string | null
  recurrence_weekday?: number | null
  recurrence_day_of_month?: number | null
  recurrence_month?: number | null
  subtask_titles?: string[] | null
}

export function updateExtractedTask(
  captureId: string,
  taskId: string,
  updates: ExtractedTaskUpdates,
  csrfToken: string
): Promise<ExtractedTask> {
  return apiRequest<ExtractedTask>(
    `/captures/${captureId}/extracted-tasks/${taskId}`,
    {
      method: 'PATCH',
      body: JSON.stringify(updates)
    },
    csrfToken
  )
}

export type NotificationSettings = {
  email_daily_enabled: boolean
  email_weekly_enabled: boolean
  pushover_enabled: boolean
  pushover_task_reminders_enabled: boolean
  pushover_daily_digest_enabled: boolean
  pushover_weekly_digest_enabled: boolean
  date_only_reminder_time: string
  timezone: string
  pushover_connected: boolean
  pushover_user_key_hint: string | null
  pushover_connection_error_code: string | null
  pushover_available: boolean
}

export function getNotificationSettings(): Promise<NotificationSettings> {
  return apiRequest<NotificationSettings>('/settings/notifications')
}

export function updateNotificationSettings(
  payload: Partial<Pick<NotificationSettings, 'email_daily_enabled' | 'email_weekly_enabled' | 'pushover_enabled' | 'pushover_task_reminders_enabled' | 'pushover_daily_digest_enabled' | 'pushover_weekly_digest_enabled' | 'date_only_reminder_time'>>,
  csrfToken: string
): Promise<NotificationSettings> {
  return apiRequest<NotificationSettings>('/settings/notifications', { method: 'PATCH', body: JSON.stringify(payload) }, csrfToken)
}

export function connectPushover(csrfToken: string, returnPath: '/settings' | '/desktop/settings'): Promise<{ subscription_url: string }> {
  return apiRequest<{ subscription_url: string }>(`/settings/notifications/pushover/connect?return_path=${encodeURIComponent(returnPath)}`, { method: 'POST' }, csrfToken)
}

export function savePushoverKey(userKey: string, csrfToken: string): Promise<NotificationSettings> {
  return apiRequest<NotificationSettings>('/settings/notifications/pushover/key', { method: 'PUT', body: JSON.stringify({ user_key: userKey }) }, csrfToken)
}

export function testPushover(csrfToken: string): Promise<void> {
  return apiRequest<void>('/settings/notifications/pushover/test', { method: 'POST' }, csrfToken)
}

export function disconnectPushover(csrfToken: string): Promise<NotificationSettings> {
  return apiRequest<NotificationSettings>('/settings/notifications/pushover', { method: 'DELETE' }, csrfToken)
}

export type AgentAccessLevel = 'read' | 'read_write'

export type AgentToken = {
  id: string
  name: string
  token_prefix: string
  access_level: AgentAccessLevel
  created_at: string
  expires_at: string
  last_used_at: string | null
}

export type AgentAccess = {
  available: boolean
  enabled: boolean
  endpoint_url: string | null
  max_active_tokens: number
  expiry_day_choices: number[]
  tokens: AgentToken[]
}

export type CreatedAgentToken = {
  token: AgentToken
  // Shown once. Keep it in component state only; never persist it in the browser.
  secret: string
}

export type AgentActivityItem = {
  id: string
  tool_name: string
  outcome: 'ok' | 'error' | 'denied'
  error_code: string | null
  target_type: 'task' | 'subtask' | 'group' | null
  target_id: string | null
  target_label: string | null
  target_count: number
  token_name: string | null
  created_at: string
}

export function getAgentAccess(): Promise<AgentAccess> {
  return apiRequest<AgentAccess>('/settings/agent-access')
}

export function updateAgentAccess(enabled: boolean, csrfToken: string): Promise<AgentAccess> {
  return apiRequest<AgentAccess>('/settings/agent-access', { method: 'PUT', body: JSON.stringify({ enabled }) }, csrfToken)
}

export function createAgentToken(
  payload: { name: string; access_level: AgentAccessLevel; expires_in_days: number },
  csrfToken: string
): Promise<CreatedAgentToken> {
  return apiRequest<CreatedAgentToken>('/settings/agent-access/tokens', { method: 'POST', body: JSON.stringify(payload), cache: 'no-store' }, csrfToken)
}

export function revokeAgentToken(tokenId: string, csrfToken: string): Promise<void> {
  return apiRequest<void>(`/settings/agent-access/tokens/${encodeURIComponent(tokenId)}`, { method: 'DELETE' }, csrfToken)
}

export function getAgentActivity(): Promise<{ items: AgentActivityItem[] }> {
  return apiRequest<{ items: AgentActivityItem[] }>('/settings/agent-access/activity')
}

export type AISelection = {
  dictation: string
  extraction: string
  categorization: string
  email_summary: string
}
export type AISettings = AISelection & { options: Record<keyof AISelection, string[]> }

export function getAISettings(): Promise<AISettings> {
  return apiRequest('/settings/ai')
}

export function saveAISettings(selection: AISelection, csrf: string): Promise<AISettings> {
  return apiRequest('/settings/ai', { method: 'PUT', body: JSON.stringify(selection) }, csrf)
}

export type AppleSettings = {
  available: boolean
  connected: boolean
  task_alerts: boolean
  daily_alerts: boolean
  weekly_alerts: boolean
  show_task_title: boolean
}

export function getAppleSettings(): Promise<AppleSettings> {
  return apiRequest('/settings/apple-push')
}

export function saveAppleSettings(selection: Partial<AppleSettings> & { token?: string; environment?: string }, csrf: string): Promise<AppleSettings> {
  return apiRequest('/settings/apple-push', { method: 'PUT', body: JSON.stringify(selection) }, csrf)
}

export function sendAppleTest(csrf: string): Promise<void> {
  return apiRequest('/settings/apple-push/test', { method: 'POST' }, csrf)
}
