# Publishing TranscribePro (BYO)

The public release is BYO only: users add their own ASR and text-provider keys
in Settings → API, or use local engines. Account sign-in, subscriptions, checkout,
donation links and app-managed minute balances are removed from this release.
Provider API usage is subject to the user's own provider account.

Current version: **1.0.59**. Read the authoritative value from `package.json`,
`config.py` (`APP_VERSION`) and `src/shared/product.ts`; all three must match.
Upload the installer, `latest.yml`, `.exe.blockmap` and `SHA256SUMS.txt` together.
Run `.runtime\python314\python.exe -I scripts/verify-test-package.py release/<version>-byo` with the prepared
runtime to verify the actual bundled daemon, absent account/billing routes,
updater hashes and exclusion of runtime data. This check uses an isolated profile.

## 1.0.12 history

1.0.12 updates the embedded runtime to Python 3.14.10 and Electron 44.10.2,
refreshes reviewed dependency locks, redacts provider errors and full exception
chains before logging, migrates legacy profile keys out of plaintext JSON after
secure persistence succeeds, and restricts development daemon cleanup to the
project interpreter. Network directory paths are rejected with either separator.
Custom ASR, translation, TTS and Ollama endpoints require HTTPS or loopback HTTP.
Localhost is pinned to 127.0.0.1, plaintext loopback requests bypass environment
proxies, and provider redirects are not followed. Existing remote HTTP profiles
remain editable, but requests are blocked until their URLs use HTTPS.
See `../../docs/security-audit-2026-11-07/REPORT.md` for remaining findings and
the explicitly retained minimatch build-tool risk. Older installers are unchanged
and do not contain these security updates.

1.0.11 fixes Edge TTS integration using its MP3 output and upgrades edge-tts to
7.3.1 for the upstream HTTP 403 fix. Live speech selects a voice for all 24 console
target languages, preserving the preferred voice when its language matches.
Voice previews use a sample in the selected voice's language. No API key is
required; synthesis needs internet and sends text to Microsoft's service.
Synthetic Chinese, English and French online synthesis/decoding and French output
through the WASAPI virtual cable passed. This does not verify actual meeting
participant reception. Existing engine preferences are preserved.

1.0.10 fixes outgoing audio on WASAPI outputs using system sample-rate conversion
and initializes Windows COM within the playback worker. Live TTS now honors mute
and volume. Local SAPI synthesis and both WASAPI/MME virtual-cable routes were
verified with synthetic content. This does not verify a meeting participant's
actual audio reception, or availability of a voice for every target language.

1.0.9 keeps the free BYO release and improves caption recovery:

- New profiles default to energy VAD. Existing Silero profiles are preserved;
  sustained audible input without detected speech offers a switch-and-restart action.
- Original speech is displayed and saved before translation. Missing translations
  can be retried from History after stopping the session.
- Stop flushes the trailing speech and drains queued work for up to 60 seconds.
  A timeout reports incomplete subtitles while retaining saved originals/recordings.
- Summaries split into smaller requests after HTTP 413/context-size rejection,
  with bounded retries and separate translation/summary output budgets.

## Pre-flight

```powershell
# Close TranscribePro / Electron first (prevents locked .runtime DLLs)
npm run smoke
```

## Version bump

1. Update `package.json` → `version`
2. Update `package-lock.json` root/package version, `config.py` → `APP_VERSION` and `src/shared/product.ts` → `APP_VERSION` (keep in sync)
3. Commit: `chore: release vX.Y.Z`

## Tag release (CI)

```bash
git tag v1.0.1
git push origin v1.0.1
```

Workflow: `.github/workflows/desktop-release.yml`

- Builds Windows NSIS BYO
- Attaches `*.exe` (and yml/blockmap when present) to the GitHub Release
- Sets `VITE_GITHUB_REPO` from `github.repository` for in-app links

## Local package

```powershell
cd "TranscribePro Desktop"
npm ci
npm run dist:byo
# artifacts under release/
```

For an isolated unsigned test build, preserve the current published artifacts:

```powershell
npm run build:byo
npm run prepare:python
npm run prepare:native
npm run prepare:audio-ffmpeg
npx electron-builder --win nsis --x64 --publish never --config.directories.output=release/1.0.3
```

Python preparation verifies the official runtime SHA256 and both dependency hash
locks. Native preparation verifies pinned source hashes and records the compiler,
SDK and final helper hashes in the packaged `native/bin/build-provenance.json`.
The app runs modules through its portable `python.exe`; unused build-time console
launchers and Python bytecode caches are excluded from the installer.

Windows packages include the project's `LICENSE` and `NOTICE`. The About page
displays both offline. Audio-only FFmpeg preparation uses Git for Windows and a
hash-verified toolchain, relinks the pinned PyAV extensions to LGPL shared DLLs,
and omits the upstream wheel's DLLs from the installer. The matching FFmpeg
source archive, license and build recipe ship in `resources/licenses/ffmpeg`.

## Update checks

| Mechanism | Config |
|-----------|--------|
| Manual / About / Settings | `TRANSCRIBEPRO_UPDATE_URL` or default `https://api.github.com/repos/<owner>/<repo>/releases/latest` |
| Repo override | `TRANSCRIBEPRO_GITHUB_REPO=owner/repo` |
| electron-updater feed | `TRANSCRIBEPRO_UPDATE_FEED=https://…/` hosting `latest.yml` |

Default repo in open-source tree: `Kevinlabs26/TranscribePro` (override when forking).

Installed builds check 8 seconds after startup and every 6 hours while running.
Updates download in the background and appear in the main window. An active
recording or translation keeps the update in the banner until the session ends.
Once the download is ready, **Install and restart** opens the Windows installer.
The installer reopens TranscribePro after installation. **Later** keeps the
update available from the banner or a manual check. Closing the app leaves the
installer unlaunched. Concurrent checks share one request, and failed downloads
can be retried. Downgrades and prereleases are disabled.

The first launch after an upgrade shows the installed version once per local
profile. Fresh installs and subsequent launches of the same version skip it.

The bundled GitHub publish configuration is the default feed; no user setup or
token is needed for a public repository. Upload the newer version's installer,
`latest.yml`, and `.blockmap` together to a published release. A generic HTTPS
feed must host these same artifacts. Never distribute a repository write token.
`TRANSCRIBEPRO_UPDATE_URL` only controls the informational Python check, not the
installer feed. Custom installer feeds reject HTTP, embedded credentials, URL
fragments and production `file://` sources. Existing TLS, hash and configured
publisher-signature validation remain handled by electron-updater.

The local 1.0.4 test package is unsigned and is not published. Unit tests cover
the scheduler, retries, IPC trust and status recovery; an installed 1.0.3 → 1.0.4
download/install from a hosted feed remains to be verified in a disposable Windows
environment. See the [electron-builder v26 update documentation](https://www.electron.build/v26/docs/features/auto-update/).

## Smoke

1. `.\scripts\smoke-preflight.ps1` on the build machine  
2. Full list: [RELEASE_SMOKE.md](./RELEASE_SMOKE.md)
