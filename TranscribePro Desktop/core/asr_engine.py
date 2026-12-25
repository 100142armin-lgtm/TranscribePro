import asyncio
import ctypes
import io
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit
from unicodedata import normalize

import numpy as np
from loguru import logger

from config import MODELS_DIR, settings
from core.provider_http import provider_post, provider_url
from core.zh_normalize import to_simplified


_CUDA_DLL_DIR_HANDLES: list[Any] = []
_CUDA_RUNTIME_PROBE_LOCK = threading.Lock()
_CUDA_RUNTIME_PROBE_RESULT: Optional[bool] = None
_CUDA_ERROR_TOKENS = (
    "cublas",
    "cudnn",
    "cufft",
    "cusparse",
    "cudart",
    "cuda",
    "nccl",
    "nvrtc",
    "cannot be loaded",
    "unsupported compute type",
    "out of memory",
)


def _is_cuda_runtime_error(exc: Exception) -> bool:
    msg = str(exc or "").lower()
    return any(tok in msg for tok in _CUDA_ERROR_TOKENS)


def _candidate_windows_cuda12_dirs() -> list[Path]:
    """Return trusted local directories that may ship cublas64_12.dll (e.g. Ollama / CUDA Toolkit)."""
    dirs: list[Path] = []
    local_app = os.environ.get("LOCALAPPDATA") or ""
    if local_app:
        ollama_lib = Path(local_app) / "Programs" / "Ollama" / "lib" / "ollama"
        dirs.append(ollama_lib / "cuda_v12")
        dirs.append(ollama_lib)
    program_files = os.environ.get("ProgramFiles") or r"C:\Program Files"
    cuda_root = Path(program_files) / "NVIDIA GPU Computing Toolkit" / "CUDA"
    if cuda_root.is_dir():
        try:
            for entry in sorted(cuda_root.iterdir(), reverse=True):
                if entry.is_dir() and entry.name.lower().startswith("v12."):
                    dirs.append(entry / "bin")
        except OSError:
            pass
    return dirs


def _probe_windows_cuda12_dlls() -> bool:
    """Verify cublas64_12.dll is loadable on Windows before CTranslate2 attempts CUDA inference."""
    global _CUDA_RUNTIME_PROBE_RESULT
    if os.name != "nt":
        return True
    with _CUDA_RUNTIME_PROBE_LOCK:
        if _CUDA_RUNTIME_PROBE_RESULT is not None:
            return _CUDA_RUNTIME_PROBE_RESULT
        try:
            ctypes.WinDLL("cublas64_12.dll")
            _CUDA_RUNTIME_PROBE_RESULT = True
            return True
        except OSError:
            pass
        for candidate in _candidate_windows_cuda12_dirs():
            try:
                if not candidate.is_dir() or candidate.is_symlink():
                    continue
                dll_path = candidate / "cublas64_12.dll"
                if not dll_path.is_file() or dll_path.is_symlink():
                    continue
                if hasattr(os, "add_dll_directory"):
                    _CUDA_DLL_DIR_HANDLES.append(os.add_dll_directory(str(candidate)))
                ctypes.WinDLL("cublas64_12.dll")
                logger.info(f"Registered CUDA 12 DLL directory for local ASR: {candidate}")
                _CUDA_RUNTIME_PROBE_RESULT = True
                return True
            except OSError:
                continue
        _CUDA_RUNTIME_PROBE_RESULT = False
        return False


ASR_PROVIDER_PROMPT_MAX_BYTES = 800
_GROQ_KNOWN_OUTROS = re.compile(
    r"(?:优优独播剧场|yoyotelevisionseriesexclusive|(?:请)?使用简体中文字幕)+"
)
_GROQ_BILINGUAL_OUTRO = re.compile(
    r"[优優]{2}[独獨]播[剧劇][场場][\s:：·—–\-]*"
    r"yoyo\s+television\s+series\s+exclusive[\s。.!！]*$",
    re.IGNORECASE,
)


def _strip_groq_outro(text: str) -> str:
    compact = "".join(char for char in to_simplified(normalize("NFKC", text)).casefold() if char.isalnum())
    if not compact or _GROQ_KNOWN_OUTROS.fullmatch(compact):
        return ""
    return _GROQ_BILINGUAL_OUTRO.sub("", text).strip()


