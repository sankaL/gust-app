# PRD: Gust

**Version:** 2.3
**Last Updated:** 2026-12-17
**Domain:** gustapp.ca

## Product Summary

Gust is a personal, voice-first task manager designed for fast capture on mobile. The primary user action is:

1. Open the app
2. Tap the mic
3. Speak naturally
4. Review the transcript
5. Submit
6. Receive structured tasks in the correct group with dates, reminder metadata, and review flags where needed

The product is optimized for low-friction capture, not for deep project management.

## Goals

- Make voice capture the default way to add tasks on mobile.
- Turn messy spoken input into usable tasks without interrupting the user for clarification.
- Keep manual cleanup lightweight when AI confidence is low.
- Support a small but reliable task model: groups, subtasks, due dates, reminders, and simple recurrence.
- Ship as an installable mobile-first web app.

## Non-Goals

- Team collaboration or task sharing
- Nested subtasks
- Push notifications
- Full offline task creation and sync
- Rich note-taking or document storage
- Natural-language back-and-forth chat with the assistant inside Gust (a user's own external agent may connect through Agent Access instead)

## Target User

An individual user who thinks out loud, captures tasks on the go, and wants the app to organize the result with minimal keyboard use.

## Product Principles

- Voice first: every primary flow must work well on a phone without typing.
- Fail closed: invalid auth, missing config, or malformed AI output must not create silent corruption.
- Silent automation, visible review: the app should not interrupt capture, but it must clearly surface uncertain results afterward.
- Mobile ergonomics over density: large touch targets, short flows, minimal configuration.
- Honest system behavior: reminder timing, AI confidence, and failure states must be explicit.

## V1 Scope

### 0. Public Entry

The root route `/` is the public landing entry for Gust and is session-aware.

It must:

- explain Gust's voice-first value clearly
- offer a `Request access` CTA for private access onboarding
- offer a `Log in` CTA to the authenticated product
- send only successfully signed-in users straight to the authenticated app

The protected mobile app entry lives at `/tasks` (the Today agenda).
Successful login redirects land on `/tasks` on phones and `/desktop` on larger screens. Installed PWA launches start at `/`; signed-out or incognito users see the landing page, while signed-in users continue to the app.

### 1. Capture

Capture is always one tap away: the floating + button on every mobile screen opens a capture sheet (about three quarters of the screen) and starts recording immediately. `/capture` stays a deep link that opens the same sheet.
The sheet carries the whole flow: speak or type → processing → review of the newly extracted tasks → approve, edit, or discard. It can be swiped away while extraction runs; finished tasks then wait in Review.
Extracted tasks that have not been approved or discarded stay visible through the bell (with a count badge) and a banner on the task home, which open a Review sheet grouped by capture.

It supports two input modes:

- Voice capture via the active device microphone
- Manual text entry as a fallback

Voice is the primary mode. Text input is available but visually secondary.

### 2. Tasks

The Tasks screen shows open tasks grouped by user-defined groups.

The Tasks surface keeps the primary shell at `Capture` and `Tasks`.
Group management lives on a full-screen Tasks-adjacent route instead of a third primary tab.

Each task supports:

- Title
- Group
- Due date
- Optional reminder time
- `needs_review` state
- Completion
- Deletion
- Optional recurrence
- Optional subtasks

### 3. Group Management

Users can:

- Create groups
- Rename groups
- Edit group descriptions
- Delete non-system groups

Group descriptions exist to improve AI routing and are user-editable.
Group management is reached from the Tasks area and is not a primary navigation tab.

### 4. Authentication

Users sign in with an email address and password. Accounts are created by an administrator in Supabase Auth; there is no public sign-up and no in-app password reset (an administrator resets passwords). During private access, only explicitly allowlisted email addresses may create or restore a Gust session. All application data is scoped per user.
Authentication uses a dedicated `/login` screen with an email + password form and redirects signed-out access away from protected task/capture routes. A wrong email or password shows one generic "Email or password is incorrect." message that does not reveal whether the account exists; a correct password for a non-allowlisted email shows the sanitized access notice.
The authenticated shell includes a top-right account avatar menu with entries for `Completed Tasks`, `Desktop Mode`, `Settings`, and `Logout`.

### 5. Email Digests

Users receive exactly two digest email types from this workflow:

- Daily brief per user at 8:30 AM Eastern with open tasks due today, overdue open tasks, and a small pending list for open tasks without due dates
- Weekly summary per user on Sunday at 9:00 AM Eastern with tasks completed this week, due-this-week tasks still open, and a small pending list for open tasks without due dates

Users can independently disable either email digest in Settings. No other reminder email type is sent from this flow.

### 5a. Pushover and Task Reminders

- Pushover is optional. A user connects a Pushover destination through its subscription flow or a validated manual user key; Gust stores only encrypted key material and a masked hint.
- A master Pushover switch and independent task-reminder, daily-brief, and weekly-summary switches preserve user control without affecting email preferences.
- Exact-time reminders send about 30 minutes before their target; date-only reminders send at the user's selected local time (8:00 AM by default). Exact-time values remain fixed instants; date-only values follow the current user timezone.
- A task reminder summarizes the task using the same hierarchy as task preview: status, group, title, context, due date, reminder, recurrence, and checklist progress. Provider-supported emphasis may enhance the opened message, but the content must remain readable when the operating system strips that emphasis.
- The reminder's `Open in Gust` action opens the URL-backed task preview with the selected task preserved across authentication and mobile/desktop mode resolution. An open task can be completed through the preview's existing completion flow.
- Explicit reminder language and clearly scheduled events can create reminder metadata. Ordinary timed errands must not create a reminder automatically. Ambiguous or past extracted reminders are flagged for review.

### 5b. Agent Access (MCP)

- Optional and per user. In Settings → Agent access (MCP), a user turns access on and generates tokens that let an AI agent they use, starting with Meta Muse, read and change their own Gust data through the MCP endpoint. A token works only for that user's account; there is no admin or cross-account token.
- Token choices: a name (default "Muse"), **Read only** or **Read & write**, and a required expiry of 30 days, 90 days (default) or 1 year. At most 5 active tokens. The token is shown once, with a copy button, the endpoint URL and a ready-made setup message for Muse, and a warning not to paste it into a chat.
- Turning agent access off revokes every token, so turning it back on never revives an old one. Revoking a token, or removing the user's email from the allowlist, stops it on its next request.
- Scope: tasks, subtasks and groups, with read, create, update and delete. A read-only token can only read.
- Agent writes go straight in. They do not land in the review queue, and created tasks are not flagged for review. Agent-created tasks with no group go to the Inbox; agents name a group by ID or exact name and never create a group as a side effect.
- The same task rules apply as in the app: reminders must be in the future, recurrence other than daily needs a due date, the Inbox cannot be renamed or deleted, and deleting a group needs a destination for its tasks.
- Deleting a task is a soft delete the agent can undo. Deleting a subtask or a group is permanent; those tools are marked destructive so the agent asks the user each time.
- Settings lists active tokens (name, access, last used, expiry) and recent agent activity (what was changed, blocked or failed).
- Task details an agent reads pass through that agent's provider (for Muse, Meta's cloud). Settings says so before a token is created.

