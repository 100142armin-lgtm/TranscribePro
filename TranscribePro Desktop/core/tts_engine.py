import asyncio
import io
import locale
import os
import re
import subprocess
import sys
import tempfile
import wave
from contextlib import aclosing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from loguru import logger
from config import settings
from core.database import google_tts_characters, reserve_google_tts_characters
from core.tts_openai import (
    OPENAI_TTS_SAMPLE_RATE,
    TTSUnavailable,
    stream_openai_pcm,
    synthesize_openai_wav,
)


# Offline neural voice packs (downloaded once into MODELS_DIR/tts, 100% offline thereafter).
# k2-fsa ships each bundle as a single tar.bz2 with model, tokens, and phonemizer data inside.
SHERPA_TTS_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/"
    "vits-melo-tts-zh_en.tar.bz2"
)
SHERPA_PIPER_VOICES = {
    "pt-pt": {
        # European Portuguese (pt-PT) female high-quality voice (default), aligned with African Portuguese.
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-piper-pt_PT-dii-high.tar.bz2",
        "min_bytes": 40_000_000,
        "label": "Sherpa offline European Portuguese female voice — Dii (pt-PT, ~95 MB)",
    },
    "pt-br": {
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-piper-pt_BR-dii-high.tar.bz2",
        "min_bytes": 40_000_000,
        "label": "Sherpa offline Brazilian Portuguese female voice — Dii (pt-BR, ~95 MB)",
    },
    "pt": {
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-piper-pt_PT-dii-high.tar.bz2",
        "min_bytes": 40_000_000,
        "label": "Sherpa offline European Portuguese female voice — Dii (pt-PT, ~95 MB)",
    },
    "fr": {
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-piper-fr_FR-siwis-medium.tar.bz2",
        "min_bytes": 40_000_000,
        "label": "Sherpa offline French voice (fr-FR, ~64 MB)",
    },
    "es": {
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-piper-es_ES-davefx-medium.tar.bz2",
        "min_bytes": 40_000_000,
        "label": "Sherpa offline Spanish voice (es-ES, ~64 MB)",
    },
    "de": {
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-piper-de_DE-thorsten-medium.tar.bz2",
        "min_bytes": 40_000_000,
        "label": "Sherpa offline German voice (de-DE, ~64 MB)",
    },
    "it": {
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-piper-it_IT-paola-medium.tar.bz2",
        "min_bytes": 40_000_000,
        "label": "Sherpa offline Italian voice (it-IT, ~64 MB)",
    },
}

SHERPA_MALE_PIPER_VOICES = {
    "pt-pt": {
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-piper-pt_PT-tugao-medium.tar.bz2",
        "min_bytes": 40_000_000,
        "label": "Sherpa offline European Portuguese male voice — Tugão (pt-PT, ~64 MB)",
    },
    "pt": {
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-piper-pt_PT-tugao-medium.tar.bz2",
        "min_bytes": 40_000_000,
        "label": "Sherpa offline European Portuguese male voice — Tugão (pt-PT, ~64 MB)",
    },
    "pt-br": {
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-piper-pt_BR-faber-medium.tar.bz2",
        "min_bytes": 40_000_000,
        "label": "Sherpa offline Brazilian Portuguese male voice — Faber (pt-BR, ~64 MB)",
    },
}

SHERPA_NAMED_VOICES = {
    "pt_pt_dii": SHERPA_PIPER_VOICES["pt-pt"],
    "pt_br_dii": SHERPA_PIPER_VOICES["pt-br"],
    "pt_pt_tugao": SHERPA_MALE_PIPER_VOICES["pt-pt"],
    "pt_br_faber": SHERPA_MALE_PIPER_VOICES["pt-br"],
    "pt_pt_miro": {
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-piper-pt_PT-miro-high.tar.bz2",
        "min_bytes": 40_000_000,
        "label": "Sherpa offline European Portuguese male voice — Miro (pt-PT, ~95 MB)",
    },
    "pt_br_miro": {
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-piper-pt_BR-miro-high.tar.bz2",
        "min_bytes": 40_000_000,
        "label": "Sherpa offline Brazilian Portuguese male voice — Miro (pt-BR, ~95 MB)",
    },
}
SHERPA_SUPPORTED_LANGUAGES = frozenset({"zh", "en", *SHERPA_PIPER_VOICES.keys()})
_SHERPA_TTS_CACHE = {}  # root_path -> OfflineTts instance (per-process)
EDGE_SAMPLE_RATE = 24000
GOOGLE_TTS_SAMPLE_RATE = 24000
GOOGLE_TTS_BLOCK_BYTES = GOOGLE_TTS_SAMPLE_RATE * 120 // 1000 * 2
FRENCH_EDGE_VOICE = "fr-FR-HenriNeural"