def _groq_transcript(text: str, segments: Any) -> str:
    cleaned = _strip_groq_outro(text)
    if not cleaned or not isinstance(segments, list) or not segments:
        return cleaned
    if not all(isinstance(part, dict) and isinstance(part.get("text"), str) for part in segments):
        return cleaned
    # Only use segment-level filtering when it covers the returned transcript.
    combined = "".join(part["text"] for part in segments)
    if "".join(combined.split()) != "".join(text.split()):
        return cleaned

    kept = []
    changed = False
    for part in segments:
        original = part["text"].strip()
        line = _strip_groq_outro(original)
        no_speech = part.get("no_speech_prob")
        log_prob = part.get("avg_logprob")
        if (isinstance(no_speech, (int, float)) and 0.6 < no_speech <= 1
                and isinstance(log_prob, (int, float)) and log_prob < -1.0):
            line = ""
        changed |= line != original
        if line:
            kept.append(line)
    return _strip_groq_outro(" ".join(kept)) if changed else cleaned


def _bounded_provider_prompt(*parts: str) -> str:
    prompt = " ".join(part.strip() for part in parts if part and part.strip())
    return prompt.encode("utf-8")[:ASR_PROVIDER_PROMPT_MAX_BYTES].decode("utf-8", errors="ignore").rstrip(" ,")


def _normalize_whisper_language(language: Optional[str]) -> Optional[str]:
    """Map UI language codes to Whisper-accepted ISO-639-1 codes, or None for auto-detect."""
    raw = str(language or "").strip().lower().replace("_", "-")
    if not raw or raw == "auto":
        return None
    if raw.startswith("zh"):
        return "zh"
    primary = raw.split("-", 1)[0]
    if primary in ("fil", "tl"):
        return "tl"
    if primary == "iw":
        return "he"
    # Whisper's 99-language tokenizer omits Hmong; fall back to auto-detect instead of failing.
    if primary == "hmn":
        return None
    return primary


