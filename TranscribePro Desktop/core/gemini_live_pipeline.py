"""End-to-end Gemini Live simultaneous speech translation pipeline."""

import asyncio
from contextlib import suppress
from itertools import count
import time

from loguru import logger
import numpy as np

from config import settings
from core.audio_capture import AudioPlayback, MicrophoneCapture, ProcessAudioCapture, SystemAudioCapture
from core.echo_guard import (is_foreign_bleed_on_cjk_send, record_receive_turn_texts, should_duck_pipeline_capture, should_suppress_gemini_send_turn, should_suppress_receive_self_echo, start_capture_with_fallback)
from core.gemini_glossary_guard import schedule_receive_reconcile
from core.gemini_live_capture import (GeminiNoiseGate, TypedGeminiSpeechSender, build_gemini_live_client, cancel_background_task, close_gemini_live_client, create_gemini_capture, emit_capture_volume, emit_gemini_pipeline_error, emit_gemini_session_ended, emit_translation_event, normalize_receive_source_text, push_latest_frame, resolve_gemini_session_identity, split_pcm16_chunks)
from core.gemini_live_client import GeminiLiveClient, GeminiLiveError
from core.gemini_live_playback import GeminiLivePlaybackRelay
from core.gemini_live_protocol import float32_to_pcm16_bytes, resolve_effective_live_model, resolve_gemini_api_key
from core.gemini_strict_send import cleanup_strict_glossary_runtime, create_strict_send_for_pipeline
from core.history import history_manager
from core.privacy_guard import (
    ReceiveChineseGuard,
    ReceiveSilenceGuard,
    trigger_receive_privacy_auto_stop,
)
from core.recorder import AudioRecorder
from core.send_monitor import clean_send_monitor_source_text
from core.stats import stats_manager
from core.zh_normalize import normalize_chinese_text

_CHUNK_SAMPLES_16K = 1600  # 100 ms per realtimeInput audio frame.


