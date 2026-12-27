"""Capture, audio framing, and error helpers for Gemini Live pipelines."""

import asyncio
from contextlib import suppress
from datetime import datetime
from uuid import uuid4

import numpy as np

from config import settings
from core.audio_capture import MAC_AUDIO, MAC_RECEIVE_DEVICE, ProcessAudioCapture, SystemAudioCapture
from core.diagnostics import redact_text
from core.echo_guard import create_receive_capture, create_send_capture
from core.gemini_live_protocol import GEMINI_LIVE_INPUT_RATE
from core.scenes import get_scene, normalize_scene
from core.session_resume import resolve_resumed_session
from core.zh_normalize import has_kana_in_chinese_source, normalize_chinese_text


def normalize_receive_source_text(source_text: str, source_lang: str) -> str:
    """Drop stray Japanese kana hallucinations on Chinese RECEIVE and normalize script."""
    if has_kana_in_chinese_source(source_text, source_lang):
        return ""
    return normalize_chinese_text(source_text, source_lang)


def build_gemini_glossary_prompt(source_lang: str, target_lang: str) -> str:
    """Format active glossary terms (newest-first, expanded Live budget) for Gemini Live."""
    from core.gemini_glossary_guard import format_live_glossary_prompt
    from core.glossary import glossary_manager

    # Iterate forward/bidirectional matches in reverse addition order so newly added terms take priority.
    terms = list(glossary_manager._language_terms(source_lang, target_lang))
    return format_live_glossary_prompt(list(reversed(terms)))


def create_gemini_capture(
    direction_value: str,
    device_id,
    process_id,
    *,
    mic_cls,
    process_cls,
    system_cls,
    receive_tts_enabled: bool = False,
):
    """Instantiate the 16 kHz capture stream matching receive/send routing."""
    if direction_value == "receive":
        return create_receive_capture(
            device_id,
            process_id,
            GEMINI_LIVE_INPUT_RATE,
            mic_cls=mic_cls,
            process_cls=process_cls,
            system_cls=system_cls,
            mac_audio=MAC_AUDIO,
            mac_receive_device=MAC_RECEIVE_DEVICE,
            default_monitor_device=settings.audio_monitoring_device,
            real_process_cls=ProcessAudioCapture,
            real_system_cls=SystemAudioCapture,
            receive_tts_enabled=receive_tts_enabled,
        )
    return create_send_capture(
        device_id, GEMINI_LIVE_INPUT_RATE, mic_cls=mic_cls, process_cls=process_cls, mac_audio=MAC_AUDIO,
    )


def emit_gemini_pipeline_error(direction_value: str, code: str, message: str) -> None:
    """Emit a redacted Gemini Live error event to the frontend WebSocket."""
    from core.pipeline import translation_manager

    translation_manager.emit("error", {
        "direction": direction_value,
        "code": code,
        "message": redact_text(message),
    })


def push_latest_frame(queue: asyncio.Queue[bytes], pcm_bytes: bytes) -> None:
    """Enqueue an outgoing audio frame, dropping the oldest frame if full."""
    if queue.full():
        with suppress(asyncio.QueueEmpty):
            queue.get_nowait()
            queue.task_done()
    with suppress(asyncio.QueueFull):
        queue.put_nowait(pcm_bytes)


def compute_rms_level(samples: np.ndarray) -> float | None:
    """Return normalized RMS energy for capture volume meters."""
    with suppress(TypeError, ValueError, RuntimeError):
        return float(np.sqrt(np.mean(np.square(samples))))
    return None


def split_pcm16_chunks(
    accumulator: np.ndarray,
    samples: np.ndarray,
    chunk_size: int,
    encoder,
) -> tuple[np.ndarray, list[bytes]]:
    """Append samples and slice fixed-size PCM16LE frames."""
    flat = np.asarray(samples, dtype=np.float32).reshape(-1)
    updated = np.concatenate((accumulator, flat))
    frames: list[bytes] = []
    while updated.size >= chunk_size:
        frames.append(encoder(updated[:chunk_size]))
        updated = updated[chunk_size:]
    return updated, frames


async def cancel_background_task(task: asyncio.Task | None) -> None:
    """Cancel and await an optional asyncio task cleanly."""
    if task is None:
        return
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


def emit_capture_volume(loop, direction_value: str, samples: np.ndarray) -> None:
    """Schedule a throttled RMS volume event on the asyncio event loop."""
    from core.pipeline import translation_manager

    level = compute_rms_level(samples)
    if level is None:
        return
    with suppress(RuntimeError):
        loop.call_soon_threadsafe(translation_manager.emit, "volume", {"direction": direction_value, "value": level})


