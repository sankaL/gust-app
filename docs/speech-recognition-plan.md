# Gust | Reliable dictation on iPhone and web

**Agent brief**  
Work only in `/Users/sankal/Documents/professional/gust-app`. Implement this plan in reviewable stages with tests and documentation. Read the root, backend and frontend `AGENTS.md` and current product decisions. Starting revision reviewed was `98b3c66`. Recheck the current tree. Use the Makefile-managed local stack and test doubles. Leave production settings, credentials and deployments unchanged. No dependency on work in Kalo or Parley.

**Status (2027-01-01 16:08 EST):** Released to production with on-device speech hidden, and installed on the owner's iPhone. Boxes left open need dictation checks on that phone. See the [task output](task-output/2026-12-31-reliable-dictation-and-on-device-speech.md) for differences from this plan.

## Product decision

Make direct ElevenLabs Scribe v3 the default wherever configured. Add personalized vocabulary, optional Apple recognition on supported iPhones, and downloadable Telegram TinyASR on iPhone and supported browsers. Keep OpenRouter Scribe v2 as the existing cloud alternative. The owner is the only current user. Recent direct usage was six calls totaling about 35 seconds. Optimize correct tasks, reliable offline capture and recovery.

**Done means** one recording results in one reviewable capture with the correct project, dates and reminders, even when connectivity drops, the phone locks or a retry crosses midnight. Local recognition keeps audio on the device. Text still goes to Gust for task extraction when online. Explain that distinction in Settings.

## 1. Unify cloud behavior first

- [x] Under `backend/app`, trace `api/routes/captures.py`, `services/capture.py`, `services/model_preferences.py`, `services/transcription.py` and `core/dependencies.py`. Some older guidance mentions Voxtral. Check the live implementation and latest decisions. iOS uses direct `scribe_v3` with a quota fallback to `elevenlabs/scribe-v2`. The browser voice route currently invokes the injected OpenRouter service directly.
- [x] Extract one cloud-routing policy for both paths. Default to direct v3 when configured and preserve explicit OpenRouter preferences. Honor saved preferences, legacy normalization and missing-key behavior. Retain existing capture contracts and each client's review flow. Normalize the actual browser MIME/container correctly. Do not relabel WebM as M4A.
- [x] Allow one OpenRouter v2 fallback on a confirmed direct quota error when available and enabled. Preserve the existing iOS quota behavior and expose the setting clearly. Never retry an authentication error, silence, ambiguous timeout or unrelated error through another paid provider automatically. Show the actual engine used and preserve recoverable drafts.
- [x] Extend `frontend/src/components/settings/AIAndVoiceSettings.tsx` and check `frontend/src/routes/SettingsRoute.tsx`. Make the browser route honor the displayed cloud choice and replace iPhone-specific help on web. Keep unrelated extraction, email summary and categorization preferences unchanged. Preserve server-owned cloud preferences. Store device-specific local selection, pack availability and offline fallback per account on the device. A model installed on one phone must never silently select an unavailable model elsewhere.

## 2. Apply helpful hints safely

- [x] Use a small ranked set of the authenticated user's group/project names and explicitly saved words, such as Gust, Kalo and Parley. Provide a personalized vocabulary switch and edit/reset controls. Keep terms scoped to the owner. Exclude raw task bodies, email messages, contact lists, credentials and unrelated users' data.
- [x] Deduplicate, bound and validate terms before calling direct Scribe's batch `keyterms` or TinyASR context. Skip the parameter when empty. Use Apple contextual vocabulary only when supported. Do not assume OpenRouter accepts the same fields. Leave unsupported hints out rather than breaking fallback.
- [x] Test “Remind me tomorrow at nine to review the Kalo release” and “Move the Parley notes to Friday” alongside similar-sounding ordinary words. Check that vocabulary improves names without inserting phantom projects, changing dates or creating groups.

## 3. Integrate on-device recognition at the draft boundary