### 5c. Private iPhone App, Recoverable Brain Dumps, AI & Voice Settings, and Apple Push

- **Capacitor iOS shell:** Bundles the mobile React interface (Sage light / Midnight dark themes) with native Swift recording, protected local storage, Keychain-backed cookie/CSRF transport, background file uploads, and APNs registration. Web landing, desktop routes, and service workers are excluded from the `ios` build.
- **Recoverable brain dumps:** On iPhone, audio checkpoints to protected app storage every ~4 seconds and finalizes to a verified M4A before upload. Offline and interrupted captures remain locally playable, exportable, and retryable until the user completes review or explicitly discards them. Each iPhone capture uses a unique `(user_id, client_capture_id)` receipt and SHA-256 payload fingerprint so retries replay existing proposals instead of repeating paid AI work, and relative dates ("tomorrow") resolve against the recording date in the captured timezone. Capture text retention nulls expired transcripts after 7 days while preserving pending Review proposals until approved or discarded.
- **Settings → AI & Voice:** Users independently choose allowlisted server-configured providers for dictation (direct ElevenLabs Scribe v3 by default, or OpenRouter Scribe v2 directly; the same choice applies on iPhone and in the browser), task extraction (Muse Ember 1.1 default, Claude Haiku 5.5, or GPT Terra Latest via OpenRouter), group assignment (TypeSafe Jev default, OpenAI GPT-6 Luna Decisions, Google Gemini Decision 2 via the OpenRouter Decisions API, or the extraction model), and email brief summaries (Muse Ember 1.1 default, Claude Haiku 5.5, GPT Terra Latest, or formatted list without AI). Settings also displays local unresolved draft count and storage usage on iPhone.
- **Backup cloud speech:** When both cloud providers are set up, a switch (on by default) lets Gust use OpenRouter Scribe v2 once if ElevenLabs reports that its credits ran out. No other failure moves a recording to a second paid provider. Review names the engine that was really used.
- **Personalized vocabulary:** A switch (on by default) uses the account's group names and up to 40 saved words as recognition hints. ElevenLabs receives them with cloud recordings, at a small extra charge, and TinyASR uses the same list on the device. OpenRouter never receives them. Apple's recognizer accepts the list but showed no benefit in testing. Hints never include task text, email, contacts, or another account's data.
- **On-device speech (gated by `LOCAL_SPEECH_ENABLED`, off by default):** Each account can choose, on each device, cloud speech, Apple speech (iOS 26 or later), or TinyASR (English, iPhone and capable browsers, about 35 MB downloaded only on request). With cloud speech selected, the account can also pick a ready on-device engine for recordings that end offline. The choice stays on the device and is fixed when a recording starts.
- **Apple Push notifications (APNs):** Replaces Pushover on iPhone with server-side APNs alerts for per-task reminders (covering both app edits and Muse MCP writes while Gust is closed) plus optional daily and weekly alerts. Each alert has a short version (title, subtitle, and first body lines) and a long version that iOS shows when the alert is held. With **Show task details in notifications** on, a task reminder leads with the task title, time, and group, then holds the notes, checklist progress, and recurrence; daily and weekly alerts lead with section counts, then list the tasks; and the background "ready to review" alert lists the proposed tasks. With it off (the default), alerts carry only times and counts, never titles, notes, or group names. Tapping an alert opens the task directly by opaque task ID. Disconnecting Pushover preserves active Apple Push reminders, and signing out on iPhone unbinds the device installation.
- **Redesigned email briefs:** Daily (8:30 AM Eastern) and weekly (Sunday 9:00 AM Eastern) emails use a single-column Sage/Midnight dark-mode-aware layout with no remote image or web-link dependencies. Each opens with its counts (due today and overdue, or done and still open), and the weekly adds a strip of tasks completed per day. Optional grounded highlights selected by Muse Ember 1.1 fall back cleanly to the formatted list and are left out when they would only repeat every task. Short-lived retry snapshots mean mail retries never regenerate AI summaries.

