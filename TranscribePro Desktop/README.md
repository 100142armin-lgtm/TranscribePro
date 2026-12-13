# TranscribePro (BYO)

Real-time speech transcription and translation for **Windows**.  
This is the **open-source BYO** client: bring your own API keys and/or local engines.

The public Windows release has no account, subscription, checkout or app-managed
minutes. Configure speech recognition and translation providers under **Settings → API**.
API providers may charge for usage of your keys; local engines remain available.

## Quick start

```bash
npm ci
npm run prepare:python
npm run prepare:native
npm run dev
```

Electron starts the Python FastAPI daemon automatically.

After opening the app, add your provider Base URL, API key, text model and ASR model
in **Settings → API**, then run the connection checks. No shared keys are bundled.
Custom API and Ollama URLs must use HTTPS, or HTTP on localhost/127.0.0.1/[::1].
Remote LAN HTTP is blocked; use HTTPS on those servers. Local HTTP bypasses proxies.
For local operation, select faster-whisper for ASR and configure Ollama for translation.

### Quality gates

```bash
npm run typecheck
npm run smoke      # recommended before PRs / release
npm test           # full pytest via embedded Python runtime
```

## Build installer (Windows)

```bash
# Close any running TranscribePro / Electron first (avoids locked .runtime files)
npm run dist:byo
```

Output: `release/TranscribePro-Setup-<version>.exe`

Windows releases use `requirements-windows-py314.lock` (all exact versions and
SHA256 hashes), `requirements-bootstrap.lock` (pip and the zhconv build backend),
and the pinned Python.org embeddable archive. `requirements.txt` remains the
human-readable direct dependency list; editing it invalidates preparation until
the reviewed lock is regenerated with `.runtime/python314/python.exe -I scripts/lock-python.py`.
This command freezes the current environment; review its versions before using it
to approve upgrades. `zhconv` is the sole source distribution exception; its source
hash and setuptools backend are pinned. Build tools do not remain in the app runtime.

Native audio helpers are rebuilt from `native/sources.lock.json`, then packaged
with their source/compiler/SDK/binary provenance and upstream licenses. A cached
binary is reused only when its input fingerprint and SHA256 match. This fixes the
dependency/source inputs; it does not promise identical installer bytes across
different Windows SDK/compiler versions.

Docs:

- [docs/RELEASE.md](./docs/RELEASE.md) — version bump, tags, update URLs  
- [docs/RELEASE_SMOKE.md](./docs/RELEASE_SMOKE.md) — install checklist  

## Features

- Dual-stream console (receive system/process audio, send mic + TTS)
- ASR: OpenAI-compatible cloud **or** local **faster-whisper**
  - Optional **live partial captions** via sherpa-onnx streaming zipformer (zh-en, opt-in under Settings → Recordings & Audio; first use downloads ~180 MB)
- MT: provider profiles **or** **Ollama**; one-click provider presets (Groq / Cerebras / Gemini / OpenRouter / Ollama)
- TTS: **Edge** / **Google Chirp 3 HD (streaming French)** / OpenAI-compatible / **Sherpa offline (melo vits zh-en, no network)** / **Windows SAPI**
- VAD: adaptive energy (default) **or** **Silero neural** (auto / silero / energy in Settings)
- Speaker diarization (acoustic / optional sherpa-onnx neural ERes2Net / TitaNet)
- Offline mode: pins local ASR + Ollama + Sherpa-or-SAPI TTS
- **Post-session automation** (off by default): Meeting Brief, term candidates, DOCX / SRT / JSON exports, optional webhook push — see `automation_*` in Settings
- 3-step first-run onboarding (scene → device & languages → start)
- History, glossary, recordings + seek; History page surfaces brief and lets you download automation-produced DOCX / SRT
- Hotkeys apply immediately after save
- Help, diagnostics and source links without sign-in

## Google Chirp 3 HD French voice