- [x] Follow `frontend/src/routes/capture/useCaptureController.ts`, `useNativeRecorder.ts`, `frontend/src/lib/ios.ts` and the native files in `frontend/ios/App/App/`. In `GustRecorder.swift`, `GustPlugin.swift` and `GustBackgroundUpload.swift`, preserve the protected audio draft, account ownership, recorded timestamp/timezone, client UUID, background reconciliation and manual discard.
- [x] Select local or cloud before constructing a voice upload or starting any background transfer. Snapshot that decision for the draft. For local, transcribe the protected recording in native code, save the text safely and reuse the existing `/captures/text` path. Preserve voice provenance for UI, notifications and reporting without labeling local work as billed speech. A failed decoder must leave the original recoverable. Never upload local audio after a restart, provider change or network recovery.
- [x] Preserve the original `client_capture_id`, `recorded_at` and `recorded_timezone`. The server reserves a payload fingerprint per ID. Freeze the submitted payload through retries. If a voice request may already have reached the server, reconcile its receipt first. Never send different text under that ID or mint another ID to bypass a conflict. Apply post-submission edits through the existing review flow.
- [x] When offline, show the transcript or saved voice draft and a pending extraction state. Resume text processing once authenticated and connected, consistent with existing retry policy and the 30-day capture window. Keep the review/approval boundary, staging, timezone semantics, recurrence and reminder rules unchanged. No task duplication after interruption, app termination or repeated taps.
- [x] For web, keep `useCaptureRecorder.ts` and the existing review UX. For local recognition, decode in a worker and submit only text using the browser text flow in `frontend/src/lib/api.ts`. Preserve editable text if offline or submission fails. Use an owner-scoped pending draft and safe idempotent retry for any persisted queue. Never cache authenticated API responses or task content in the service worker.

## 4. Local engines and fallback

- [x] Keep the iOS 16 minimum. On iOS 26+ test Apple availability, locale and assets at runtime, prefer SpeechTranscriber, then DictationTranscriber. Request the OS-managed download when available. On older iOS use only an explicitly supported on-device recognizer with on-device processing required, or mark Apple unavailable. Do not imply browser speech APIs guarantee local processing.
- [x] Pin [TinyASR](https://github.com/dkaraush/tinyasr) and matching model/VAD files. Build a native iOS bridge and self-host versioned WebAssembly for capable browsers. Use mono 16 kHz float PCM, one selected language and the same hint policy. Keep decoding off the UI thread. Ship code with the client and download data only on request. Show size, progress, cancel, retry, removal and unsupported-device states. Validate integrity and storage before activation, handle eviction and include licenses. No mandatory model download at launch.
- [x] With cloud selected and offline, use a configured ready local fallback with a visible label or retain the existing draft for later. Explicit local mode fails closed to retry, type or discard. Offer switching to cloud for a new eligible request only with clear user action. Avoid adding work to app bootstrap or the first recording gesture.

## Acceptance and release

- [ ] Cover iOS and web, direct and OpenRouter choices, unavailable credentials, quota and fallback once, provider errors, optional hints, account switch, CSRF, no audio network requests for local mode, corrupt packs, denied microphone, low storage and interruption. Include a locked-screen/background upload regression and a “tomorrow” recording made before midnight and submitted the next day.
- [ ] Add tests in the existing capture, settings, provider and iOS delivery suites, plus frontend settings and capture tests. Run `make check`, `npm --prefix frontend run sync:ios` and `swiftc -parse frontend/ios/App/App/*.swift`. Discover the app scheme with `xcodebuild -list -project frontend/ios/App/App.xcodeproj` and run an unsigned iOS Simulator build with that scheme. Exercise airplane mode with installed assets. Report which physical device and browser checks remain pending.
- [x] Record only provider actually used, fallback reason, audio duration, request count, latency and estimated provider cost. Keep keys server-only. Separate direct and OpenRouter usage. The shared account's full monthly allowance cannot be assigned to Gust independently. Local recognition adds no STT charge. Extraction is still separate.
- [ ] Update PRD, technical stack, build plan with timestamp, decision log and dated task output. Update schema and migration runbook when affected. Roll out additive backend changes first and gate local engines separately. Rollback must keep local-only drafts local and preserve existing reviews. Report tests, rollout steps, remaining risks and confidence.

**References**  
[ElevenLabs vocabulary limits](https://elevenlabs.io/docs/eleven-api/guides/how-to/speech-to-text/batch/keyterm-prompting) · [Apple Speech](https://developer.apple.com/documentation/speech) · [TinyASR models](https://huggingface.co/TelegramMessenger/TinyASR)