### 6. Installable PWA

The app is installable on iPhone Safari and Android Chrome and behaves like a fullscreen app when launched from the home screen.
The PWA scope remains `/`, and its launch entry (`start_url`) is `/` so installed or remembered launches use the same session-aware public entry: signed-out launches show landing, and signed-in launches continue to the app.

## Core User Flows

### Flow A: Voice Capture

1. User opens the app and sees a large mic control.
2. User taps once to start recording.
3. User taps again to stop.
4. App sends audio for transcription, or turns it into text on the device when on-device speech was chosen before recording.
5. App displays the transcript for review and optional edit.
6. User submits the transcript.
7. Backend extracts tasks and writes validated tasks.
8. App shows a result summary:
   - tasks created
   - tasks flagged for review
   - any items skipped due to validation failure

### Flow B: Text Capture

1. User expands the text input.
2. User types or pastes freeform text.
3. User submits.
4. Extraction and result handling are identical to the voice flow.

### Flow C: Task Review

1. User opens the Tasks screen.
2. The app defaults to Inbox on first load and preserves the selected group in the URL afterward.
3. Open tasks for the selected group are shown in `Overdue`, `Due Soon`, and `No Date` sections.
4. `Due Soon` means today through the next 3 calendar days in the user's timezone.
5. Flagged tasks are visually marked.
6. User can complete or delete from the list with a visible undo path.
7. Deleting a recurring task prompts for `Delete this occurrence` or `Delete this and future`.
8. User can open a per-group Completed Tasks page and move completed tasks back to To-do.
9. User opens a task to edit it and saves the draft explicitly.
10. Moving a flagged task to a different group clears `needs_review`.

### Flow D: Digest Delivery