def emit_translation_event(
    direction_value: str,
    sentence_id: int,
    source_text: str,
    translated_text: str,
    is_final: bool,
    speaker_id: int,
    start_ms: int,
    end_ms: int,
    input_kind: str | None = None,
) -> None:
    """Emit a live subtitle translation event to connected frontend clients."""
    from core.pipeline import translation_manager

    payload = {
        "direction": direction_value,
        "sentence_id": sentence_id,
        "source_text": source_text,
        "text": translated_text,
        "is_final": is_final,
        "speaker_id": speaker_id,
        "start_ms": start_ms,
        "end_ms": end_ms,
    }
    if input_kind:
        payload["input_kind"] = input_kind
    translation_manager.emit("translation", payload)


class GeminiNoiseGate:
    """Suppresses low-energy ambient noise frames while keeping word tails via hangover."""

    def __init__(self, enabled: bool = False, threshold_rms: float = 0.008, hangover_chunks: int = 5):
        self.enabled = bool(enabled)
        self.threshold_rms = threshold_rms
        self.hangover_chunks = hangover_chunks
        self._remaining_hangover = 0

    def filter_chunk(self, samples: np.ndarray) -> np.ndarray:
        if not self.enabled or samples.size == 0:
            return samples
        rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float32))))
        if rms >= self.threshold_rms:
            self._remaining_hangover = self.hangover_chunks
            return samples
        if self._remaining_hangover > 0:
            self._remaining_hangover -= 1
            return samples
        return np.zeros_like(samples)


def build_gemini_live_client(
    *,
    client_cls,
    api_key: str,
    model: str,
    source_lang: str,
    target_lang: str,
    voice_name: str,
    strict_language: bool = True,
    low_vad: bool = False,
    on_transcript,
    on_audio,
    on_interrupted,
    on_turn_closed,
    on_error,
):
    """Instantiate a GeminiLiveClient with shared glossary and callback bindings."""
    return client_cls(
        api_key=api_key,
        model=model,
        source_lang=source_lang,
        target_lang=target_lang,
        glossary_prompt=build_gemini_glossary_prompt(source_lang, target_lang),
        voice_name=voice_name,
        strict_language=strict_language,
        low_vad=low_vad,
        on_transcript=on_transcript,
        on_audio=on_audio,
        on_interrupted=on_interrupted,
        on_turn_closed=on_turn_closed,
        on_error=on_error,
    )


async def close_gemini_live_client(client, *, send_audio_end: bool = False) -> None:
    """Safely close a GeminiLiveClient instance during stop or recovery."""
    if client is None:
        return
    if send_audio_end:
        with suppress(Exception):
            await client.send_audio_stream_end()
    with suppress(Exception):
        await client.close()


def resolve_gemini_session_identity(requested_resume_id: str | None, active_scene: str):
    """Build or resume Gemini Live session identity and timeline offset."""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    resumed = resolve_resumed_session(requested_resume_id) if requested_resume_id else None
    if resumed is not None:
        sid, sname, scene, offset_ms = resumed
        normalized_scene = normalize_scene(scene)
        return sid, sname or f"{get_scene(normalized_scene)['label']} {stamp}", normalized_scene, offset_ms, True
    normalized_scene = normalize_scene(active_scene)
    return f"{stamp}_{uuid4().hex}", f"{get_scene(normalized_scene)['label']} {stamp}", normalized_scene, 0, False


def emit_gemini_session_ended(
    direction_value: str,
    session_id: str,
    session_name: str,
    scene: str,
    sentence_count: int,
    *,
    privacy_auto_stop: bool = False,
) -> None:
    """Emit the final session_ended lifecycle event."""
    from core.pipeline import translation_manager

    translation_manager.emit("session_ended", {
        "direction": direction_value, "session_id": session_id,
        "session_name": session_name, "scene": scene,
        "sentence_count": sentence_count, "dropped_segments": 0,
        "privacy_auto_stop": bool(privacy_auto_stop),
    })


class TypedGeminiSpeechSender:
    """Routes typed speech through either gemini-4-live or a dedicated companion client."""

    def __init__(self, build_client_fn):
        self._build_client = build_client_fn
        self._typed_client = None

    async def send(self, text: str, effective_model: str, main_client) -> None:
        # gemini-4-live-translate rejects/ignores clientContent text turns, so use gemini-4-live.
        if effective_model == "gemini-4-live":
            if main_client is not None:
                await main_client.send_text(text)
            return
        if self._typed_client is None:
            client = self._build_client("gemini-4-live")
            await client.start()
            self._typed_client = client
        try:
            await self._typed_client.send_text(text)
        except Exception:
            await close_gemini_live_client(self._typed_client)
            self._typed_client = None
            raise

    async def close(self) -> None:
        await close_gemini_live_client(self._typed_client)
        self._typed_client = None