def google_tts_month() -> str:
    return datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m")


def google_tts_usage() -> dict:
    month = google_tts_month()
    return {"month": month, "used": google_tts_characters(month), "limit": settings.tts_google_monthly_limit}


def _is_french(language):
    return (language or "").lower().replace("_", "-").split("-")[0] == "fr"

# Default voices cover the console's target languages without a voice-list request per sentence.
EDGE_DEFAULT_VOICES = {
    "zh": "zh-CN-XiaoxiaoNeural", "en": "en-US-JennyNeural",
    "ja": "ja-JP-NanamiNeural", "ko": "ko-KR-SunHiNeural",
    "fr": "fr-FR-DeniseNeural", "de": "de-DE-KatjaNeural",
    "es": "es-ES-ElviraNeural", "ru": "ru-RU-SvetlanaNeural",
    "pt": "pt-PT-RaquelNeural", "pt-pt": "pt-PT-RaquelNeural",
    "pt-br": "pt-BR-FranciscaNeural", "it": "it-IT-ElsaNeural",
    "vi": "vi-VN-HoaiMyNeural", "th": "th-TH-PremwadeeNeural",
    "ar": "ar-SA-ZariyahNeural", "hi": "hi-IN-SwaraNeural",
    "id": "id-ID-GadisNeural", "ms": "ms-MY-YasminNeural",
    "tr": "tr-TR-EmelNeural", "nl": "nl-NL-ColetteNeural",
    "pl": "pl-PL-ZofiaNeural", "sv": "sv-SE-SofieNeural",
    "da": "da-DK-ChristelNeural", "fi": "fi-FI-NooraNeural",
    "no": "nb-NO-PernilleNeural", "nb": "nb-NO-PernilleNeural",
    "cs": "cs-CZ-VlastaNeural",
    "sw": "sw-TZ-RehemaNeural",
    "fil": "fil-PH-BlessicaNeural", "tl": "fil-PH-BlessicaNeural",
    "uk": "uk-UA-PolinaNeural", "ne": "ne-NP-HemkalaNeural",
    "ro": "ro-RO-AlinaNeural", "bg": "bg-BG-KalinaNeural",
    "my": "my-MM-NilarNeural", "hu": "hu-HU-NoemiNeural",
    "el": "el-GR-AthinaNeural", "sr": "sr-RS-SophieNeural",
    "sk": "sk-SK-ViktoriaNeural", "mn": "mn-MN-YesuiNeural",
    "he": "he-IL-HilaNeural", "iw": "he-IL-HilaNeural",
    "km": "km-KH-SreymomNeural", "lo": "lo-LA-KeomanyNeural",
    "hr": "hr-HR-GabrijelaNeural", "ka": "ka-GE-EkaNeural",
    "hy": "hy-AM-AnahitNeural", "lt": "lt-LT-OnaNeural",
}

# Console languages without a Microsoft Edge neural voice (use Gemini Live or OpenAI TTS).
EDGE_UNSUPPORTED_LANGUAGES = frozenset({"mg", "ht", "hmn"})


def _ensure_sherpa_tts_bundle() -> Path:
    from core.model_fetch import ensure_archive

    return ensure_archive(
        SHERPA_TTS_URL,
        subdir="tts",
        min_bytes=100_000_000,
        label="Sherpa neural voice pack vits-melo zh-en (~160 MB)",
    )


def _normalize_sherpa_lang(language: str | None) -> str:
    full = (language or "").replace("_", "-").strip().lower()
    if full in SHERPA_PIPER_VOICES:
        return full
    return full.split("-")[0]


def _resolve_sherpa_voice_spec(language: str | None, voice: str | None = None) -> dict | None:
    """Resolve the offline Piper bundle spec for a non-zh/en language and voice choice."""
    lang = _normalize_sherpa_lang(language)
    choice = (voice or getattr(settings, "tts_sherpa_voice", "female") or "female").strip().lower()
    if lang.startswith("pt") and choice in SHERPA_NAMED_VOICES:
        return SHERPA_NAMED_VOICES[choice]
    if choice == "male" and lang in SHERPA_MALE_PIPER_VOICES:
        return SHERPA_MALE_PIPER_VOICES[lang]
    return SHERPA_PIPER_VOICES.get(lang)