1. Select or create a [Google Cloud project](https://console.cloud.google.com/projectselector2), link a billing account, and [enable Cloud Text-to-Speech](https://docs.cloud.google.com/text-to-speech/docs/get-started).
2. Install the [Google Cloud CLI](https://docs.cloud.google.com/sdk/docs/install-sdk#windows). In **Settings → Voice → Google Chirp 3 HD**, open **Google Cloud setup** and copy the PowerShell script. Paste it into PowerShell, enter your project ID, and finish signing in from the browser. The script can find the standard Windows installation even when `gcloud` is missing from PATH.

3. Restart TranscribePro, then choose **Settings → Voice → Google Chirp 3 HD**, pick a French voice, and select **Test**. Charon is the default.
4. In **Speak to others**, select **French** as the target and choose your playback device. For virtual audio, select the cable as the app's output and select the cable's recording endpoint as your meeting app's microphone.

The app counts submitted characters on this installation, including previews. The monthly limit defaults to 990,000 and can be edited in the voice settings. Enter 0 to pause Google synthesis. Usage resets at the start of the month in Pacific time. French live speech uses Edge Henri if the next request would exceed the limit. Google publishes a 1,000,000-character monthly free tier for Chirp 3 HD. Check Cloud Billing for usage from all projects and devices sharing the same billing account. [Google Cloud pricing](https://cloud.google.com/text-to-speech/pricing) · [Cloud billing tiers](https://docs.cloud.google.com/billing/docs/how-to/pricing-table)

## Local ASR (faster-whisper)

1. `npm run prepare:python` (Windows x64 / CPython 3.14, complete hash-locked dependencies)
2. Settings → Speech Recognition → **Local (faster-whisper)**
3. First run downloads the model into app data / `models/`

Status: `GET /api/asr/local-status`

Related local models (all lazy-downloaded, all stored under app data / `models/`):
- Sherpa streaming zipformer (zh-en, ~180 MB) — for live partial captions
- Sherpa ERes2Net / TitaNet speaker embeddings — when neural diarization is enabled
- Sherpa melo vits zh-en (~160 MB) — for offline neural TTS

## Offline mode

Settings → General → **Offline mode**

| Role | Engine |
|------|--------|
| ASR | faster-whisper |
| MT | Ollama (must be running) |
| TTS | **Sherpa (melo vits zh-en, ~160 MB bundle)** or Windows SAPI |

NLLB and Kokoro are **not** shipped. Cloud and Sherpa download paths require network only at first use of each model; once cached, all inference runs locally.

## Updates

Default check URL: GitHub Releases API for `100142armin-lgtm/TranscribePro`.

| Env | Purpose |
|-----|---------|
| `TRANSCRIBEPRO_GITHUB_REPO` | `owner/repo` |
| `TRANSCRIBEPRO_UPDATE_URL` | Full override URL |
| `TRANSCRIBEPRO_UPDATE_FEED` | electron-updater generic feed (packaged) |

## Runtime files (do not commit)

- `.env`
- `data/`, `logs/`, `recordings/`, `models/`
- `config/settings.json`
- `history.json*`, `stats.json`, `glossary.json`
- `.runtime/`, `release/`, `node_modules/`

Copy `.env.example` if you need env overrides.

## Stack

- React 18 + TypeScript + Vite
- Electron 44
- Python 3.14.10 (embedded) + FastAPI daemon on `127.0.0.1:18321` (WebSocket: `/ws/stream`)
- OpenAI-compatible providers / Ollama / faster-whisper / Edge TTS / **sherpa-onnx** (streaming ASR + speaker embeddings + offline TTS) / Windows SAPI

## Development

Three suites, run independently:

```bash
npm run typecheck     # checks the renderer and Electron main/preload
npm run test:unit     # vitest: pure-TS unit tests (errorMap, providerPresets, ...)
npm run test          # pytest: Python integration + regression (~100 tests)
npm run build         # vite + esbuild — ALWAYS run after touching electron/*.ts
```

First-run readiness now probes the configured ASR and translation inference
endpoints (a short request may consume provider quota). Local ASR must be
prepared first: Settings → Speech Recognition → Prepare / retry local model.
Preparation shows download/loading activity and reports failures; retry is
immediate. Byte progress and download cancellation are not provided yet.

`npm run dev` now runs `npm run build` first, so the unterminated-string
class of bug (esbuild compile error in `electron/main/*.ts`) surfaces at
dev startup, not at runtime.

## License

Apache-2.0 — see [../LICENSE](../LICENSE).
