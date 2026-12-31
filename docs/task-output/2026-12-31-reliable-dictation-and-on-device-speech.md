# 2026-12-31 Reliable Dictation and On-device Speech

Implements [speech-recognition-plan.md](../speech-recognition-plan.md). Nothing was deployed, and no production settings or credentials changed.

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
- Fixed on the way: captures made offline used to pause inside the app instead of being saved with a clear message, because React Query pauses mutations while offline. Firefox recordings are now labelled Ogg instead of WebM.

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
- A headless Chrome run used the production build, a fake API, and a fake microphone: model download, local capture, offline transcript, failed send and retry with the same ID, evicted model, and explicit cloud switch. No audio left the browser until the switch.

## Still Pending
- Xcode was not available: `xcodebuild -list`, the unsigned Simulator build, and linking `TinyASR.xcframework` into the app.
- Physical iPhone: airplane mode with installed files, lock-screen recording and background upload, phone-call interruption, denied microphone, memory on an older iPhone.
- Safari and Firefox with the browser recognizer.
- Live ElevenLabs and OpenRouter calls. Provider tests use doubles.
- Accuracy with the owner's real voice. The samples were synthetic speech.