1. User creates and updates tasks through normal capture/task flows.
2. A daily backend digest job (8:30 AM Eastern) sends one per-user brief with due-today and overdue open tasks.
3. A weekly backend digest job (Sunday 9:00 AM Eastern) sends one per-user summary for the Monday-Sunday week window.
4. If a user's digest has no items for that period, the send is skipped.

## Page Requirements

### Landing

Required behavior:

- `/` is public and never mounts the protected app shell
- `/` checks session status before rendering landing content, so signed-in users continue to the app
- primary CTA is `Request access`
- secondary CTA is `Log in`
- the page should preserve Gust branding while keeping the cinematic sample typography and motion style

### Capture

Required behavior:

- Large central mic button
- Recording state is visually distinct
- While voice recording is active, the app should keep the screen awake where the browser supports screen wake lock
- Transcript review appears before task creation
- Text fallback is available but collapsed by default
- User can cancel before submission
- User can retry after a failed transcription or extraction

Required failure handling:

- If mic permission is denied, the app must show a clear error and keep text capture available.
- If transcription fails, no tasks are created and the user can retry.
- If extraction fails, the transcript stays visible so the user can retry or edit.
- If an AI provider is unusable because its credits are exhausted or its credentials are rejected, the app must tell the user to contact the administrator and must not offer a retry that cannot succeed. This must surface even during automatic extraction rather than silently producing zero tasks.
- If zero actionable tasks are found, the app must say so explicitly and create nothing.

### Tasks

Open tasks are shown by group.

Within each group, sorting is:

1. Overdue
2. Due soon
3. No due date

`Due Soon` means tasks due today through the next 3 calendar days in the user's timezone.

Within each due bucket, flagged tasks appear before unflagged tasks.

Mobile open-task search:

- An icon before the group controls opens a full-width search field and temporarily hides those controls.
- Search stays within the selected group. Selecting `All` searches open tasks across every group.
- Matching is case-insensitive across task titles and descriptions.
- The `q` URL parameter owns the search text. Clearing search removes it and restores the group controls.
- Empty results, loading, and search failures must be explicit without discarding the entered query.

Each task card shows:

- Title
- Due date badge, if present
- Group label
- Review indicator, if `needs_review = true`

Task interactions:

- Swipe right completes
- Swipe left deletes with an undo affordance
- Recurring delete requires explicit scope choice (`this occurrence` vs `this and future`)
- Explicit complete and delete actions exist as keyboard/desktop fallbacks
- Tap opens full-screen detail editing

### Completed Tasks

Completed tasks are available on a dedicated Tasks-adjacent route.

Required behavior:

- Completed list is filtered per selected group.
- Account menu entry opens an all-groups completed view (`group=all`) without changing per-group explicit routing.
- Soft-deleted tasks do not appear in the completed list.
- Completed items are sorted newest-first by `completed_at`.
- The completed list suppresses obvious duplicate historical rows for the same logical occurrence.
- Each row can be moved back to To-do through reopen behavior.
- Reopen conflicts must show a user-safe error.

### Task Detail

Editable fields:

- Title
- Description
- Group
- Due date
- Reminder time
- Recurrence
- Subtasks

Detail editing uses a local draft with an explicit save action.
If the user clears the due date, the app must also clear the reminder and recurrence before save so the payload remains valid.
When an overdue task or a task due today with an existing reminder is moved to a future due date, the system automatically reschedules the reminder to the new due date at the same local time (or shifts date-only reminders to the new date), preventing past-reminder validation errors from blocking user rescheduling.
V1 recurrence editing is limited to `daily`, `weekly`, and `monthly`.

V1 does not include rich notes, attachments, or nested subtasks.

### Groups

Users can manage groups from a full-screen Tasks-adjacent screen.

Each custom group has:

- Name
- Optional description

System behavior:

- Every user has exactly one system Inbox group.
- Inbox is created automatically for each user.
- Inbox cannot be deleted or renamed in v1.
- All tasks always belong to a group. `group_id` is never null in the product contract.

If a user deletes a custom group, they must choose a destination group for its open tasks before deletion completes.

## AI Behavior

### Transcription Contract

- Voice input is transcribed server-side by default, or on the device when the account chose on-device speech there.
- On-device speech keeps the audio on the device. Its text still goes to Gust, which uses its AI services to find tasks. Settings explains this difference.
- A recording made for on-device speech is never uploaded by a retry, restart, settings change, or returning connection. If it cannot be read, the user can retry, type, discard, or explicitly choose the cloud.
- Text heard on the device is saved before it is sent. It can be edited until the first send. After that a retry repeats the same text, time, and capture ID, so it cannot create a second capture.
- Offline, the user sees the saved transcript or recording, and Gust sends it when the connection returns.
- Raw audio is used only for transcription and is not retained by the server after processing in v1.
- The transcription result is shown to the user before extraction.

