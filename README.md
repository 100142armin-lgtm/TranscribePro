# TranscribePro

Open-source Windows app for real-time transcription and translation from your microphone or system audio. Use your own API provider or run speech recognition and translation locally with faster-whisper and Ollama.

**[Windows x64 releases](https://github.com/100142armin-lgtm/TranscribePro/releases)** · [Desktop documentation](TranscribePro%20Desktop/README.md)

To install on Windows, download the `TranscribePro-Setup-<version>.exe` file from the latest release and run it.

## Virtual audio cables for calls

- **Windows x64.** Extract the VB-CABLE ZIP, run `VBCABLE_Setup_x64.exe` as administrator, install the driver, and restart. Set your call app's output to `CABLE Input` and TranscribePro's receive device to `CABLE Output`. [Official VB-CABLE download](https://vb-audio.com/Cable/)
- **macOS (Apple Silicon).** Install BlackHole 16ch to hear the other party and 2ch to send translated audio. With Homebrew, run `brew install blackhole-2ch blackhole-16ch`. [Official BlackHole download](https://existential.audio/blackhole/download/?code=2015791001) · [BlackHole on GitHub](https://github.com/ExistentialAudio/BlackHole) · [macOS setup guide](docs/MACOS_INSTALL_GUIDE.md)

![TranscribePro console showing live French-to-English subtitles](docs/assets/live-subtitles-en.png)

## Features

- Bilingual live subtitles in the app or a floating window
- Speech-to-text, translation, and text-to-speech
- Local session history, searchable recordings, and recording favorites
- Custom glossaries and transcript export to TXT, SRT, JSON, or DOCX

## Screenshots

**Recordings** · Search, play, and favorite saved audio.

![Recordings library with starred favorites and receive and send filters](docs/assets/recordings-en.png)

**Glossary** · Save translations for recurring terms.

![Glossary with English and French term pairs and import and export controls](docs/assets/glossary-en.png)

## Run from source

Use Windows x64 and Node.js 22. The setup script installs the Python runtime.

```powershell
cd "TranscribePro Desktop"
npm ci
npm run prepare:python
npm run prepare:native
npm run dev
```

In the app, open **Settings → API** to configure your provider or local engines. Cloud providers may charge for usage.

The [Desktop guide](TranscribePro%20Desktop/README.md) covers setup, tests, and Windows packaging.

## Repository layout

- `TranscribePro Desktop/` — Windows app (Electron + React renderer, Python FastAPI daemon)
- `TranscribePro Live Extension/` — Chrome MV3 extension and its Fastify gateway

## Contributing

[Contribution guide](CONTRIBUTING.md) · [Security reporting](SECURITY.md) · [Apache 2.0 license](LICENSE)