def _ensure_sherpa_tts_bundle_for_language(language: str | None = None, voice: str | None = None) -> Path:
    """Resolve and download the offline Sherpa neural voice pack for `language` and `voice`."""
    lang = _normalize_sherpa_lang(language)
    if not lang or lang in {"zh", "en"}:
        return _ensure_sherpa_tts_bundle()
    spec = _resolve_sherpa_voice_spec(language, voice)
    if not spec:
        raise TTSUnavailable(
            f"No offline Sherpa neural voice pack is available for language '{lang}'."
        )
    from core.model_fetch import ensure_archive

    return ensure_archive(
        spec["url"],
        subdir="tts",
        min_bytes=spec["min_bytes"],
        label=spec["label"],
    )


def _build_sherpa_tts(root: Path):
    """Create sherpa_onnx.OfflineTts from a melo/vits/piper bundle layout."""
    import sherpa_onnx

    config = sherpa_onnx.OfflineTtsConfig()
    # Real sherpa-onnx nests VITS under config.model.vits; keep fallback to config.vits for mocks.
    model_cfg = getattr(config, "model", config)
    vits = model_cfg.vits
    onnx_path = root / "model.onnx"
    if not onnx_path.is_file():
        onnx_candidates = sorted(root.glob("*.onnx"))
        if onnx_candidates:
            onnx_path = onnx_candidates[0]
    vits.model = str(onnx_path)
    for attr, rel in (("lexicon", "lexicon.txt"), ("tokens", "tokens.txt"),
                      ("dict_dir", "dict"), ("data_dir", "espeak-ng-data")):
        candidate = root / rel
        if candidate.exists():
            setattr(vits, attr, str(candidate))
    # sherpa-onnx parses rule_fsts as a comma-separated list of .fst paths (not semicolons).
    rule_fsts = ",".join(str(p) for p in sorted(root.glob("*.fst")))
    if rule_fsts:
        config.rule_fsts = rule_fsts
    if hasattr(model_cfg, "num_threads"):
        model_cfg.num_threads = 2
    if hasattr(model_cfg, "debug"):
        model_cfg.debug = 0
    tts = sherpa_onnx.OfflineTts(config)
    if tts is None or getattr(tts, "sample_rate", 0) <= 0:
        raise RuntimeError("sherpa-onnx rejected the voice bundle")
    return tts