### Extraction Contract

For each submitted transcript, the backend sends the extractor:

- The normalized transcript text
- The user timezone
- The current local date for that user
- All user groups
- Each group description
- Up to 5 recent incomplete task titles per group

The extractor must return structured JSON matching the backend schema. Each returned task candidate can include:

- `title`
- `description`
- `due_date`
- `reminder_at`
- `group_id` or `group_name`
- `top_confidence`
- `alternative_groups`
- `recurrence`
- `subtasks`

Behavioral rules:

- Extract every actionable item from the transcript.
- Preserve useful short context in `description` when the title alone would lose meaning; use null when there is no meaningful extra context.
- Resolve relative dates using the user's timezone and the server-provided current date.
- Never invent new groups.
- Prefer Inbox when confidence is low.
- Only set a reminder when the source clearly implies one.
- Only set recurrence when the source clearly implies recurrence.

### Validation Rules

The backend validates extractor output before any write.

- Invalid items are rejected individually.
- Valid items from the same capture may still be created.
- The response to the user must disclose if any items were skipped.
- If the full extractor payload is malformed, the backend may perform one bounded retry.
- The backend also performs a semantic completeness check for guarded cross-domain intents such as medical calls, appointments, and similar standalone errands.
- If a guarded intent is missing from extracted tasks (including subtasks), the backend performs one bounded corrective re-extraction with the missing clause(s) called out explicitly.
- If the guarded intent is still missing after the corrective retry, the backend creates a low-confidence Inbox review task instead of silently dropping it.
- If validation still fails after retry, no tasks are created from that submission.

### Confidence Routing

Assignment rules:

- High confidence: top group score `>= 0.80`
  - assign to top group
  - `needs_review = false` (unless overridden by past reminder detection)
- Ambiguous: top group score `0.50` to `0.79`
  - assign to top group
  - `needs_review = true`
- Low confidence: top group score `< 0.50`
  - assign to Inbox
  - `needs_review = true`
- Tie: two or more groups within `0.10` of each other and both `>= 0.50`
  - assign to Inbox
  - `needs_review = true`

Past reminder review routing:

- If an extracted reminder timestamp or date is in the past relative to the current time (`reminder_at <= now` in UTC or `reminder_date < current date` in the user's timezone):
  - clear `reminder_at`, `reminder_date`, and `reminder_offset_minutes`
  - force `needs_review = true` regardless of group confidence

The user is not interrupted during capture. Review happens after the write.

## Task Domain Contract

### Task Lifecycle

Task states in v1:

- Open
- Completed

Completing a task removes it from the default task list immediately and is recoverable through undo-backed reopen behavior.
Deleting a task removes it from active use immediately through soft delete and is recoverable through undo-backed restore behavior.
Completed tasks are hidden from the default task list in Phase 3.
Completed tasks remain available in per-group and all-groups Completed Tasks views.

### Required Task Fields

At the product-contract level, a task must support:

- Stable ID
- User ID
- Group ID
- Title
- Optional short description
- Status
- `needs_review`
- Due date, nullable
- Reminder time, nullable
- Recurrence definition, nullable
- Created timestamp
- Completed timestamp, nullable

### Subtasks

Subtasks are intentionally simple:

- title
- completed state
- created timestamp

Subtasks:

- belong to a parent task
- do not have reminders
- do not have due dates
- do not nest
- do not auto-complete the parent task

## Digest Contract

- Digest email delivery is optional per user but, when enabled, only two job-triggered digest types are active: `daily` and `weekly`.
- Daily digest period basis is fixed Eastern (`America/New_York`) and includes:
  - open tasks due on the current Eastern date
  - open tasks overdue before the current Eastern date
  - up to 5 open tasks without due dates in a compact secondary section
- Weekly digest period basis is fixed Eastern (`America/New_York`) and includes:
  - completed tasks with `completed_at` in the Monday-Sunday Eastern window
  - open tasks with `due_date` in that Monday-Sunday Eastern window
  - up to 5 open tasks without due dates in a compact secondary section
- Digest sending is idempotent per `user + digest_type + period + channel`, where channel is email or Pushover.
- Empty digests are not sent and must be tracked as skipped; a digest with undated open tasks is not considered empty.
- Retryable delivery failures may retry without duplicate-send; terminal provider failures must not duplicate-send.
- No per-task reminder emails are sent in v1 from this workflow.
- Pushover push digests mirror the Eastern email schedule and inclusion rules but use channel-specific, compact section and task blocks. They preserve readable whitespace, omit empty sections and raw web URLs, and truncate only at complete task boundaries with an explicit remaining-task count.
- Formatted Pushover bodies must stay within the provider's 1,024-character limit, escape user-controlled content, and remain understandable when notification banners remove supported HTML emphasis.

## Recurrence Contract

V1 recurrence is intentionally narrow.

Supported frequencies:

- Daily
- Weekly
- Monthly

Not supported in v1:

- Arbitrary custom intervals
- Multiple weekdays in one rule
- “Last business day”
- Per-series exceptions
- Editing one occurrence versus all occurrences

Behavior:

- A recurring task generates the next occurrence when the current occurrence is completed.
- The next occurrence is created in the same group.
- Only one future open occurrence should exist for a series at a time.
- Daily recurrence creates the next local calendar day after completion.
- Weekly recurrence repeats on a single weekday.
- Monthly recurrence repeats on the day-of-month of the completed occurrence; if that day does not exist in the next month, it falls to the last day of that month.
- If a recurring task has reminder metadata, the next occurrence inherits the same relative offset from the due date.
- If that inherited reminder timestamp would already be in the past at completion time, the generated occurrence clears `reminder_at`.
- Deleting a recurring occurrence generates the next occurrence based on the deleted occurrence due date when no other open occurrence exists in the series.
- Deleting recurring `this and future` soft-deletes all open occurrences in the series and does not delete completed history.
- Reopening or restoring a recurring occurrence keeps recurrence only when the generated undo-target occurrence is found; otherwise it reopens/restores as a single detached non-recurring instance.

## Timezone Contract

Relative date resolution for extraction, due buckets, and task semantics uses the user's IANA timezone.

Digest delivery windows use fixed Eastern (`America/New_York`) period boundaries.

V1 behavior:

- The frontend provides the browser timezone after sign-in.
- The backend persists the current user timezone.
- If the client reports a different timezone later, the backend updates it for future resolution and reminder metadata handling.

## Privacy and Data Handling

- Auth tokens must not be stored in browser localStorage.
- Raw audio is not retained on the server after transcription. On-device speech never sends it.
- Transcripts may be retained temporarily for troubleshooting and replay of a failed extraction flow, but only for a bounded retention period.
- The initial retention target is 7 days for capture records.
- Logs must not contain auth tokens, raw provider payloads, or full transcript text.
- Digest emails contain only the minimum task information needed to be useful.
- Agent access tokens are stored only as hashes. Agent activity records IDs and outcomes, never task text, and is kept for 90 days.

## Security Requirements

- Every data mutation requires an authenticated user.
- All reads and writes must be scoped by user identity.
- Database defense-in-depth policies must also prevent cross-user parent relationships between tasks, groups, captures, subtasks, reminders, and staged extracted tasks.
- Missing or invalid auth must fail closed.
- Public, authenticated, capture, and internal-job endpoints must have bounded abuse controls before expensive auth/provider work.
- AI provider keys remain server-side only.
- Destructive actions require either explicit confirmation or a visible undo path. For agents, task deletes are undoable and permanent deletes are marked destructive so the agent asks every time.
- Agent tokens are created and revoked only from a signed-in browser session, never by another token.

## Success Metrics

Launch metrics for v1:

- P50 voice-capture-to-task-write time under 5 seconds for a 30-second recording on a stable network
- P90 voice-capture-to-task-write time under 8 seconds for the same scenario
- Group assignment accuracy above 80% on a labeled validation set
- Less than 10% of created tasks marked `needs_review`
- Digest duplicate-send rate of 0
- Successful install and core flow operation on:
  - iPhone Safari
  - Android Chrome

## Release Blockers

The product is not ready to implement until these contracts are reflected in the source-of-truth schema and migration docs:

- Non-null Inbox group semantics
- Reminder delivery idempotency
- Recurrence representation
- User timezone storage
- Bounded retention for capture records