class ASRManager:
    # Cooldown after a local-model load failure: stop retrying the
    # download for this many seconds so a transient error (missing file,
    # disk full, corrupted ONNX) doesn't pin the daemon on every segment.
    # The user can still trigger a manual retry via Settings.
    LOCAL_LOAD_RETRY_COOLDOWN_S = 60.0

    def __init__(self):
        self._local_model = None
        self._local_model_key: Optional[tuple] = None
        self._local_model_device: str = "cpu"
        self._local_lock = threading.Lock()
        self._local_load_error: Optional[str] = None
        self._cuda_disabled: bool = False
        # Wall-clock time of the last failed load attempt, used to
        # backoff repeated retries. ``0.0`` means "never tried".
        self._local_load_failed_at: float = 0.0

    async def _transcribe_compatible(self, url, api_key, model, audio_data, sample_rate, language, provider, allow_empty=False):
        url = provider_url(url)
        import soundfile as sf
        from core.zh_normalize import asr_script_prompt, normalize_chinese_text, recognized_language
        wav_io = io.BytesIO()
        sf.write(wav_io, audio_data, sample_rate, format="WAV")
        data = {"model": model}
        is_groq = urlsplit(url).hostname == "api.groq.com"
        if is_groq:
            data["response_format"] = "verbose_json"
        whisper_lang = _normalize_whisper_language(language)
        if whisper_lang:
            # Whisper accepts ISO-639-1 codes such as bare `zh` and `tl`.
            data["language"] = whisper_lang
        from core.glossary import glossary_manager
        glossary_bits = glossary_manager.asr_hint(language) if settings.asr_cloud_glossary_hints else ""
        script_prompt = asr_script_prompt(language)
        prompt = _bounded_provider_prompt(script_prompt, glossary_bits)
        if prompt:
            data["prompt"] = prompt
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        files = {"file": ("speech.wav", wav_io.getvalue(), "audio/wav")}
        response = await provider_post(url, timeout=30.0, headers=headers, files=files, data=data)
        if response.status_code != 200:
            from core.errors import format_http_error
            raise RuntimeError(format_http_error(provider, response, "ASR"))
        result = response.json()
        detected = language if language and language != "auto" else recognized_language(result.get("language"))
        text = (result.get("text") or "").strip()
        if is_groq:
            cleaned = _groq_transcript(text, result.get("segments"))
            if not cleaned:
                if text:
                    logger.debug("Groq ASR discarded a silence or subtitle-credit result.")
                return "", detected, provider
            text = cleaned
        if not text and not allow_empty:
            raise RuntimeError(f"{provider} ASR returned no text.")
        # Product default: `zh` = Simplified Chinese
        text = normalize_chinese_text(text, detected)
        return text, detected, provider

    def _resolve_asr_profile(self):
        profile_id = settings.asr_provider_profile or settings.text_provider_profile
        return profile_id, settings.get_provider_profile(profile_id)

    def _asr_provider_ids(self):
        profiles = settings.provider_profiles if isinstance(settings.provider_profiles, list) else []
        valid = {
            str(profile.get("id"))
            for profile in profiles
            if isinstance(profile, dict) and profile.get("id")
        }
        configured_primary = str(settings.asr_provider_profile or settings.text_provider_profile or "")
        primary = configured_primary if configured_primary in valid else next(iter(valid), "")
        selected = settings.provider_failover_profiles if settings.provider_failover_enabled else []
        return [profile_id for profile_id in dict.fromkeys([primary, *selected]) if profile_id and profile_id in valid]

    async def _transcribe_profile(self, profile_id, audio_data, sample_rate, language, allow_empty=False):
        profile = settings.get_provider_profile(profile_id)
        base = str(profile.get("base_url", "")).rstrip("/")
        api_key = str(profile.get("api_key", "") or "").strip()
        model = self._default_model_for_engine(settings.get_provider_model(profile_id, "asr"))
        if not base or not model:
            raise RuntimeError("ASR provider Base URL or model is missing.")
        if not api_key:
            raise RuntimeError("ASR provider API key is missing.")
        return await self._transcribe_compatible(
            f"{base}/audio/transcriptions",
            api_key,
            model,
            audio_data,
            sample_rate,
            language,
            str(profile.get("name") or "provider"),
            allow_empty=allow_empty,
        )

    def _default_model_for_engine(self, profile_model: str) -> str:
        model = (profile_model or "").strip()
        if model:
            return model
        if settings.asr_engine == "groq_standard":
            return "whisper-large-v3"
        if settings.asr_engine == "groq_turbo":
            return "whisper-large-v3-turbo"
        return (settings.asr_openai_model or "whisper-1").strip() or "whisper-1"

    def _glossary_prompt(self) -> str:
        try:
            from core.glossary import glossary_manager
            hints = []
            seen = set()
            for term in glossary_manager.terms:
                candidates = (
                    (term.get("source"), term.get("target"))
                    if term.get("bidirectional")
                    else (term.get("source"),)
                )
                for phrase in candidates:
                    clean = (phrase or "").strip()
                    low = clean.lower()
                    if clean and low not in seen:
                        seen.add(low)
                        hints.append(clean)
            return ", ".join(hints)[:1000]
        except Exception:
            return ""

    def _prepare_audio(self, audio_data, sample_rate: int) -> tuple[np.ndarray, int]:
        audio = np.asarray(audio_data, dtype=np.float32).reshape(-1)
        if audio.size == 0:
            raise RuntimeError("ASR received empty audio.")
        # Peak normalize soft clips; leave silence alone.
        peak = float(np.max(np.abs(audio))) if audio.size else 0.0
        if peak > 1.0:
            audio = audio / peak
        target_sr = 16000
        if sample_rate and sample_rate != target_sr and audio.size > 1:
            duration = audio.size / float(sample_rate)
            target_len = max(1, int(round(duration * target_sr)))
            x_old = np.linspace(0.0, 1.0, num=audio.size, endpoint=False)
            x_new = np.linspace(0.0, 1.0, num=target_len, endpoint=False)
            audio = np.interp(x_new, x_old, audio).astype(np.float32)
            sample_rate = target_sr
        return audio, int(sample_rate or target_sr)

    def _faster_whisper_available(self) -> bool:
        try:
            import faster_whisper  # noqa: F401
            return True
        except Exception:
            return False

    def _ensure_local_model(self, *, retry=False):
        model_size = (settings.asr_local_model or "tiny").strip().lower() or "tiny"
        device = (settings.asr_local_device or "cpu").strip().lower() or "cpu"
        compute_type = (settings.asr_local_compute_type or "int8").strip().lower() or "int8"
        if device == "cpu" and compute_type in ("float16", "int8_float16"):
            compute_type = "int8"
        key = (model_size, device, compute_type, str(MODELS_DIR.resolve()))

        with self._local_lock:
            if self._local_model is not None and self._local_model_key == key:
                return self._local_model

            # If we recently failed to load this same model, refuse to
            # try again until the cooldown elapses. Without this the
            # pipeline wedges the audio thread on every segment while it
            # re-runs the failing download/import. The error is still
            # exposed via ``local_status()`` so the UI can show a
            # meaningful message and the user can force a retry by
            # changing the model selection.
            if (not retry and self._local_load_error
                    and key == self._local_model_key
                    and time.monotonic() - self._local_load_failed_at < self.LOCAL_LOAD_RETRY_COOLDOWN_S):
                raise RuntimeError(self._local_load_error)

            try:
                # hf-xet can stall indefinitely at 0 MB behind Windows proxies/VPNs.
                # Force standard HTTP downloads with a finite per-request timeout.
                os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
                os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "60")
                from faster_whisper import WhisperModel
            except Exception as exc:
                self._local_load_error = (
                    "faster-whisper is not installed. Run: pip install faster-whisper"
                )
                self._local_model_key = key
                self._local_load_failed_at = time.monotonic()
                raise RuntimeError(self._local_load_error) from exc

            MODELS_DIR.mkdir(parents=True, exist_ok=True)
            effective_device = device
            effective_compute = compute_type
            if effective_device == "cuda":
                if self._cuda_disabled or not _probe_windows_cuda12_dlls():
                    if not self._cuda_disabled:
                        logger.warning(
                            f"Local ASR CUDA 12 runtime (cublas64_12.dll) not available for '{model_size}'; "
                            "using CPU (int8) automatically."
                        )
                    self._cuda_disabled = True
                    effective_device = "cpu"
                    effective_compute = "int8"
                elif effective_compute in ("default", "float16"):
                    # int8 works reliably across older GTX 10/16 GPUs as well as RTX 20-50 GPUs.
                    effective_compute = "int8"

            logger.info(
                f"Loading local ASR model '{model_size}' "
                f"(device={effective_device}, compute_type={effective_compute}, dir={MODELS_DIR})"
            )
            try:
                self._local_model = WhisperModel(
                    model_size,
                    device=effective_device,
                    compute_type=effective_compute,
                    download_root=str(MODELS_DIR),
                )
                self._local_model_key = key
                self._local_model_device = effective_device
                self._local_load_error = None
                self._local_load_failed_at = 0.0
                logger.info(f"Local ASR model ready: {model_size} ({effective_device})")
                return self._local_model
            except Exception as exc:
                if effective_device == "cuda":
                    logger.warning(
                        f"Local ASR CUDA load failed for '{model_size}' ({exc}); "
                        "falling back to CPU (int8) automatically."
                    )
                    self._cuda_disabled = True
                    try:
                        self._local_model = WhisperModel(
                            model_size,
                            device="cpu",
                            compute_type="int8",
                            download_root=str(MODELS_DIR),
                        )
                        self._local_model_key = key
                        self._local_model_device = "cpu"
                        self._local_load_error = None
                        self._local_load_failed_at = 0.0
                        logger.info(f"Local ASR model ready on CPU fallback: {model_size}")
                        return self._local_model
                    except Exception as cpu_exc:
                        exc = cpu_exc
                self._local_model = None
                self._local_model_key = key  # remember which combo failed
                self._local_load_error = f"Failed to load local ASR model '{model_size}': {exc}"
                self._local_load_failed_at = time.monotonic()
                logger.error(self._local_load_error)
                raise RuntimeError(self._local_load_error) from exc

    def _transcribe_local_sync(self, audio_data, sample_rate: int, language: Optional[str]):
        from core.zh_normalize import asr_script_prompt, normalize_chinese_text
        audio, sr = self._prepare_audio(audio_data, sample_rate)
        lang = _normalize_whisper_language(language)
        glossary = self._glossary_prompt()
        script_prompt = asr_script_prompt(language)
        prompt_parts = [p for p in (script_prompt, glossary) if p]
        prompt = " ".join(prompt_parts)[:1000] or None

        parts: list[str] = []
        info = None
        for attempt in range(2):
            model = self._ensure_local_model()
            try:
                segments, info = model.transcribe(
                    audio,
                    language=lang,
                    task="transcribe",
                    vad_filter=False,
                    initial_prompt=prompt,
                    beam_size=1,
                    best_of=1,
                    condition_on_previous_text=False,
                )
                parts = []
                for segment in segments:
                    no_speech = getattr(segment, "no_speech_prob", None)
                    avg_logprob = getattr(segment, "avg_logprob", None)
                    if (
                        isinstance(no_speech, (int, float)) and 0.7 < no_speech <= 1.0
                        and isinstance(avg_logprob, (int, float)) and avg_logprob < -1.0
                    ):
                        continue
                    text = (getattr(segment, "text", None) or "").strip()
                    if text:
                        parts.append(text)
                break
            except Exception as exc:
                configured_cuda = (settings.asr_local_device or "").strip().lower() == "cuda"
                if attempt == 0 and not self._cuda_disabled and configured_cuda and _is_cuda_runtime_error(exc):
                    logger.warning(
                        f"Local ASR CUDA inference failed ({exc}); "
                        "switching to CPU (int8) and retrying this segment."
                    )
                    with self._local_lock:
                        self._cuda_disabled = True
                        self._local_model = None
                        self._local_model_key = None
                        self._local_model_device = "cpu"
                    continue
                raise
        text = " ".join(parts).strip()
        detected = getattr(info, "language", None) or lang or "en"
        provider_label = f"local:{settings.asr_local_model or 'tiny'}"
        if not text:
            # Silence / non-speech bursts triggered by VAD should be skipped quietly
            # just like cloud Groq ASR, rather than surfacing an error toast.
            logger.debug("Local ASR returned empty text for segment; skipping.")
            return "", detected, provider_label
        text = normalize_chinese_text(text, language or detected)
        return text, detected, provider_label

    async def _transcribe_local(self, audio_data, sample_rate=16000, language=None):
        return await asyncio.to_thread(self._transcribe_local_sync, audio_data, sample_rate, language)

    def local_status(self) -> dict[str, Any]:
        """Status for Settings UI — does not download models."""
        available = self._faster_whisper_available()
        model_size = settings.asr_local_model or "tiny"
        device = (settings.asr_local_device or "cpu").strip().lower() or "cpu"
        compute_type = (settings.asr_local_compute_type or "int8").strip().lower() or "int8"
        if device == "cpu" and compute_type in ("float16", "int8_float16"):
            compute_type = "int8"
        loaded = (
            self._local_model is not None
            and self._local_model_key is not None
            and self._local_model_key == (model_size.strip().lower(), device, compute_type, str(MODELS_DIR.resolve()))
        )
        return {
            "available": available,
            "engine": "faster-whisper",
            "model": model_size,
            "device": settings.asr_local_device or "cpu",
            "compute_type": settings.asr_local_compute_type or "int8",
            "loaded": loaded,
            "models_dir": str(MODELS_DIR),
            "error": None if available else "faster-whisper is not installed",
            "load_error": self._local_load_error,
        }

    async def transcribe(self, audio_data, sample_rate=16000, language=None, *, allow_empty=False):
        """Transcribe using local faster-whisper or a cloud OpenAI-compatible profile."""
        if settings.asr_engine == "local":
            return await self._transcribe_local(audio_data, sample_rate, language)

        if settings.offline_mode:
            raise RuntimeError(
                "Offline mode is on but ASR is not local. "
                "Open Settings → enable Offline mode again (pins faster-whisper), "
                "or set Speech Recognition to Local (faster-whisper)."
            )

        provider_ids = self._asr_provider_ids()
        if provider_ids:
            from core.errors import is_retryable_provider_error

            last_error = None
            for index, profile_id in enumerate(provider_ids):
                profile = settings.get_provider_profile(profile_id)
                try:
                    return await self._transcribe_profile(
                        profile_id, audio_data, sample_rate, language, allow_empty=allow_empty
                    )
                except Exception as exc:
                    last_error = exc
                    if index >= len(provider_ids) - 1 or not is_retryable_provider_error(exc):
                        raise
                    logger.warning(
                        f"ASR provider {profile.get('name') or profile_id} failed; "
                        f"trying failover provider {index + 2}/{len(provider_ids)}: {exc}"
                    )
            if last_error:
                raise last_error

        profile_id, profile = self._resolve_asr_profile()
        base = str(profile.get("base_url", "")).rstrip("/")
        api_key = str(profile.get("api_key", "") or "").strip()
        model = self._default_model_for_engine(settings.get_provider_model(profile_id, "asr"))

        # Last-resort legacy: old built-in Groq keys if no profile URL yet.
        if not base and settings.get_current_api_key():
            base = "https://api.groq.com/openai/v1"
            api_key = settings.get_current_api_key()
            model = self._default_model_for_engine("")
            logger.warning("ASR using legacy Groq keys; migrate to a provider profile in Settings → API.")

        if not base or not model:
            raise RuntimeError(
                "ASR provider is not configured. Add a provider with Base URL and ASR model in Settings → API, "
                "or switch to Local (faster-whisper)."
            )
        if not api_key:
            raise RuntimeError("ASR provider API key is missing. Edit the provider in Settings → API.")

        return await self._transcribe_compatible(
            f"{base}/audio/transcriptions",
            api_key,
            model,
            audio_data,
            sample_rate,
            language,
            str(profile.get("name") or "provider"),
            allow_empty=allow_empty,
        )


asr_manager = ASRManager()