class TTSManager:
    def __init__(self):
        # NOTE: SAPI COM objects are thread-affine (STA); nothing is cached
        # across threads — see _synthesize_sapi_sync.
        self._google_client = None
        self._google_client_lock = asyncio.Lock()

    async def close_google_client(self):
        if self._google_client is not None:
            await self._google_client.transport.close()
            self._google_client = None

    async def _get_google_client(self):
        import google.auth
        from google.cloud import texttospeech

        async with self._google_client_lock:
            if self._google_client is None:
                # This desktop app uses local ADC. Skip cloud metadata discovery on PCs without it.
                sdk_dir = os.environ.get("CLOUDSDK_CONFIG")
                if sdk_dir:
                    adc = Path(sdk_dir)
                elif os.name == "nt" and "APPDATA" in os.environ:
                    adc = Path(os.environ["APPDATA"]) / "gcloud"
                else:
                    adc = Path.home() / ".config" / "gcloud"
                has_adc = (adc / "application_default_credentials.json").is_file()
                if not os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") and not has_adc:
                    raise TTSUnavailable("Sign in to Google Cloud with gcloud auth application-default login, then set the quota project.")
                credentials, _ = await asyncio.to_thread(
                    google.auth.default, scopes=["https://www.googleapis.com/auth/cloud-platform"]
                )
                self._google_client = texttospeech.TextToSpeechAsyncClient(
                    credentials=credentials,
                    client_options={"api_endpoint": "eu-texttospeech.googleapis.com"},
                )
        return self._google_client

    async def _google_pcm(self, text):
        from google.cloud import texttospeech as tts

        if settings.offline_mode:
            raise TTSUnavailable("Google voice requires online mode.")
        if not isinstance(text, str) or not text.strip():
            raise TTSUnavailable("Google voice requires text.")
        text = text.strip()
        if len(text.encode("utf-8")) > 5_000:
            raise TTSUnavailable("This line exceeds Google's 5,000-byte input limit.")

        voice_name = f"fr-FR-Chirp3-HD-{settings.tts_google_voice}"

        async def requests():
            yield tts.StreamingSynthesizeRequest(streaming_config=tts.StreamingSynthesizeConfig(
                voice=tts.VoiceSelectionParams(language_code="fr-FR", name=voice_name),
                streaming_audio_config=tts.StreamingAudioConfig(
                    audio_encoding=tts.AudioEncoding.PCM, sample_rate_hertz=GOOGLE_TTS_SAMPLE_RATE,
                ),
            ))
            yield tts.StreamingSynthesizeRequest(input=tts.StreamingSynthesisInput(text=text))

        responses = None
        try:
            async with asyncio.timeout(8):
                client = await self._get_google_client()
                # Count before sending, including requests that might have reached Google before failing.
                if not await asyncio.to_thread(
                    reserve_google_tts_characters, google_tts_month(), len(text), settings.tts_google_monthly_limit
                ):
                    raise TTSUnavailable("Google voice has reached the app's monthly character limit.")
                responses = await client.streaming_synthesize(requests=requests(), retry=None, timeout=30)
                frames = aiter(responses)
                first = await anext(frames, None)

            pending = b""
            sent_audio = False
            while first is not None:
                data = pending + first.audio_content
                complete = len(data) & ~1
                if complete:
                    sent_audio = True
                    yield data[:complete]
                pending = data[complete:]
                first = await anext(frames, None)
            if pending or not sent_audio:
                raise TTSUnavailable("Google voice returned incomplete or empty audio.")
        except TTSUnavailable:
            raise
        except Exception as exc:
            raise TTSUnavailable(f"Google voice unavailable ({type(exc).__name__}). Check Cloud sign-in, project and billing.") from exc
        finally:
            if responses is not None:
                responses.cancel()

    async def _stream_google_pcm(self, text):
        import numpy as np

        async with aclosing(self._google_pcm(text)) as frames:
            async for data in frames:
                for start in range(0, len(data), GOOGLE_TTS_BLOCK_BYTES):
                    block = data[start:start + GOOGLE_TTS_BLOCK_BYTES]
                    yield np.frombuffer(block, dtype="<i2").astype(np.float32) / 32768

    async def _synthesize_google(self, text, language):
        if not _is_french(language):
            raise TTSUnavailable("This Google voice is for French.")
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav:
            wav.setparams((1, 2, GOOGLE_TTS_SAMPLE_RATE, 0, "NONE", "not compressed"))
            async with aclosing(self._google_pcm(text)) as frames:
                async for data in frames:
                    wav.writeframesraw(data)
        return buf.getvalue(), "audio/wav"

    # Edge TTS can hang indefinitely if the remote endpoint stalls (we have
    # seen this in the wild when the Microsoft streaming server returns a
    # 200 with no body and never closes the connection). Cap the synthesis
    # with a generous but finite timeout so a stuck TTS does not pin a
    # pipeline worker forever.
    EDGE_TTS_TIMEOUT_S = 30.0

    def _edge_communicate(self, text, voice, language):
        try:
            import edge_tts
        except Exception as e:
            raise TTSUnavailable("Edge TTS is not installed. Run: pip install edge-tts") from e

        if not voice:
            full = (language or "").replace("_", "-").strip().lower()
            lang = full.split("-")[0]
            if lang in EDGE_UNSUPPORTED_LANGUAGES:
                raise TTSUnavailable(
                    f"Edge TTS does not provide a voice for language '{lang}'. "
                    "Use Gemini Live (gemini-4-live-translate) or OpenAI TTS for spoken output."
                )
            voice = settings.tts_voice_edge or EDGE_DEFAULT_VOICES["zh"]
            exact_default = EDGE_DEFAULT_VOICES.get(full)
            default = exact_default or EDGE_DEFAULT_VOICES.get(lang)
            if exact_default and "-" in full:
                # Honor explicit regional language selection (e.g. pt-PT vs pt-BR).
                if "-".join(voice.split("-")[:2]).lower() != "-".join(exact_default.split("-")[:2]).lower():
                    voice = exact_default
            elif default and voice.split("-")[0].lower() != default.split("-")[0].lower():
                voice = default
        return edge_tts.Communicate(text or "TranscribePro voice preview.", voice)

    async def _synthesize_edge(self, text, voice=None, language=None):
        path = ""
        try:
            communicate = self._edge_communicate(text, voice, language)
            fd, path = tempfile.mkstemp(suffix=".mp3")
            os.close(fd)
            await asyncio.wait_for(communicate.save(path), timeout=self.EDGE_TTS_TIMEOUT_S)
            with open(path, "rb") as f:
                data = f.read()
            if not data:
                raise TTSUnavailable("Edge TTS returned no audio.")
            return data, "audio/mpeg"
        except asyncio.TimeoutError as e:
            raise TTSUnavailable(f"Edge TTS synthesis timed out after {self.EDGE_TTS_TIMEOUT_S}s") from e
        except TTSUnavailable:
            raise
        except Exception as e:
            raise TTSUnavailable(f"Edge TTS synthesis failed: {e}") from e
        finally:
            if path:
                try:
                    os.remove(path)
                except OSError:
                    pass

    async def _stream_edge_pcm(self, text, language, voice=None):
        try:
            import av
            import numpy as np

            decoder = av.CodecContext.create("mp3", "r")
            resampler = av.AudioResampler(format="flt", layout="mono", rate=EDGE_SAMPLE_RATE)
            blocks, count, sent = [], 0, False
            events = self._edge_communicate(text, voice, language).stream()
            async with aclosing(events):
                while True:
                    try:
                        event = await asyncio.wait_for(anext(events), timeout=self.EDGE_TTS_TIMEOUT_S)
                    except StopAsyncIteration:
                        break
                    if event["type"] != "audio" or not event["data"]:
                        continue
                    for packet in decoder.parse(event["data"]):
                        for frame in decoder.decode(packet):
                            for pcm in resampler.resample(frame):
                                blocks.append(pcm.to_ndarray().reshape(-1))
                                count += pcm.samples
                                # 120 ms of audio amortizes writes and gives the output a small lead.
                                if count >= EDGE_SAMPLE_RATE * 0.12:
                                    sent = True
                                    yield np.concatenate(blocks)
                                    blocks, count = [], 0

            for packet in decoder.parse(None):
                for frame in decoder.decode(packet):
                    blocks.extend(pcm.to_ndarray().reshape(-1) for pcm in resampler.resample(frame))
            for frame in decoder.decode(None):
                blocks.extend(pcm.to_ndarray().reshape(-1) for pcm in resampler.resample(frame))
            blocks.extend(pcm.to_ndarray().reshape(-1) for pcm in resampler.resample(None))
            if blocks:
                yield np.concatenate(blocks)
            elif not sent:
                raise TTSUnavailable("Edge TTS returned no audio.")
        except Exception as exc:
            reason = str(exc) or type(exc).__name__
            raise TTSUnavailable(f"Edge TTS streaming failed: {reason}") from exc

    async def speak(self, text, language, engine, playback):
        if engine == "google":
            if settings.offline_mode:
                engine = "sherpa"
            elif _is_french(language):
                try:
                    return await playback.play_pcm_async(self._stream_google_pcm(text), GOOGLE_TTS_SAMPLE_RATE)
                except TTSUnavailable as exc:
                    logger.info("Google French voice unavailable before playback: {}", exc)
                try:
                    return await playback.play_pcm_async(
                        self._stream_edge_pcm(text, language, FRENCH_EDGE_VOICE), EDGE_SAMPLE_RATE
                    )
                except TTSUnavailable as exc:
                    logger.warning("French Henri voice unavailable before playback: {}", exc)
                    engine = "local"
            else:
                engine = "edge"
        if engine == "edge" and _is_french(language):
            try:
                return await playback.play_pcm_async(self._stream_edge_pcm(text, language), EDGE_SAMPLE_RATE)
            except TTSUnavailable as exc:
                logger.warning("French Edge audio unavailable before playback: {}", exc)
                engine = "local"
        if engine == "openai" and not settings.offline_mode:
            try:
                return await playback.play_pcm_async(self._stream_openai_pcm(text), OPENAI_TTS_SAMPLE_RATE)
            except TTSUnavailable as exc:
                logger.info("OpenAI TTS streaming unavailable, falling back to buffered synthesis: {}", exc)
        audio, _ = await self.synthesize(text, language=language, engine=engine)
        return await playback.play_async(audio)

    async def _stream_openai_pcm(self, text, voice=None):
        async for chunk in stream_openai_pcm(text, voice=voice):
            yield chunk

    async def _synthesize_openai(self, text, voice=None):
        return await synthesize_openai_wav(text, voice=voice)

    def _synthesize_sapi_sync(self, text, language=None):
        """Blocking SAPI synthesis — worker-thread ONLY (via asyncio.to_thread).
        COM objects are thread-affine (STA), so the SpVoice is created and
        released entirely within this call instead of being cached."""
        if sys.platform != "win32":
            raise TTSUnavailable("Windows SAPI voice is unavailable.")
        import pythoncom
        import win32com.client
        path = ""
        stream = None
        try:
            pythoncom.CoInitialize()
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            if language:
                requested = language.replace("-", "_").lower()
                requested = {"zh_hans": "zh_cn", "zh_hant": "zh_tw", "no": "nb"}.get(requested, requested)
                primary = requested.split("_")[0]
                match = None
                for token in voice.GetVoices():
                    names = [
                        locale.windows_locale.get(int(lcid, 16), "").lower()
                        for lcid in token.GetAttribute("Language").split(";")
                        if lcid.strip()
                    ]
                    if requested in names:
                        match = token
                        break
                    if match is None and "_" not in requested and any(name.split("_")[0] == primary for name in names):
                        match = token
                if match is None:
                    raise TTSUnavailable(f"No installed Windows voice for {language}. Install a matching voice or select another TTS engine.")
                voice.Voice = match
            fd, path = tempfile.mkstemp(suffix=".wav")
            os.close(fd)

            stream = win32com.client.Dispatch("SAPI.SpFileStream")
            audio_format = win32com.client.Dispatch("SAPI.SpAudioFormat")
            audio_format.Type = 18
            stream.Format = audio_format
            stream.Open(path, 3, False)
            voice.AudioOutputStream = stream
            voice.Speak(text or "TranscribePro voice preview.")
            stream.Close()

            with open(path, "rb") as f:
                data = f.read()
            logger.info(f"SAPI TTS preview synthesized ({len(data)} bytes).")
            if not data.startswith(b"RIFF"):
                raise TTSUnavailable("Windows SAPI returned invalid audio.")
            return data, "audio/wav"
        except Exception as e:
            logger.error(f"SAPI5 synthesis error: {e}")
            if isinstance(e, TTSUnavailable):
                raise
            raise TTSUnavailable(f"Windows SAPI synthesis failed: {e}") from e
        finally:
            try:
                if stream:
                    stream.Close()
            except Exception:
                pass
            if path:
                try:
                    os.remove(path)
                except OSError:
                    pass
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass

    @staticmethod
    def _synthesize_macos_voice(text, language):
        import soundfile as sf

        try:
            args = ["/usr/bin/say"]
            if language:
                locale_name = language.lower().replace("-", "_")
                primary = locale_name.split("_")[0]
                result = subprocess.run([*args, "-v", "?"], capture_output=True, check=True, timeout=10)
                voices = []
                for line in result.stdout.decode("utf-8").splitlines():
                    match = re.match(r"^(.+?)\s+([a-z]{2,3}[_-][A-Z]{2})\s+#", line)
                    if match and match[2].lower().replace("-", "_").split("_")[0] == primary:
                        voices.append((match[1].strip(), match[2].lower().replace("-", "_")))
                if not voices:
                    raise TTSUnavailable(f"No installed macOS voice for {language}.")
                voice = next((name for name, tag in voices if tag == locale_name), voices[0][0])
                args.extend(["-v", voice])
            with tempfile.TemporaryDirectory() as directory:
                audio = Path(directory) / "speech.aiff"
                subprocess.run([*args, "-o", str(audio)], input=text.encode("utf-8"),
                               capture_output=True, check=True, timeout=45)
                samples, rate = sf.read(audio, dtype="float32")
                if not len(samples):
                    raise TTSUnavailable("The macOS voice returned no audio.")
                output = io.BytesIO()
                sf.write(output, samples, rate, format="WAV", subtype="PCM_16")
                return output.getvalue(), "audio/wav"
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            raise TTSUnavailable(f"macOS voice synthesis failed: {exc}") from exc

    async def _synthesize_sapi(self, text, language=None):
        # Speak() blocks for seconds — running it on the event loop froze the
        # WS heartbeat and every API route. Delegate to a worker thread.
        if sys.platform == "darwin":
            return await asyncio.to_thread(self._synthesize_macos_voice, text, language)
        if language is None:
            return await asyncio.to_thread(self._synthesize_sapi_sync, text)
        return await asyncio.to_thread(self._synthesize_sapi_sync, text, language)

    async def _synthesize_sherpa(self, text, voice=None, language=None):
        """Fully offline neural synthesis via sherpa-onnx (melo zh/en + Piper multi-language)."""
        lang = _normalize_sherpa_lang(language)
        if lang and lang not in SHERPA_SUPPORTED_LANGUAGES:
            raise TTSUnavailable(
                f"No offline Sherpa neural voice pack is available for language '{lang}'."
            )
        try:
            import numpy as np
            import soundfile as sf
        except Exception as e:
            raise TTSUnavailable("soundfile/numpy are required for Sherpa TTS") from e

        def _run_sync():
            if voice:
                try:
                    root = _ensure_sherpa_tts_bundle_for_language(language, voice)
                except TypeError:
                    root = _ensure_sherpa_tts_bundle_for_language(language)
            else:
                root = _ensure_sherpa_tts_bundle_for_language(language)
            key = str(root.resolve())
            tts = _SHERPA_TTS_CACHE.get(key)
            if tts is None:
                logger.info(f"[tts] loading Sherpa neural voice from {root} ...")
                tts = _build_sherpa_tts(root)
                _SHERPA_TTS_CACHE[key] = tts
            payload = (text or "").strip() or "TranscribePro voice preview."
            audio = tts.generate(payload, sid=0, speed=1.0)
            samples = np.asarray(audio.samples, dtype=np.float32)
            if samples.size == 0:
                raise RuntimeError("synthesis produced no audio")
            buf = io.BytesIO()
            sf.write(buf, samples, int(audio.sample_rate), format="WAV")
            return buf.getvalue()

        try:
            data = await asyncio.to_thread(_run_sync)
            return data, "audio/wav"
        except TTSUnavailable:
            raise
        except Exception as e:
            raise TTSUnavailable(f"Sherpa neural TTS failed: {e}") from e

    async def synthesize(self, text, voice=None, language=None, engine=None):
        if engine == "google":
            # A Google preview must report Google errors, so the listener knows which voice they hear.
            return await self._synthesize_google(text, language)
        # Try the user's chosen engine first. If it raises TTSUnavailable
        # (network down, missing model, rate limit, edge_tts not installed,
        # OpenAI 5xx, etc.) fall through to the on-device Sherpa neural
        # voice, and finally to Windows SAPI. The two local fallbacks are
        # strictly better UX than returning 503 to the user, and they do
        # not leak data the way edge/openai might — they keep working
        # with no network at all.
        chain = self._resolve_chain(engine)
        last_error: TTSUnavailable | None = None
        for entry in chain:
            # Pass only the options each engine supports.
            import inspect
            try:
                params = inspect.signature(entry).parameters
            except (TypeError, ValueError):
                params = {}
            kwargs = {}
            if "voice" in params:
                kwargs["voice"] = voice
            if "language" in params:
                kwargs["language"] = language
            try:
                return await entry(text, **kwargs)
            except TTSUnavailable as exc:
                last_error = exc
                logger.warning(
                    f"[tts] engine {engine or 'local'} unavailable via "
                    f"{getattr(entry, '__name__', '?')}: {exc} ",
                    f"→ trying next fallback"
                )
                continue
        # All fallbacks exhausted. Re-raise the last failure so callers
        # can show a meaningful 503 with the original reason.
        assert last_error is not None
        raise last_error

    def _resolve_chain(self, engine):
        """Return the ordered list of synthesize functions to try."""
        if engine == "edge":
            return [self._synthesize_edge, self._synthesize_sherpa, self._synthesize_sapi]
        if engine == "openai":
            return [self._synthesize_openai, self._synthesize_sherpa, self._synthesize_sapi]
        if engine == "sherpa":
            return [self._synthesize_sherpa, self._synthesize_sapi]
        return [self._synthesize_sapi]


tts_manager = TTSManager()
