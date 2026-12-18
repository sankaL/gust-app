# Gust for iPhone

**Personal installation · 17 December 2026 · Implementation proposal**

Tap **+**, speak, then tap **Stop & Save**. The phone confirms that it has a playable recording. Put it away. Gust transcribes and groups the ideas automatically, and the Review bell shows the proposals when you return. Only **Approve** or **Approve All** creates tasks from a brain dump.

**First checkpoint · 1–2 days** — Prove the phone can record under lock, reuse microphone permission and sign in. Leave the current app and Pushover running until the replacement works on your iPhone.

[Milestones](#milestones) · [Recording and recovery](#recording-and-recovery) · [Settings](#the-interface-and-ai-settings) · [Reminders](#apple-reminders-including-muse-changes) · [Email examples](#a-calmer-email-brief) · [Hosting and cleanup](#railway-and-web-cleanup) · [Release checks](#small-release-checklist)

## What ships

**One private iPhone app.** Follow Parley’s [Capacitor approach](https://capacitorjs.com/docs/ios). Bundle Gust’s mobile React interface, fonts and icons inside the signed app. Swift handles the microphone, files, transfers, credentials and notifications. Most screens remain React inside the app, with native controls where they improve interaction. Retire the public site, desktop interface and installable web app after the phone takes over.

**The same account and data.** Keep FastAPI, Supabase Auth and Postgres, existing task history, groups, recurrence, Resend and the Muse agent endpoint. A single scheduled Railway worker can handle Apple alerts, email and retention. The phone can record offline. Task sync, AI and remote alerts need connectivity.

**Operating costs.** Reuse the Apple membership across personal apps. Keep the existing hosting and email accounts, retire Pushover and avoid another storage subscription. Direct ElevenLabs usage bills separately. Jev adds classification calls and each eligible digest adds one summary call. Fewer Railway services may reduce overhead. Measure the worker’s runtime before estimating savings.

**Start while enrollment is pending.** Install through Xcode on your iPhone. Apple’s [Personal Team profiles](https://developer.apple.com/help/account/basics/about-your-developer-account) expire after seven days. Use test recordings until the final signing identity is in place. After enrollment, use a stable bundle ID and direct Xcode installation with Push Notifications enabled. No App Store listing, public release or TestFlight pipeline.

## Milestones

Estimated **12–19 engineering days** for one developer, excluding the enrollment wait and observation period. The first two days should establish whether recording and authentication work on the actual phone.

### 01 · Prove the risky parts first — 1–2 days

Check the phone’s iOS version, free space and signing against the installed toolchain. This Mac reports Node 24.12 and Xcode 27.3. Pin compatible Capacitor packages together. Bundle the existing mobile build with browser recording and service workers disabled. Verify a signed launch, a session refresh, a protected write and a locked-screen audio sample.

**Exit** — Listen for words spoken before, during and after lock. Relaunch and record again without a second microphone prompt while permission remains granted.

### 02 · Make brain dumps recoverable — 3–5 days

Build the local recording queue and the server’s retry contract together. Reuse Gust’s transcription, automatic extraction and staged Review flow. Handle expiry of an unfinished review before relying on it for real tasks.

**Exit** — Record offline, close Gust, reconnect and lose the first successful response. Recover one editable set of proposals. No tasks or alerts exist until approval.

### 03 · Bring the mobile interface and model choices across — 2–3 days

Adapt the task timeline, sheets and Settings. Add direct ElevenLabs transcription, independent model preferences and Jev classification. Test provider changes with the same small synthetic brain dump.

**Exit** — Switch dictation without changing the summary model. Change a proposed group, approve it, then find the task in the correct list.

### 04 · Consolidate scheduled work and redesign email — 2–3 days

Extend the current database worker. Render both emails against fixed fixtures, rehearse daylight saving and retry behavior, and compare the proposed schedule with the live one in a mode that cannot send.

**Exit** — One daily brief and one weekly summary are eligible at the correct times. A repeated run sends neither twice. Turning email off still allows cleanup.

### 05 · Deliver native alerts — 2–3 days

Build the server adapter and notification settings against a test double now. After enrollment, verify the signed entitlement and a real Apple Push Notification service (APNs) delivery. Switch delivery per account only after this succeeds.

**Exit** — With Gust closed, Muse moves a reminder. Only the updated alert arrives, and tapping it opens the right task.

### 06 · Switch over and remove obsolete paths — 2–3 days

Install under the final identity, verify in-place updates, then observe at least one daily and one Sunday cycle. Disable old services before deleting their configuration, credentials and code.

**Exit** — The phone, Muse, Apple alerts, email and retention work with the website and old senders disabled. A repeat deployment cannot recreate them.

## Recording and recovery

### What changes from Parley

Borrow its protected, file-first recorder and retry queue. Gust handles short task dumps, so send the completed recording through the existing FastAPI voice endpoint. Avoid a permanent audio library, object store or additional AI worker. Saving a complete clip starts processing automatically. Keep incomplete clips available for an explicit **Resume** or **Use saved audio**.

### On the phone

1. **Start.** Replace the browser microphone and wake lock with a Swift recorder independent of the sheet. Read [iOS microphone permission](https://developer.apple.com/library/archive/documentation/Audio/Conceptual/AudioSessionProgrammingGuide/RequestingPermission/RequestingPermission.html) on each start and request it only when undetermined. Explain denial with **Open Settings** and **Type instead**. Prevent double starts. Activate [background audio recording](https://developer.apple.com/documentation/AVFAudio/AVAudioSession/Category-swift.struct/record) only during an intentional recording.
2. **Protect the recording.** Allocate a random capture ID before the first sample. Save owner, recording time, timezone, model choices and progress in protected app storage excluded from backup. Commit short, playable AAC segments from one continuous input. Target a checkpoint every 3–5 seconds. Measure recorded samples, reattach controls after suspension, and release the audio session on stop.
3. **Save.** Assemble and verify one playable M4A before reporting success. Keep originals through finalization. Respect Gust’s 10 MiB audio limit and 20,000-character transcript limit. Warn before the file limit and finish safely. Preserve an oversized or interrupted draft for export. Never silently truncate it. A force-quit ends recording and can lose the last uncommitted seconds.
4. **Recover.** Show **Saved on iPhone → Waiting for connection → Transcribing → Organizing → Ready to review**. Use a combined Processing label if the server cannot distinguish stages. In Review, allow playback, retry, export and confirmed discard. Guard edits and typed drafts the same way. Closing the sheet never discards work.
5. **Clean up.** Keep local audio until the phone verifies the server result and the owner resolves the proposals. If there are no tasks, show the transcript with Edit, Retry and Discard. Show unresolved storage use in Settings. A lost phone or uninstall can still lose unsynced files.

### Transfer and review

- **Session.** Keep email/password, allowlisting, secure cookies, CSRF and origin validation. Use a restricted Swift network bridge with fixed HTTPS host, allowed methods and routes, no off-host redirects and device-only Keychain storage. Supply an explicitly trusted app origin on login and mutations. Keep session secrets out of JavaScript. Never use an MCP token for app access.
- **Offline.** Require one verified sign-in and device authentication to reopen that owner’s local queue offline. A known invalid session blocks server work. Recheck the owner before upload. On sign-out stop transfers, hide drafts, clear credentials and unbind notifications. Only the same account can resume.
- **Upload.** Send from disk using a [background URLSession](https://developer.apple.com/documentation/Foundation/downloading-files-in-the-background). Reconcile on launch when iOS delays work or the user force-quits. Keep one active request per clip. Retry transient failures with backoff at most three times, pause for sign-in or configuration failures, then offer manual retry.
- **Replay.** Extend voice and text capture with a unique owner and client ID pair plus a payload fingerprint. Claim it atomically before paid work. A repeated request returns the existing status or result. Reject changed input under the same ID. Reconcile lost responses before re-upload, resume from a saved transcript, and surface uncertain provider outcomes instead of blindly repeating a charge. Persist approval results per proposal so double taps and partial bulk retries cannot duplicate tasks.
- **Time.** Interpret “tomorrow” from the original recording date in the validated account timezone at capture, even after a delayed upload. Recheck reminders against the current time at approval. Flag expired ones for correction.
- **Retention.** Gust’s default seven-day capture cleanup can cascade into pending proposals under migration 0005. Verify the deployed constraint. Separate transcript expiry from review lifetime. Purge raw and edited server text on schedule, keep the minimal parent and pending proposals until resolved, then remove eligible records. Keep an owner-scoped replay marker past cleanup and decline automatic replay of stale drafts. Never delete approved tasks with a capture.

## The interface and AI settings

### Keep the parts that feel like Gust

Retain Sage on warm paper by default and Midnight with lavender in dark mode. Keep the seven-day strip, timeline, group filters, swipe actions, glass Review bell, clay navigation and raised capture button. Keep the orb driven by real microphone levels. Give a light haptic only after local save succeeds.

Use native sheet sizing and drag handles for capture and preview, system date and time pickers, destructive-action confirmation and grouped Settings rows with the selected value on the right. Respect safe areas, keyboard, Dynamic Type, VoiceOver, Reduce Motion and 44-point targets. Keep native presentation and React routing synchronized so one swipe dismisses one layer. Preserve Tasks, Completed, Groups, search, task editing, subtasks, recurrence and Agent Access.

### Settings → AI & Voice

Each row saves independently for this account. Offer only configured, validated choices. Show the provider, model and what leaves the phone before the first use.

| Job | Proposed default | Other choice |
|---|---|---|
| Dictation | [Voxtral Mini Transcribe 3](https://openrouter.ai/collections/speech-to-text-models) through OpenRouter, as today | [ElevenLabs Scribe v2](https://elevenlabs.io/docs/overview/capabilities/speech-to-text/) through the direct ElevenLabs API |
| Task extraction | Current Claude Haiku 5.5 through OpenRouter | Muse Ember 1.1 once it passes Gust’s structured-output checks |
| Group assignment | [TypeSafe Jev 1.14](https://openrouter.ai/typesafe/jev-1.14/) through OpenRouter | Use the extraction model’s group choice to avoid a second call |
| Daily and weekly email summaries | [Meta Muse Ember 1.1](https://openrouter.ai/meta/muse-ember-1.1) through OpenRouter | Claude Haiku or a formatted list without AI |

**How Jev fits.** The extractor separates tasks and understands dates, subtasks and reminders. Jev chooses among the owner’s existing groups and Inbox using the [Decisions API](https://openrouter.ai/blog/insights/what-is-jev/). Send only the candidate and necessary group context. Validate the returned choice and scores. Bound the number of calls per dump. On an invalid choice, timeout or excess candidates, keep those proposals in Inbox with a review flag. Never invent a group.

**One consistent review rule.** The staging service currently flags below 0.70, while the PRD marks below 0.80 and defines a wider tie. Align both paths to the PRD during this change. Flag 0.50–0.79, put lower scores and close ties in Inbox, and verify score behavior on sample tasks before enabling Jev. Every proposal still requires approval. Show skipped items, preserve transcript edits and keep the existing bounded validation retry. Offer the transcript in Review for correction and re-extraction. Keep the previous suggestions until their replacements validate, and preserve decisions already made.

**Provider boundaries.** Swift always records locally. “Direct ElevenLabs” means FastAPI contacts ElevenLabs without OpenRouter. Store keys only on the server. Expose a capability-filtered list, validate choices again on use, and freeze them for retries. No silent switch of provider. Offer an explicit change and retry if a model disappears. Keep audio, transcripts, task content, credentials and raw responses out of logs.

## Apple reminders, including Muse changes

**One sender per reminder.** Use visible APNs alerts for all server-backed tasks. This lets Muse create, move or cancel reminders while the app is closed. Scheduling a second local alert could leave an outdated notification on the phone. Keep Muse’s existing authenticated MCP access, direct writes, scopes, revocation and audit trail. Brain dump approval applies only to capture.

1. **Connect.** Ask for alerts when the owner enables reminders. Show permission status, a test alert, the date-only reminder time and a Settings shortcut if denied. [Register with APNs](https://developer.apple.com/documentation/usernotifications/registering-your-app-with-apns) at launch. Upsert the current installation, encrypted token, account, app ID and environment through the authenticated API. Handle token changes and invalidate old bindings on replacement, sign-out or permanent rejection. Use the environment in the signed entitlement, including sandbox for development builds.
2. **Schedule.** Replace the Pushover checks in the task service and worker. Use the same reminder queue for approval, task edits, completion, deletion, restore, recurrence and agent writes. Preserve the current 30-minute lead for timed reminders and the selected local time for date-only reminders, initially 8 AM. Recompute date-only reminders after timezone changes. A future target already inside its lead window is eligible immediately.
3. **Deliver.** Recheck the active installation, preferences, task state and schedule version immediately before sending. Claim each occurrence once, use short expiry and a stable [APNs collapse identifier](https://developer.apple.com/documentation/usernotifications/sending-notification-requests-to-apns), and bound retries for temporary failures. Cancel obsolete work and preserve sent history. An alert already displayed cannot be reliably recalled. Five-minute scheduling, connectivity and Focus can delay presentation. Apple acceptance does not guarantee display.
4. **Open.** Default to private lock-screen text with an optional task title. Use an opaque task reference and fetch the latest authorized preview after unlock or login. Handle deleted tasks safely. Keep optional daily and weekly push switches separate from email and send concise counts without AI. Never email individual reminders.

## A calmer email brief

Keep the two independent email switches and existing preferences. Use one narrow column, a small text wordmark, a date, one short summary and clear group labels. Use Sage accents, warm paper and restrained rules in light mode, Midnight and lavender in supported dark clients. Use native mail fonts, readable contrast, plain-text parity and no remote logo dependency. Remove links to the retired website. The email should be useful without opening anything.

### Daily · 8:30 AM Eastern

> **Gust / Thursday, December 17**
>
> **Two things for today**
>
> Send the estimate and pick up the prescription today. The library books are a day overdue.
>
> **Due today**\
> Send the estimate · Work\
> Pick up the prescription · Personal
>
> **Overdue**\
> Return library books · Dec 16
>
> **No date**\
> Compare desk lamps

### Weekly · Sunday at 9 AM Eastern

> **Gust / December 14–20 · Sunday morning**
>
> **This week so far**
>
> You sent the estimate and returned the library books. Picking up the prescription is still open.
>
> **Completed · 2**\
> Send the estimate · Thu\
> Return library books · Fri
>
> **Still open this week · 1**\
> Pick up the prescription · Thu
>
> **No date**\
> Compare desk lamps

These examples use fictional tasks. Daily includes open tasks due today and overdue. Weekly uses the Monday–Sunday Eastern window through send time for completions and the full week for open due dates. Both show up to five undated tasks, which can make a digest worth sending on their own. Omit empty sections.

**Spend only on eligible mail.** Check the user’s switch, period, existing dispatch and nonempty results before calling a model. Give Muse Ember 1.1 only the necessary titles, statuses, dates and counts. Treat titles as data. Request one or two sentences grounded in supplied task references. Validate the references, length and factual claims, reject unsupported urgency, and escape all text. The server owns the subject, totals, dates, ordering and markup.

**Send once.** On timeout, invalid prose or unavailable model, send the formatted factual list and record a sanitized reason. Claim the dispatch before AI, keep a short-lived protected retry snapshot and reuse the identical Resend payload and idempotency key for the same user, cadence, period and channel. Recheck preferences before send. Expire the snapshot after the retry window. Never regenerate a summary on a mail retry.

## Railway and web cleanup

**Target three Railway services initially.** A read-only production check on December 17 found six services. Railway reports the frontend online with both web domains attached. The deployment guide says Cloudflare Pages is live and Railway is stopped. A domain attachment alone cannot identify the serving origin. Wrangler lacked an authenticated session, so confirm the Pages project and DNS routing at cutover. No hosting changes were made.

| Existing service | Proposed action |
|---|---|
| backend | Keep the API and MCP on api.gustapp.ca. Preserve app sleeping and short-lived database connections. |
| task-reminder-cron | Repurpose as the one scheduled worker. Keep its direct database connection and five-minute schedule. Send APNs first, then eligible email and maintenance. |
| digest-daily-cron | Disable after verifying daily dispatch and cleanup in the shared worker. Remove its HTTP wrapper and deployment target. |
| digest-weekly-cron | Disable after a simulated Sunday and verify a live Sunday before final deletion. Remove its HTTP wrapper and deployment target. |
| frontend | Disconnect auto-deploy and retire after the signed app works independently. Retire the Cloudflare Pages project and web-only DNS separately. |
| db-keepalive | Keep while the Supabase Free Plan safeguard in the runbook applies. Reassess separately if the plan changes. |

### Scheduling details

Railway history showed daily starts at 7:32, 8:30 and 9:32 AM Eastern on December 17, and three Sunday starts on December 13. Those are job starts, not evidence of multiple emails. The current worker resolves a period but lacks an explicit local send-time check. A combined worker must check the Eastern clock before claiming a digest.

Use [Railway’s UTC schedule](https://docs.railway.com/cron-jobs) and calculate eligibility in America/New_York. Allow a bounded catch-up window, proposed at two hours, for late starts. Cap work below the next tick because Railway skips overlapping runs. Isolate failures by job. Run expired capture cleanup and MCP audit retention independently once daily, even if email is disabled or Resend is down. No always-on scheduler.

### Order of operations

1. **Protect existing data.** Back up Postgres and verify restore. Resolve or export local browser drafts while the PWA is available. Inventory pending proposals, upcoming reminders, sent markers and preferences. Keep the same Supabase user ID. Export any prototype recordings before changing signing teams or app identity.
2. **Add compatible storage.** Introduce owner-scoped capture receipts, model preferences, installation bindings and delivery claims. Enforce unique keys, explicit user filters and row-level security. Preserve old clients, reminder times, sent states and email switches. Update the schema, migration runbook, PRD, architecture, design, agent guidance and deployment documentation with implementation. Reconcile older transcript-first wording with the confirmed proposal-first review flow.
3. **Switch once.** Deploy compatible API and worker first. Install the signed app, register the phone and confirm a test alert. Pause old senders, drain claims and switch the delivery route atomically. Rebuild eligible unsent reminders from open tasks, including those that never had a Pushover key. Never replay sent reminders. Verify the next daily and Sunday dispatches.
4. **Remove obsolete code.** Keep the mobile React source, local Docker build, typed client, shared task logic and relevant tests. Remove desktop routes and hooks, device-mode routing, public landing page, install prompts, service worker and caches, web manifest, browser recorder and wake lock, web hosting files, web-only dependencies and tests. Retire stale PWA caches before shutting down the site. Preserve API, auth and mail DNS records.
5. **Retire integrations.** Remove Pushover connection, callback, validation, formatting, encryption and rotation paths, provider settings, packages used only there, secrets and test fixtures. Remove old cron wrappers, unused internal HTTP job routes and their shared secret once callers are gone. Update Railway auto-deploy, deploy scripts, CI, environment validation, trusted origins and web URL assumptions. Choose one deployment trigger. Check for unused dependencies and remaining references. Keep migration history. Drop obsolete credential fields in a later migration after the rollback window.

**Rollback.** Until verification finishes, keep the previous signed build, compatible server release, old deployment settings and disabled senders available. Stop the new sender before restoring an old one. Reconcile claims and sent records first. Keep the phone installed and export unsynced recordings before recovery. After credential removal, roll forward with APNs fixes.

## Small release checklist

Keep the existing applicable tests. Use the Makefile dev stack with local Postgres, dev authentication and synthetic fixtures. Stub providers for regression tests. Use an isolated signed device build for actual microphone and Apple delivery checks. No production Supabase data in local tests.

- [ ] **Permission and sound.** Record twice, relaunch, record again. Lock midway through a 30-second clip and listen for three distinct words. Revoke access and type instead.
- [ ] **Interrupted upload.** Force-quit after a checkpoint, recover the audio, then save offline near midnight. Drop the successful upload response. Confirm one Review entry, the right “tomorrow” date and no task until approval. Double-tap approval and verify one task.
- [ ] **Ownership and expiry.** Change accounts with one queued draft. Confirm it stays private. Advance seven days and verify pending proposals survive text cleanup. Upgrade the signed app in place with a draft.
- [ ] **Models.** Try the same two-task sample with both transcription providers. Switch grouping, simulate an invalid Jev choice and a failed extraction. Recover the transcript and approve only the intended tasks.
- [ ] **Reminders.** With Gust closed, create and reschedule through Muse. Tap the one expected Apple alert. Check cancellation, a date-only reminder and the next recurring occurrence. Confirm no Pushover duplicate.
- [ ] **Email and retirement.** Preview both sample emails in light and dark Mail. Test disabled, empty, AI timeout, repeated run and daylight-saving cases. Disable old services and confirm login, capture, MCP, cleanup and delivery still work.

**Release gate** — Stop the switch for lost saved audio, another owner’s data, duplicate tasks or duplicate sends. Record the installed build, signing expiry, device, results and renewal reminder. Long meeting tests, iPad, passkeys, Live Activities and a dedicated audio library are outside this first personal release.

**Evidence and uncertainty** — Based on the attached Parley plan, Gust’s product, design, schema and deployment records, the current capture, staging, task and reminder services, and read-only Railway status and cron history. This is a plan. No app build, provider call, email send, device test or infrastructure change was performed. Confidence is 92%. A signed lock-screen trial, actual APNs delivery and a verified domain inventory would raise it.
