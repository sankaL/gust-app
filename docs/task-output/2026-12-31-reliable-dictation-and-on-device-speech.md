# 2026-12-31 Reliable Dictation and On-device Speech

Implements [speech-recognition-plan.md](../speech-recognition-plan.md). Released to production on 2027-01-01; see [Release](#release).

## What Changed

### Backend
- `app/services/cloud_transcription.py`: one routing policy for iPhone and browser captures.
- `app/services/voice_settings.py` and `GET`/`PUT /settings/voice`: backup switch, vocabulary switch, saved words, ranked hints.
- `app/services/transcription.py`: file extension follows the real container, ElevenLabs `keyterms`, provider usage and estimated cost.
- `POST /captures/text` accepts `local_engine`. Capture responses report the engine that was used.
- Migration `0022_voice_settings`: additive, nullable columns only.

### iPhone
- `GustSpeech.swift`: Apple Speech and TinyASR engines, verified pack download, per-account device choice.
- `GustRecorder.swift`: engine, transcript, and "may have been sent" mark on each draft, with the rules that protect them.
- `GustPlugin.swift`: download, transcribe, and switch-to-cloud calls; local audio cannot be uploaded.
- `TinyASR.xcframework`: built by `scripts/ios/build-tinyasr.sh` from a pinned commit.

### Web and shared interface
- `src/lib/speech/`: WASM engine, worker, verified pack store, waiting transcripts.
- Settings: backup switch, vocabulary editor, device speech, offline choice, downloads, and licenses.
- Capture: engine used, waiting transcripts, retry, and "Use cloud instead".
- Fixed on the way: captures made offline used to pause inside the app instead of being saved with a clear message, because React Query pauses mutations while offline. Ogg recordings are now labelled Ogg instead of WebM.

## Differences From the Plan
- The public web app was retired on 2026-12-18, so the browser work only reaches the local web app today.
- Model files are downloaded from a pinned Hugging Face revision and hash-checked. They are not hosted by Gust.
- Browsers cannot decode recorded audio inside a worker. The browser decodes it off the main thread, and recognition runs in the worker.
- Apple's recognizers ignored the vocabulary in tests, on both `SpeechTranscriber` and `DictationTranscriber`.

## Verification
- Backend suite and lint, frontend suite, lint, both builds, and `sync:ios` (needs Node 24) pass.
- `quality:fallow` already failed before this work. It now reports 37 complex functions, down from 39, and the same 5 older dead-code items.
- Migration `0001` to `0022` ran on a throwaway Postgres 17.
- `swiftc -parse` passes, and the whole app type-checks against the real Capacitor sources through Mac Catalyst.
- The shipped Swift engine code ran on a Mac with `.m4a` samples: download, cancel, verification, damaged pack, silence, TinyASR, and Apple Speech. Seventeen draft-rule checks also passed.
- The same browser journey passed in Chrome, WebKit (Safari's engine), and Firefox, using the production build, a fake API, and injected speech: model download, cancel, local capture, offline transcript, failed send and retry with the same ID, evicted model, and explicit cloud switch. No audio left the browser until the switch. WebKit records `audio/mp4`, the others `audio/webm`.
- Firefox exposed a real bug, now fixed with a test: the download waited for the answer to Firefox's storage prompt, so it sat at 0% and ignored Cancel.
- The Makefile stack was started from a clean clone. Postgres migrated to `0022`, and the live API was checked for sign-in, CSRF, validation, saved words, a retried offline transcript (one capture), and clear errors without provider keys.
- `.github/workflows/ios.yml` builds the app with Xcode, unsigned, for iPhone and for the simulator with `TinyASR.xcframework` linked, then starts it in a simulator. Both builds and the launch check passed on commit `749a83f`. The check proves the app opens and stays open, not that dictation works on a device.

## Still Pending
These need hardware, credentials, or a release decision:
- Physical iPhone: airplane mode with installed files, lock-screen recording and background upload, phone-call interruption, denied microphone, memory on an older iPhone.
- A live OpenRouter backup call, and vocabulary in a live ElevenLabs call. Provider tests use doubles.
- Accuracy with the owner's real voice. The samples were synthetic speech.

## Release
2027-01-01, commit `ed4b9bf`:
- Took a production database backup first. It was restored into a throwaway Postgres, and `0022` ran on that copy without losing rows.
- CI passed on the commit, then `main` was fast-forwarded. The backend deployed and migrated to `0022_voice_settings`. The RLS check passed with the runtime role.
- `task-reminder-cron` was deployed manually, and its next scheduled run was clean.
- A signed build was installed over the existing app on the owner's iPhone. It opened and loaded and saved voice settings against production.
- `LOCAL_SPEECH_ENABLED=true` was set on `backend` at 16:10 EST at the owner's request.

## Follow-up From the First Real Capture
The first recording from the new build used ElevenLabs Scribe v3 in one request, with duration and cost recorded. It showed two problems, both fixed on 2027-01-01:
- Closing the review sheet with unapproved tasks asked the server to complete the capture, which it refused with `409`. The app now says the tasks are waiting in Review and sends nothing. The old tests missed this because their fake server accepted the request.
- ElevenLabs wrote "[music playing]" into the transcript. `tag_audio_events` is now `false`.
