/** Words heard in this browser that the server has not accepted yet. */
export type WebVoiceDraft = {
  id: string
  text: string
  recordedAt: string
  timezone: string
  /** True once a request may have reached the server. The text is then fixed, so a retry is the same capture. */
  submitted: boolean
}

const draftsKey = (owner: string) => `gust_voice_drafts.${owner}`

export function readWebDrafts(owner: string | null | undefined): WebVoiceDraft[] {
  if (!owner) return []
  try {
    const stored: unknown = JSON.parse(window.localStorage.getItem(draftsKey(owner)) ?? '[]')
    return Array.isArray(stored) ? stored as WebVoiceDraft[] : []
  } catch {
    return []
  }
}

/** Always starts from what is stored, so a second tab's drafts are never dropped. */
function change(owner: string, update: (drafts: WebVoiceDraft[]) => WebVoiceDraft[]): WebVoiceDraft[] {
  const next = update(readWebDrafts(owner))
  if (next.length > 0) window.localStorage.setItem(draftsKey(owner), JSON.stringify(next))
  else window.localStorage.removeItem(draftsKey(owner))
  return next
}

export function saveWebDraft(owner: string, draft: WebVoiceDraft) {
  return change(owner, (drafts) => [...drafts.filter((item) => item.id !== draft.id), draft])
}

export function removeWebDraft(owner: string, id: string) {
  return change(owner, (drafts) => drafts.filter((item) => item.id !== id))
}