class GeminiLivePipeline:
    """Real-time audio pipeline backed by Google Gemini Live BidiGenerateContent."""

    PARTIAL_EMIT_MIN_INTERVAL = 0.12

    def __init__(self, direction, source_lang="en", target_lang="zh", device_id=None,
                 output_device=None, process_id=None, *, sentence_ids=None, resume_session_id=None, receive_tts_enabled=False):
        self.direction = direction
        self.source_lang = source_lang
        self.target_lang = target_lang
        self.device_id = device_id
        self.process_id = process_id
        self.transcribe_only = False
        self.text_only = False
        self.output_selection = output_device
        self._sentence_ids = sentence_ids if sentence_ids is not None else count(1)
        self._requested_resume_session_id = (str(resume_session_id).strip() or None) if resume_session_id else None
        self._resumed = False
        self._timeline_offset_ms = 0
        self.playback = (AudioPlayback(output_device) if direction.value == "send" else
                         AudioPlayback(output_device or "system", role="receive") if receive_tts_enabled else None)
        self._relay = GeminiLivePlaybackRelay(self.playback, direction=direction.value) if self.playback else None
        self.capture, self.recorder, self.failed_translation_ids = None, AudioRecorder(), set()
        self._loop, self._start_time, self._timeline_start, self._scene = None, None, 0.0, "meeting"
        self._set_session_identity()
        self._sentence_id, self._stopping, self._stop_requested = 0, False, False
        self._last_volume_event_at = 0.0
        self._pcm_accumulator = np.zeros(0, dtype=np.float32)
        self._audio_send_queue, self._typed_send_queue, self._typed_pending = None, None, 0
        self._api_key, self._effective_model, self._voice_name = "", "", ""
        self._strict_language, self._low_vad, self._strict_glossary = True, False, False
        self._noise_gate = GeminiNoiseGate(enabled=False)
        self._live_client: GeminiLiveClient | None = None
        self._strict_send = None
        self._typed_sender = TypedGeminiSpeechSender(self._build_client)
        self._live_task: asyncio.Task | None = None
        self._typed_task: asyncio.Task | None = None
        self._bg_tasks: set[asyncio.Task] = set()
        self._turn_sentence_ids: dict[str, int] = {}
        self._turn_start_ms: dict[str, int] = {}
        self._suppressed_echo_turns: set[str] = set()
        self._last_partial_emit_at: dict[str, float] = {}
        self._chinese_guard: ReceiveChineseGuard | None = None
        self._silence_guard: ReceiveSilenceGuard | None = None
        self._privacy_stop_triggered: bool = False

    def _set_session_identity(self):
        self._session_id, self._session_name, self._scene, self._timeline_offset_ms, self._resumed = resolve_gemini_session_identity(self._requested_resume_session_id, getattr(settings, "active_scene", "meeting"))

    @property
    def has_pending_output(self) -> bool:
        return bool((self._relay and self._relay.speech_pending > 0) or self._typed_pending > 0)

    def queue_typed_speech(self, text: str) -> None:
        """Queue typed speech to be translated and spoken inside the live session."""
        if self._stopping or self._typed_send_queue is None:
            raise RuntimeError("Gemini Live pipeline is not running")
        clean_text = str(text or "").strip()
        if not clean_text:
            return
        self._typed_send_queue.put_nowait(clean_text)
        self._typed_pending += 1

    def _build_client(self, model_name: str):
        return build_gemini_live_client(
            client_cls=GeminiLiveClient, api_key=self._api_key, model=model_name,
            source_lang=self.source_lang, target_lang=self.target_lang, voice_name=self._voice_name,
            strict_language=self._strict_language, low_vad=self._low_vad,
            on_transcript=self._handle_transcript, on_audio=self._handle_translated_audio,
            on_interrupted=self._handle_interrupted, on_turn_closed=self._handle_turn_closed, on_error=self._handle_live_error,
        )

    def start(self):
        """Validate playback/key, start audio capture, and open Gemini Live session."""
        if self.playback: self.playback.check_device()
        api_key = resolve_gemini_api_key(settings)
        if not api_key: raise RuntimeError("Gemini Live mode requires a Google Gemini provider profile with an API key in Settings → API.")
        self._loop, self._start_time, self._timeline_start = asyncio.get_running_loop(), time.time(), time.monotonic()
        self._stopping, self._stop_requested = False, False
        self._privacy_stop_triggered = False
        if self.direction.value == "receive":
            self._chinese_guard = ReceiveChineseGuard(
                enabled=lambda: (not settings.offline_mode) and bool(settings.receive_chinese_privacy_guard),
                source_lang=self.source_lang,
            )
            # Unified 30s countdown silence guard runs in AppShell (RecordingSafetyGuard).
            self._silence_guard = None
        else:
            self._chinese_guard = None
            self._silence_guard = None
        self._set_session_identity()
        self._audio_send_queue = asyncio.Queue(maxsize=40)
        self._typed_send_queue = asyncio.Queue(maxsize=16) if self.direction.value == "send" else None
        self._typed_pending, self._api_key, self._voice_name = 0, api_key, settings.gemini_live_voice
        self._strict_language = bool(getattr(settings, "gemini_live_strict_language", True))
        self._strict_glossary = bool(getattr(settings, "gemini_live_strict_glossary", False))
        self._low_vad = bool(getattr(settings, "gemini_live_low_vad", False))
        self._noise_gate = GeminiNoiseGate(enabled=bool(getattr(settings, "gemini_live_noise_gate", False)))
        self._effective_model = resolve_effective_live_model(settings.gemini_live_model, self.source_lang, self.target_lang)
        self.capture = create_gemini_capture(self.direction.value, self.device_id, self.process_id, mic_cls=MicrophoneCapture, process_cls=ProcessAudioCapture, system_cls=SystemAudioCapture, receive_tts_enabled=bool(self.playback))
        if self.playback and getattr(self.capture, "filter_system_playback", False): self.playback.check_microphone_route(self.capture)
        self.capture.add_callback(self._on_capture_chunk)
        self.capture.add_callback(self._report_volume)
        if settings.auto_record:
            self.recorder.start_session(recording_type=self.direction.value, session_id=self._session_id)
            self.capture.add_callback(self.recorder.add_audio_chunk)
        self.capture = start_capture_with_fallback(self.capture, lambda: SystemAudioCapture(device_name=self.device_id or settings.audio_monitoring_device, sample_rate=GEMINI_LIVE_INPUT_RATE))
        use_strict_send = self.direction.value == "send" and self._strict_glossary
        self._strict_send = create_strict_send_for_pipeline(self) if use_strict_send else None
        self._live_client = None if use_strict_send else self._build_client(self._effective_model)
        self._live_task = self._loop.create_task(self._strict_send.start() if self._strict_send else self._run_live_session())
        if self._typed_send_queue is not None: self._typed_task = self._loop.create_task(self._run_typed_sender())
        logger.info("Gemini Live pipeline {} started (model={}).", self.direction.value, self._effective_model)

    async def _run_live_session(self):
        try:
            await self._live_client.start()
            while not self._stopping:
                pcm_bytes = await self._audio_send_queue.get()
                try:
                    await self._live_client.send_pcm16(pcm_bytes)
                finally:
                    self._audio_send_queue.task_done()
        except asyncio.CancelledError:
            raise
        except GeminiLiveError as exc:
            emit_gemini_pipeline_error(self.direction.value, "api_key" if exc.code == "auth" else "network", str(exc))
        except Exception as exc:
            emit_gemini_pipeline_error(self.direction.value, "unknown", str(exc))

    async def _run_typed_sender(self):
        if self._typed_send_queue is None:
            return
        try:
            while not self._stopping:
                text = await self._typed_send_queue.get()
                try:
                    if self._strict_send is not None:
                        await self._strict_send.handle_typed_text(text)
                    else:
                        await self._typed_sender.send(text, self._effective_model, self._live_client)
                except GeminiLiveError as exc:
                    emit_gemini_pipeline_error(self.direction.value, "api_key" if exc.code == "auth" else "network", str(exc))
                except Exception as exc:
                    emit_gemini_pipeline_error(self.direction.value, "network", str(exc))
                finally:
                    self._typed_pending = max(0, self._typed_pending - 1)
                    self._typed_send_queue.task_done()
        except asyncio.CancelledError:
            raise

    def _on_capture_chunk(self, samples: np.ndarray):
        if self._stopping or self._loop is None:
            return
        mute_echo = should_duck_pipeline_capture(self.direction.value, self.capture, self.playback)
        chunk = np.zeros_like(samples) if mute_echo else samples
        chunk = self._noise_gate.filter_chunk(chunk)
        if self._strict_send is not None:
            self._strict_send.feed_audio_chunk(chunk, self._loop)
            return
        self._pcm_accumulator, frames = split_pcm16_chunks(
            self._pcm_accumulator, chunk, _CHUNK_SAMPLES_16K, float32_to_pcm16_bytes,
        )
        for frame_bytes in frames:
            self._loop.call_soon_threadsafe(self._enqueue_audio, frame_bytes)

    def _enqueue_audio(self, pcm_bytes: bytes):
        if self._stopping or self._audio_send_queue is None:
            return
        push_latest_frame(self._audio_send_queue, pcm_bytes)

    def _drain_audio_send_queue(self):
        queue = self._audio_send_queue
        if queue is None:
            return
        while True:
            try:
                queue.get_nowait()
                queue.task_done()
            except asyncio.QueueEmpty:
                break

    def _trigger_privacy_auto_stop(self, reason: str, silence_minutes: int = 0):
        if self._privacy_stop_triggered or self._stopping:
            return
        self._privacy_stop_triggered = True
        self._stopping = True
        if self._loop is not None:
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is self._loop:
                self._drain_audio_send_queue()
            else:
                try:
                    self._loop.call_soon_threadsafe(self._drain_audio_send_queue)
                except RuntimeError:
                    pass
        logger.info("Gemini Live receive privacy auto-stop triggered (reason={})", reason)
        trigger_receive_privacy_auto_stop(self._loop, reason, silence_minutes=silence_minutes)

    def _report_volume(self, samples: np.ndarray):
        now = time.monotonic()
        if now - self._last_volume_event_at < 0.1 or self._loop is None or self._stopping:
            return
        self._last_volume_event_at = now
        if self.direction.value == "receive" and self._silence_guard is not None:
            try:
                rms = float(np.sqrt(np.mean(np.square(samples))))
                if self._silence_guard.observe_audio_level(rms, now=now):
                    self._trigger_privacy_auto_stop(
                        "silence_timeout",
                        silence_minutes=max(1, int(self._silence_guard.timeout_sec // 60)),
                    )
            except (TypeError, ValueError):
                pass
        emit_capture_volume(self._loop, self.direction.value, samples)

    def _ensure_sentence_id(self, turn_id: str) -> int:
        if turn_id not in self._turn_sentence_ids:
            self._sentence_id += 1
            self._turn_sentence_ids[turn_id] = next(self._sentence_ids)
            self._turn_start_ms[turn_id] = self._timeline_offset_ms + round(max(0.0, time.monotonic() - self._timeline_start) * 1000)
        return self._turn_sentence_ids[turn_id]

    def _handle_transcript(self, turn: dict, is_final: bool):
        turn_id = turn["turn_id"]
        sid = self._ensure_sentence_id(turn_id)
        source_text = turn.get("original_text") or turn.get("interim_text") or ""
        translated = normalize_chinese_text(turn.get("translated_text") or "", self.target_lang)
        if self.direction.value == "receive":
            source_text = normalize_receive_source_text(source_text, self.source_lang)
            if not is_final:
                if self._chinese_guard is not None:
                    is_cn_partial, should_stop = self._chinese_guard.observe_partial(source_text)
                    if is_cn_partial:
                        if should_stop:
                            self._finish_dropped_turn(turn_id)
                            self._trigger_privacy_auto_stop("chinese_detected")
                        return
            else:
                if self._silence_guard is not None and (source_text or translated):
                    self._silence_guard.mark_activity()
                if self._chinese_guard is not None:
                    is_cn, should_stop = self._chinese_guard.record_text(source_text)
                    if is_cn:
                        self._finish_dropped_turn(turn_id)
                        if should_stop:
                            self._trigger_privacy_auto_stop("chinese_detected")
                        return
            if should_suppress_receive_self_echo(source_text, self.source_lang, self.target_lang, self.playback):
                if is_final: self._finish_dropped_turn(turn_id)
                return
            record_receive_turn_texts(source_text, translated, self.playback, capture=self.capture, source_lang=self.source_lang)
        elif self.direction.value == "send":
            source_text = clean_send_monitor_source_text(source_text, translated, turn.get("input_kind"))
            if getattr(self.capture, "filter_system_playback", self.capture is None) and should_suppress_gemini_send_turn(
                turn_id, source_text, translated, turn.get("input_kind"), self._suppressed_echo_turns
            ):
                if self._relay: self._relay.interrupt()
                if is_final: self._drop_turn_state(turn_id, clear_suppressed=False)
                return
            if is_foreign_bleed_on_cjk_send(source_text, translated, self.source_lang, self.target_lang, turn.get("input_kind")):
                if is_final: self._finish_dropped_turn(turn_id)
                return
        start_ms = self._turn_start_ms.get(turn_id, self._timeline_offset_ms)
        end_ms = self._timeline_offset_ms + round(max(0.0, time.monotonic() - self._timeline_start) * 1000)
        speaker_id = 2 if self.direction.value == "send" else 1
        if is_final:
            self._finish_dropped_turn(turn_id)
            if source_text or translated:
                entry_id = history_manager.add(source_text=source_text, translated_text=translated, source_lang=self.source_lang, target_lang=self.target_lang, direction=self.direction.value, session_id=self._session_id, session_name=self._session_name, speaker_id=speaker_id, start_ms=start_ms, end_ms=end_ms, scene=self._scene)
                stats_manager.record_translation(source_text, translated)
                if self.direction.value == "receive" and self._strict_glossary and source_text and translated:
                    schedule_receive_reconcile(self._loop, self._bg_tasks, api_key=self._api_key, direction_value=self.direction.value, sentence_id=sid, entry_id=entry_id, source_text=source_text, translated_text=translated, source_lang=self.source_lang, target_lang=self.target_lang, speaker_id=speaker_id, start_ms=start_ms, end_ms=end_ms)
        if not is_final:
            now = time.monotonic()
            last_at = self._last_partial_emit_at.get(turn_id)
            if last_at is not None and (now - last_at) < self.PARTIAL_EMIT_MIN_INTERVAL:
                return
            self._last_partial_emit_at[turn_id] = now
        emit_translation_event(
            self.direction.value, sid, source_text, translated, is_final, speaker_id, start_ms, end_ms,
            input_kind=turn.get("input_kind"),
        )

    def _finish_dropped_turn(self, turn_id: str):
        self._drop_turn_state(turn_id)
        if self._relay: self._relay.finish_turn(turn_id)

    def _drop_turn_state(self, turn_id: str, *, clear_suppressed: bool = True):
        self._turn_sentence_ids.pop(turn_id, None)
        self._turn_start_ms.pop(turn_id, None)
        self._last_partial_emit_at.pop(turn_id, None)
        if clear_suppressed: self._suppressed_echo_turns.discard(turn_id)

    def _handle_translated_audio(self, pcm24k_bytes: bytes, turn_id: str):
        if not self._relay or self._stopping or turn_id in self._suppressed_echo_turns: return
        self._relay.enqueue_audio(pcm24k_bytes, turn_id, self._ensure_sentence_id(turn_id))

    def _handle_interrupted(self):
        if self._relay: self._relay.interrupt()

    def _handle_turn_closed(self, turn_id: str):
        self._drop_turn_state(turn_id)
        if self._relay: self._relay.finish_turn(turn_id)

    def _handle_live_error(self, code: str, message: str):
        emit_gemini_pipeline_error(self.direction.value, "api_key" if code == "auth" else "network", message)

    async def cancel_speech(self, *, announce=False):
        if self._relay: await self._relay.cancel_all(announce=announce, lock_future=True)

    async def interrupt_speech(self):
        if self._relay: await self._relay.cancel_all(announce=False, lock_future=False)

    async def set_live_captions(self, _enabled: bool) -> None: return

    async def stop(self):
        from core.pipeline import translation_manager

        if self._stop_requested:
            return
        self._stop_requested = True
        self._stopping = True
        translation_manager.emit("status", {"direction": self.direction.value, "status": "Stopping", "running": True})
        if self._start_time:
            stats_manager.d["total_usage_seconds"] += int(time.time() - self._start_time)
            stats_manager.save()
            self._start_time = None
        if self.capture:
            await asyncio.to_thread(self.capture.stop)
            self.capture = None
        if self.recorder.is_recording:
            self.recorder.stop_session()
        await cleanup_strict_glossary_runtime(self._bg_tasks, self._strict_send)
        self._strict_send = None
        await close_gemini_live_client(self._live_client, send_audio_end=not self._privacy_stop_triggered)
        self._live_client = None
        await self._typed_sender.close()
        await cancel_background_task(self._live_task)
        await cancel_background_task(self._typed_task)
        self._live_task, self._typed_task, self._typed_pending = None, None, 0
        await self.cancel_speech()
        emit_gemini_session_ended(
            self.direction.value,
            self._session_id,
            self._session_name,
            self._scene,
            self._sentence_id,
            privacy_auto_stop=self._privacy_stop_triggered,
        )
        logger.info("Gemini Live pipeline {} stopped.", self.direction.value)
