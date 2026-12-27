import asyncio
from contextlib import suppress
from dataclasses import dataclass
from enum import Enum
from itertools import count
from loguru import logger
import numpy as np
from config import settings
from core.audio_capture import MAC_AUDIO, MAC_RECEIVE_DEVICE, AudioPlayback, ProcessAudioCapture, SystemAudioCapture, MicrophoneCapture
from core.asr_streaming import PartialThrottle, create_streaming_asr
from core.zh_normalize import has_kana_in_chinese_source
from core.echo_guard import (
    RecentReceiveSpeechGuard,
    create_receive_capture,
    create_send_capture,
    record_receive_heard_text,
    record_receive_playback_text,
    should_duck_pipeline_capture,
    start_capture_with_fallback,
)
from core.vad import VADProcessor
from core.asr_engine import asr_manager
from core.mt_engine import mt_manager
from datetime import datetime
from uuid import uuid4
from core.recorder import AudioRecorder
from core.history import history_manager
from core.scenes import get_scene, normalize_scene
from core.session_resume import resolve_resumed_session
from core.speaker_diarization import speaker_diarizer
import time
from core.stats import stats_manager
from core.privacy_guard import ReceiveChineseGuard, trigger_receive_privacy_auto_stop

class PipelineDirection(Enum):
    RECEIVE = "receive"
    SEND = "send"


# Audio segments queue depth. 8 ~= 8 seconds at 1s/segment; a deeper queue
# would mask backpressure, a shallower one would drop more aggressively.
# Backlog drops are surfaced in the `dropped_segments` session_ended field.
SEGMENT_QUEUE_MAXSIZE = 8
SEND_MIN_SILENCE_SECONDS = 1.3
PIPELINE_DRAIN_TIMEOUT = 60.0
MAX_TYPED_SPEECH_CHARS = 500

@dataclass
class TranslationResult:
    source_text: str = ""
    translated_text: str = ""
    source_lang: str = ""
    target_lang: str = ""
    direction: PipelineDirection = PipelineDirection.RECEIVE
    is_final: bool = True
    sentence_id: int = 0
    speaker_id: int = 0


@dataclass(frozen=True)
class TypedSpeech:
    text: str
    ready_at: float


class TypedSpeechRejected(RuntimeError):
    pass


class AudioTranslationPipeline:
    def __init__(self, direction: PipelineDirection, source_lang="en", target_lang="zh", device_id=None, output_device=None, process_id=None, transcribe_only=False, *, text_only=False, sentence_ids=None, resume_session_id=None, receive_tts_enabled=False):
        self.direction = direction
        self.source_lang = source_lang
        self.target_lang = target_lang
        self.device_id = device_id
        self.process_id = process_id
        self.transcribe_only = transcribe_only
        self.text_only = text_only
        self.output_selection = output_device
        self._sentence_ids = sentence_ids
        self._requested_resume_session_id = (str(resume_session_id).strip() or None) if resume_session_id else None
        self._resumed = False
        self._timeline_offset_ms = 0
        if direction == PipelineDirection.SEND and not transcribe_only:
            self.playback = AudioPlayback(output_device)
        elif direction == PipelineDirection.RECEIVE and receive_tts_enabled and not transcribe_only:
            self.playback = AudioPlayback(output_device or "system", role="receive")
        else:
            self.playback = None
        
        self.capture = None
        self.vad = None
        self._loop = None
        self._start_time = None
        self._timeline_start = None
        self._scene = normalize_scene(getattr(settings, "active_scene", "meeting"))
        self._set_session_identity()
        self._sentence_id = 0
        self.recorder = AudioRecorder()
        self._queue = None
        self._worker = None
        self._speech_queue = None
        self._speech_worker = None
        self._speech_slot = asyncio.Event()
        self._speech_pending = 0
        self._typed_pending = 0
        self._speech_failed = 0
        self._virtual_cable_unavailable = False
        self._speech_cancelled = False
        self._speech_cancel_lock = asyncio.Lock()
        self._stopping = False
        self._draining = False
        # Live partial captions (opt-in tap; created in start()).
        self._streaming = None
        self._partial_throttle = PartialThrottle()
        # Cache the bound callback so add_callback and remove_callback see
        # the same object (bound methods create a fresh wrapper each access).
        self._feed_streaming_cb = self._feed_streaming
        # Backlog counters — surfaced in session_ended so the UI can tell the
        # user that segments were dropped (and not just silently lost).
        self._dropped_segments: int = 0
        self._last_drop_warning_at: float = 0.0
        self._last_volume_event_at: float = 0.0
        self._chinese_guard: ReceiveChineseGuard | None = None
        self._privacy_stop_triggered: bool = False

    def _set_session_identity(self):
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        resumed = resolve_resumed_session(self._requested_resume_session_id) if self._requested_resume_session_id else None
        if resumed is not None:
            sid, sname, scene, offset_ms = resumed
            self._session_id = sid
            self._scene = normalize_scene(scene)
            self._session_name = sname or f"{get_scene(self._scene)['label']} {stamp}"
            self._timeline_offset_ms = offset_ms
            self._resumed = True
        else:
            self._session_id = f"{stamp}_{uuid4().hex}"
            self._session_name = f"{get_scene(self._scene)['label']} {stamp}"
            self._timeline_offset_ms = 0
            self._resumed = False
        self.failed_translation_ids: set[int] = set()

    def start(self):
        if self.playback:
            self.playback.check_device()
        # ``get_event_loop`` is deprecated in 3.10+ and in 3.12+ raises a
        # DeprecationWarning when no loop is running in the main thread. We
        # always call start() from inside a coroutine (PipelineManager calls
        # start() from a running loop), so prefer ``get_running_loop``. The
        # fallback covers the rare case where start() is called outside one.
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = asyncio.get_event_loop_policy().get_event_loop()
        self._start_time = None if self.text_only else time.time()
        self._timeline_start = time.monotonic()
        self._stopping = False
        self._draining = False
        # Reset per-session counters so a stopped+restarted pipeline starts clean.
        self._dropped_segments = 0
        self._last_drop_warning_at = 0.0
        self._privacy_stop_triggered = False
        if self.direction == PipelineDirection.RECEIVE and not self.text_only:
            # Only guard Cloud receive sessions; Private Mode is 100% offline for internal meetings.
            self._chinese_guard = ReceiveChineseGuard(
                enabled=lambda: (not settings.offline_mode) and bool(settings.receive_chinese_privacy_guard),
                source_lang=self.source_lang,
            )
        else:
            self._chinese_guard = None
        # Stamp scene at start so mid-session setting changes don't split metadata
        self._scene = normalize_scene(getattr(settings, "active_scene", "meeting"))
        self._set_session_identity()
        self._queue = asyncio.Queue(maxsize=SEGMENT_QUEUE_MAXSIZE)
        # Backlog monitoring in Bug #5 (dropped_segments) covers sustained bursts.
        self._worker = self._loop.create_task(self._process_queue())

        if self.text_only:
            self._start_speech_worker()
            return
        
        if self.direction == PipelineDirection.RECEIVE:
            self.capture = create_receive_capture(
                self.device_id,
                self.process_id,
                16000,
                mic_cls=MicrophoneCapture,
                process_cls=ProcessAudioCapture,
                system_cls=SystemAudioCapture,
                mac_audio=MAC_AUDIO,
                mac_receive_device=MAC_RECEIVE_DEVICE,
                default_monitor_device=settings.audio_monitoring_device,
                real_process_cls=ProcessAudioCapture,
                real_system_cls=SystemAudioCapture,
                receive_tts_enabled=bool(self.playback),
            )
        else:
            self.capture = create_send_capture(
                self.device_id, 16000, mic_cls=MicrophoneCapture, process_cls=ProcessAudioCapture, mac_audio=MAC_AUDIO,
            )

        if self.playback and getattr(self.capture, "filter_system_playback", False):
            self.playback.check_microphone_route(self.capture)
            
        # Simultaneous-interpretation cadence:
        # - RECEIVE (listening to fast foreign speech): split on natural ~0.55s breath
        #   pauses and force-cut at 8s so captions keep up in real time.
        # - SEND (user speaking long sentences): honor the full vad_silence_duration (1.3s)
        #   so thoughtful pauses never chop the user's sentence mid-thought.
        if self.direction == PipelineDirection.RECEIVE:
            vad_silence = min(float(settings.vad_silence_duration), 0.55)
            vad_max_seg = 8.0
        else:
            vad_silence = (
                max(float(settings.vad_silence_duration), SEND_MIN_SILENCE_SECONDS)
                if self.playback else float(settings.vad_silence_duration)
            )
            vad_max_seg = 25.0

        vad_kwargs = dict(
            sample_rate=16000,
            chunk_size=480,
            on_speech_segment=self._on_speech_segment,
            min_silence_duration=vad_silence,
            on_warning=self._on_vad_warning,
        )
        try:
            self.vad = VADProcessor(**vad_kwargs, max_segment_seconds=vad_max_seg)
        except TypeError:
            self.vad = VADProcessor(**vad_kwargs)
        
        self.capture.add_callback(self._feed_vad)
        self.capture.add_callback(self._report_volume)

        # Live partial captions: second tap on the SAME stream. Purely
        # additive - final lines always come from the segment path.
        if getattr(settings, "asr_live_captions", False):
            self._streaming = create_streaming_asr(16000)
            if self._streaming.available:
                self.capture.add_callback(self._feed_streaming_cb)
                logger.info(f"[pipeline] live captions enabled ({self.direction.value})")
            else:
                logger.warning(
                    f"[pipeline] live captions unavailable: {self._streaming.last_error}"
                )
                self._streaming = None
        
        # Start recording session if auto_record is enabled (link wav to history session_id)
        if settings.auto_record:
            self.recorder.start_session(
                recording_type=self.direction.value,
                session_id=self._session_id,
            )
            self.capture.add_callback(self.recorder.add_audio_chunk)

        # Fresh speaker centroids per session (receive multi-speaker only).
        if self.direction == PipelineDirection.RECEIVE and settings.speaker_diarization_enabled:
            speaker_diarizer.configure(
                threshold=settings.speaker_similarity_threshold,
                backend=getattr(settings, "speaker_diarization_backend", "auto"),
                model_id=getattr(settings, "speaker_embedding_model", "eres2net_base"),
            )
            speaker_diarizer.reset()
            # Warm neural model on session start so first segment is not blocked as long.
            if speaker_diarizer.backend in ("auto", "neural"):
                try:
                    speaker_diarizer._ensure_neural()
                except Exception as exc:
                    logger.warning(f"Speaker neural warm-up skipped: {exc}")

        self.capture = start_capture_with_fallback(
            self.capture,
            lambda: SystemAudioCapture(
                device_name=self.device_id or settings.audio_monitoring_device,
                sample_rate=16000,
            ),
        )
        if self.playback:
            self._start_speech_worker()

        logger.info(f"Pipeline {self.direction.value} started successfully.")

    def _start_speech_worker(self):
        self._speech_queue = asyncio.Queue(maxsize=SEGMENT_QUEUE_MAXSIZE)
        self._speech_worker = self._loop.create_task(self._process_speech_queue())

    async def set_live_captions(self, enabled: bool) -> None:
        """Idempotently enable/disable the streaming-zipformer partial-caption
        tap on the live capture stream. Safe to call mid-session; never
        disturbs the primary VAD/ASR/MT path."""
        if self._stopping or self.capture is None:
            return
        want = bool(enabled)
        have = self._streaming is not None
        if want and not have:
            self._streaming = create_streaming_asr(16000)
            if self._streaming.available:
                try:
                    self.capture.add_callback(self._feed_streaming_cb)
                    logger.info(f"[pipeline] live captions enabled (mid-session, {self.direction.value})")
                except Exception as exc:
                    logger.warning(f"[pipeline] live captions: add_callback failed: {exc}")
                    self._streaming.close()
                    self._streaming = None
            else:
                logger.warning(
                    f"[pipeline] live captions unavailable: {self._streaming.last_error}"
                )
                self._streaming = None
        elif not want and have:
            try:
                self.capture.remove_callback(self._feed_streaming_cb)
            except Exception:
                pass
            try:
                self._streaming.close()
            except Exception:
                pass
            self._streaming = None
            self._partial_throttle.reset()
            logger.info(f"[pipeline] live captions disabled (mid-session, {self.direction.value})")

    async def stop(self):
        self._stopping = True
        self._draining = not self._privacy_stop_triggered
        status = {"direction": self.direction.value, "status": "Stopping", "running": not self.text_only}
        if self.direction == PipelineDirection.SEND:
            status.update(
                input_device=self.device_id or "mic:default",
                output_device=(self.playback.device_id or "default") if self.playback else None,
                text_only=self.text_only,
            )
        translation_manager.emit("status", status)
        if self._start_time:
            elapsed = int(time.time() - self._start_time)
            stats_manager.d["total_usage_seconds"] += elapsed
            # Mark the day as active so Stats heatmap is not empty when user only ran sessions
            # (ASR/MT counters still only increment on successful transcripts).
            if elapsed >= 1:
                try:
                    from datetime import date as _date
                    day = _date.today().isoformat()
                    daily = stats_manager.d.setdefault("daily_stats", {})
                    daily[day] = int(daily.get(day, 0) or 0) + 1
                    stats_manager.dirty = True
                except Exception:
                    pass
            stats_manager.save()
            self._start_time = None
        if self.capture:
            await asyncio.to_thread(self.capture.stop)
            self.capture = None
        if self.recorder.is_recording:
            self.recorder.stop_session()
        tail = []
        if self.vad:
            callback = self.vad.on_speech_segment
            self.vad.on_speech_segment = tail.append
            try:
                self.vad.flush()
            except Exception as exc:
                logger.error(f"Could not flush the final speech segment: {exc}")
                translation_manager.emit("error", {
                    "direction": self.direction.value, "code": "unknown",
                    "message": "Could not process the last speech buffer. Saved text and recordings are retained.",
                })
            finally:
                self.vad.on_speech_segment = callback
        # Capture callbacks queued before shutdown must reach the worker first.
        await asyncio.sleep(0)
        if self._worker and self._queue:
            async def finish():
                for segment in tail:
                    segment.ready_at = time.monotonic()
                    segment.end_time = max(0.0, segment.ready_at - self._timeline_start)
                    segment.start_time = max(0.0, segment.end_time - len(segment.audio_data) / segment.sample_rate)
                    await self._queue.put(segment)
                await self._queue.join()
                if self._speech_queue is not None:
                    await self._speech_queue.join()
            try:
                await asyncio.wait_for(finish(), timeout=PIPELINE_DRAIN_TIMEOUT)
            except asyncio.TimeoutError:
                message = "Finishing the session timed out. Saved original text and recordings are retained."
                if self._speech_pending:
                    message += " Some translated speech could not be played."
                else:
                    message += " Some subtitles may be incomplete."
                translation_manager.emit("error", {
                    "direction": self.direction.value, "code": "drain_timeout",
                    "message": message,
                })
        self._draining = False
        if self._worker:
            self._worker.cancel()
            with suppress(asyncio.CancelledError):
                await self._worker
            self._worker = None
        self._queue = None
        if self._speech_worker:
            await self.cancel_speech()
        stats_manager.save()
        if self._streaming:
            self._streaming.close()
            self._streaming = None
        self._partial_throttle.reset()
        if self.vad:
            self.vad.reset()
            self.vad = None
        if self.direction == PipelineDirection.RECEIVE:
            speaker_diarizer.reset()
        self._loop = None
        translation_manager.emit("session_ended", {
            "direction": self.direction.value,
            "session_id": self._session_id,
            "session_name": self._session_name,
            "scene": self._scene,
            "sentence_count": self._sentence_id,
            "dropped_segments": self._dropped_segments,
        })
        logger.info(f"Pipeline {self.direction.value} stopped.")

    def _should_duck_capture(self) -> bool:
        return should_duck_pipeline_capture(
            self.direction.value, self.capture, self.playback, manager=translation_manager
        )

    def _feed_vad(self, data):
        # Feed silence during playback so previously captured speech can finish its normal pause.
        self.vad.process_audio(np.zeros_like(data) if self._should_duck_capture() else data)

    def _on_speech_segment(self, segment):
        segment.ready_at = time.monotonic()
        if self._streaming is not None:
            # Segment boundary: drop streaming tail (final text comes from
            # the high-accuracy path) and restart the partial cadence.
            try:
                self._streaming.finalize_segment()
            except Exception:
                pass
            self._partial_throttle.reset()
        if self._loop and (not self._stopping or self._draining):
            segment.end_time = max(0.0, time.monotonic() - self._timeline_start)
            segment.start_time = max(0.0, segment.end_time - len(segment.audio_data) / segment.sample_rate)
            self._loop.call_soon_threadsafe(
                self._enqueue_segment,
                segment,
            )

    def _on_vad_warning(self, message):
        if self._loop and not self._stopping:
            self._loop.call_soon_threadsafe(translation_manager.emit, "error", {
                "direction": self.direction.value, "code": "vad", "message": message,
            })

    def _report_volume(self, data):
        """Send a lightweight input level so the console can confirm capture."""
        now = time.monotonic()
        if now - self._last_volume_event_at < 0.1:
            return
        self._last_volume_event_at = now
        loop = self._loop
        if loop is None or self._stopping:
            return
        try:
            level = float(np.sqrt(np.mean(np.square(data))))
            loop.call_soon_threadsafe(
                translation_manager.emit,
                "volume",
                {"direction": self.direction.value, "value": level},
            )
        except (TypeError, ValueError, RuntimeError):
            pass

    def _enqueue_segment(self, segment):
        if (self._stopping and not self._draining) or self._queue is None:
            return
        try:
            self._queue.put_nowait(segment)
        except asyncio.QueueFull:
            # Count the drop so session_ended can report it, and rate-limit
            # the live error event so the UI is not spammed when the ASR/MT
            # pipeline falls behind for a sustained burst (e.g. 30s backlog).
            self._dropped_segments += 1
            now = time.monotonic()
            if now - self._last_drop_warning_at >= 2.0:
                self._last_drop_warning_at = now
                translation_manager.emit("error", {
                    "direction": self.direction.value,
                    "message": (
                        "Speech processing backlog is full; segments are "
                        "being skipped."
                    ),
                    "code": "backlog",
                    "dropped_total": self._dropped_segments,
                })

    def _drain_pending_segments(self):
        if self._queue is None:
            return
        while True:
            try:
                self._queue.get_nowait()
                self._queue.task_done()
            except asyncio.QueueEmpty:
                break

    def _trigger_privacy_auto_stop(self, reason: str):
        if self._privacy_stop_triggered or self._stopping:
            return
        self._privacy_stop_triggered = True
        self._stopping = True
        self._draining = False
        if self._loop is not None:
            try:
                self._loop.call_soon_threadsafe(self._drain_pending_segments)
            except RuntimeError:
                pass
        logger.info("Receive privacy auto-stop triggered (reason={})", reason)
        trigger_receive_privacy_auto_stop(self._loop, reason)

    def _feed_streaming(self, data):
        """Capture-thread tap for live partials. Best effort, never raises."""
        s = self._streaming
        if s is None or not s.available or self._stopping:
            return
        if self._should_duck_capture():
            return
        try:
            text = s.feed(data)
        except Exception:
            return
        if self.direction == PipelineDirection.RECEIVE and has_kana_in_chinese_source(text or "", self.source_lang):
            return
        if self.direction == PipelineDirection.RECEIVE and self._chinese_guard is not None:
            is_cn_partial, should_stop = self._chinese_guard.observe_partial(text or "")
            if is_cn_partial:
                if should_stop:
                    self._trigger_privacy_auto_stop("chinese_detected")
                return
        if not self._partial_throttle.allow(text):
            return
        loop = self._loop
        direction = self.direction.value
        if loop is not None:
            try:
                # Hop to the pipeline loop first: emit() -> mgr.send() needs a
                # running event loop on the calling thread (same pattern as
                # _on_speech_segment).
                loop.call_soon_threadsafe(
                    translation_manager.emit,
                    "asr_partial",
                    {"direction": direction, "text": text},
                )
            except RuntimeError:
                pass

    def _resolve_speaker_id(self, segment):
        """Assign speaker id for history/UI.

        - SEND: always 2 (Me)
        - RECEIVE without diarization: 1 (Other) — clean path
        - RECEIVE with diarization: cluster id >= 1 from acoustic matching
        - RECEIVE diarization enabled but failed mid-call: 1 (Other) and
          ``diarization_failed = True`` so the UI/operator can tell this
          segment apart from a normal "no diarization configured" segment.
          Previously the fallback path was indistinguishable from the
          "diarization not enabled" path, which made it impossible to
          tell from the data whether diarization was actually attempted.

        Returns (speaker_id, diarization_failed).
        """
        if self.direction == PipelineDirection.SEND:
            return 2, False
        if not settings.speaker_diarization_enabled or not speaker_diarizer.is_available():
            return 1, False
        try:
            speaker_diarizer.configure(
                threshold=settings.speaker_similarity_threshold,
                backend=getattr(settings, "speaker_diarization_backend", "auto"),
                model_id=getattr(settings, "speaker_embedding_model", "eres2net_base"),
            )
            spk = int(speaker_diarizer.identify(segment.audio_data, segment.sample_rate))
            return (spk if spk > 0 else 1), False
        except Exception as exc:
            # Real bug, not a normal no-speaker case. Surface it to the
            # UI/operator and to the per-segment data dict so the user
            # can see "diarization is misbehaving" without it looking
            # the same as "diarization is not configured".
            logger.warning(f"Speaker diarization failed, falling back to Other: {exc}")
            return 1, True

    async def _process_queue(self):
        while True:
            segment = await self._queue.get()
            try:
                await self._process_segment_async(segment)
            finally:
                if isinstance(segment, TypedSpeech):
                    self._typed_pending -= 1
                self._queue.task_done()

    def queue_typed_speech(self, text):
        self._queue.put_nowait(TypedSpeech(text=text, ready_at=time.monotonic()))
        self._typed_pending += 1

    @property
    def has_pending_output(self):
        return self._typed_pending > 0 or self._speech_pending > 0

    def _is_playback_muted(self) -> bool:
        if self.playback and hasattr(self.playback, "is_muted"):
            return self.playback.is_muted()
        return bool(settings.tts_mute or settings.tts_volume <= 0)

    def _speech_status(self, status, message=None, *, sentence_id=None):
        translation_manager.emit("speech_output", {
            "direction": self.direction.value,
            "status": status,
            "pending": self._speech_pending,
            "failed": self._speech_failed,
            "virtual_cable_unavailable": self._virtual_cable_unavailable,
            "message": message,
            "sentence_id": sentence_id,
        })

    async def cancel_speech(self, *, announce=False):
        self._speech_cancelled = True
        self._speech_slot.set()
        async with self._speech_cancel_lock:
            if self._speech_worker is None:
                return
            had_pending = self._speech_pending > 0
            self._speech_worker.cancel()
            with suppress(asyncio.CancelledError):
                await self._speech_worker
            while not self._speech_queue.empty():
                self._speech_queue.get_nowait()
                self._speech_queue.task_done()
            self._speech_pending = 0
            self._speech_worker = None
            if announce or had_pending:
                self._speech_status("cancelled")

    async def interrupt_speech(self):
        """Interrupt active speech playback while keeping the SEND pipeline ready for future speech."""
        await self.cancel_speech(announce=False)
        if not self._stopping and self.playback is not None:
            self._speech_cancelled = False
            self.playback.reset_abort()
            if self._speech_worker is None:
                self._start_speech_worker()

    async def _process_speech_queue(self):
        from core.diagnostics import redact_text
        from core.errors import VirtualCableUnavailable
        from core.tts_engine import tts_manager

        while True:
            sentence_id, translated_text, queued_at = await self._speech_queue.get()
            self._speech_slot.set()
            status, message = "muted", None
            synthesis_started = time.monotonic()

            def on_started(sid=sentence_id, queued=queued_at, started=synthesis_started):
                if self._speech_cancelled:
                    return
                first_audio = time.monotonic()
                self._virtual_cable_unavailable = False
                logger.info("[latency] send #{} playback_queue_ms={:.0f} first_audio_ms={:.0f}",
                            sid, (started - queued) * 1000, (first_audio - started) * 1000)
                self._speech_status("playing", sentence_id=sid)

            try:
                if self.playback and not self._is_playback_muted():
                    if hasattr(self.playback, "reset_abort"):
                        self.playback.reset_abort()
                    if self.direction == PipelineDirection.RECEIVE:
                        record_receive_playback_text(translated_text, self.playback, translation_manager)
                    self._speech_status("synthesizing", sentence_id=sentence_id)
                    self.playback.on_started = on_started
                    if await tts_manager.speak(translated_text, self.target_lang, settings.tts_engine, self.playback):
                        if self.direction == PipelineDirection.RECEIVE:
                            record_receive_playback_text(translated_text, self.playback, translation_manager)
                        stats_manager.record_tts()
                        status = "played"
                        self._virtual_cable_unavailable = False
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._speech_failed += 1
                if isinstance(exc, VirtualCableUnavailable):
                    self._virtual_cable_unavailable = True
                status, message = "failed", redact_text(str(exc))
                logger.warning("Translated speech output failed: {}", message)
            finally:
                self.playback.on_started = None
                self._speech_pending -= 1
                self._speech_queue.task_done()
            self._speech_status(status, message, sentence_id=sentence_id)

    async def _process_segment_async(self, segment):
        try:
            typed = isinstance(segment, TypedSpeech)
            asr_started = time.monotonic()
            if typed:
                source_text, detected_lang = segment.text, self.source_lang
                start_ms = end_ms = self._timeline_offset_ms + round(max(0, segment.ready_at - self._timeline_start) * 1000)
                spk_id, diarization_failed = 2, False
                asr_ended = asr_started
            else:
                logger.info("VAD detected voice segment, transcribing...")
                source_text, detected_lang, _ = await asr_manager.transcribe(
                    segment.audio_data, segment.sample_rate, self.source_lang,
                )
                asr_ended = time.monotonic()
                if not source_text or not source_text.strip():
                    return
                if self.direction == PipelineDirection.RECEIVE and has_kana_in_chinese_source(source_text, self.source_lang):
                    return
                try:
                    from core.zh_normalize import normalize_chinese_text
                    source_text = normalize_chinese_text(source_text, self.source_lang or detected_lang)
                except Exception:
                    pass
                logger.info(f"ASR output: {len(source_text)} characters")
                if self.direction == PipelineDirection.RECEIVE:
                    if self._chinese_guard is not None:
                        is_cn, should_stop = self._chinese_guard.record_text(source_text)
                        if is_cn:
                            if should_stop:
                                self._trigger_privacy_auto_stop("chinese_detected")
                            return
                    record_receive_heard_text(source_text, translation_manager, capture=self.capture, source_lang=self.source_lang)
                if (
                    self.direction == PipelineDirection.SEND
                    and getattr(self.capture, "filter_system_playback", self.capture is None)
                    and translation_manager.echo_guard.is_likely_echo(source_text)
                ):
                    logger.info("Suppressed SEND ASR echo matching recent RECEIVE playback ({} chars)", len(source_text))
                    return
                start_ms = self._timeline_offset_ms + round(segment.start_time * 1000)
                end_ms = self._timeline_offset_ms + round(segment.end_time * 1000)
                spk_id, diarization_failed = self._resolve_speaker_id(segment)
            
            self._sentence_id += 1
            sid = next(self._sentence_ids) if self._sentence_ids is not None else self._sentence_id
            data = {
                "direction": self.direction.value,
                "sentence_id": sid,
                "source_text": source_text,
                "text": source_text if self.transcribe_only else "",
                "is_final": self.transcribe_only,
                "speaker_id": spk_id,
                "start_ms": start_ms,
                "end_ms": end_ms,
            }
            if typed:
                data["input_kind"] = "typed"
            if diarization_failed:
                # The user-facing data dict carries this flag so the
                # History view can show "speaker detection failed for this
                # segment" instead of silently labeling it as Other.
                data["speaker_id_fallback"] = True
            
            # Save to history database. If the DB write fails (disk
            # full, schema drift, file locked), surface a warning so the
            # user knows this segment will be missing from the History
            # page. The pipeline keeps running — the in-memory session
            # still has the data for export — but persistence is gone.
            entry_id = history_manager.add(
                source_text=source_text,
                translated_text=source_text if self.transcribe_only else "",
                source_lang=detected_lang,
                target_lang="" if self.transcribe_only else self.target_lang,
                direction=self.direction.value,
                session_id=self._session_id,
                session_name=self._session_name,
                speaker_id=spk_id,
                start_ms=start_ms,
                end_ms=end_ms,
                scene=self._scene,
            )
            if not entry_id:
                try:
                    from core.errors import error_payload
                    payload = error_payload(
                        RuntimeError("History persistence failed"),
                        direction=self.direction.value,
                        context="history_persist",
                    )
                except Exception:
                    payload = {
                        "direction": self.direction.value,
                        "code": "history_persist_failed",
                        "message": "History database write failed; the line will not appear in History.",
                    }
                translation_manager.emit("error", payload)
            
            translation_manager.emit("translation", dict(data))
            if self.transcribe_only:
                stats_manager.record_transcription(source_text)
                return
            translation_started = time.monotonic()
            try:
                translated_text, mt_provider = await mt_manager.translate(source_text, detected_lang, self.target_lang)
                from core.zh_normalize import normalize_chinese_text
                translated_text = normalize_chinese_text(translated_text, self.target_lang)
                if not translated_text.strip():
                    raise RuntimeError("The translation model returned an empty result.")
            except (Exception, asyncio.CancelledError):
                data.update(is_final=True, translation_failed=True)
                if entry_id:
                    self.failed_translation_ids.add(entry_id)
                    data.update(history_entry_id=entry_id, session_id=self._session_id)
                translation_manager.emit("translation", dict(data))
                if not typed:
                    stats_manager.record_transcription(source_text)
                raise
            logger.info("[latency] {} #{} boundary_ms={:.0f} asr_queue_ms={:.0f} asr_ms={:.0f} translate_ms={:.0f} translation_cached={}",
                        self.direction.value, sid, getattr(segment, "boundary_wait", 0) * 1000,
                        (asr_started - (getattr(segment, "ready_at", 0) or asr_started)) * 1000,
                        (asr_ended - asr_started) * 1000, (time.monotonic() - translation_started) * 1000,
                        mt_provider == "cache")
            if entry_id and not history_manager.update_translation(entry_id, translated_text):
                translation_manager.emit("error", {
                    "direction": self.direction.value, "code": "history_persist_failed",
                    "message": "Could not save the translation. The original text is retained in history.",
                })
            data.update(text=translated_text, is_final=True)
            if typed:
                stats_manager.record_mt(translated_text)
            else:
                stats_manager.record_translation(source_text, translated_text)
            translation_manager.emit("translation", data)
            if self._speech_queue is not None:
                if typed and self._speech_queue.full() and not self._speech_cancelled:
                    self._speech_status("queued", sentence_id=sid)
                    while self._speech_queue.full() and not self._speech_cancelled:
                        self._speech_slot.clear()
                        await self._speech_slot.wait()
                if self._speech_cancelled:
                    self._speech_status("cancelled", sentence_id=sid)
                elif self._is_playback_muted():
                    self._speech_status("muted", sentence_id=sid)
                elif self._speech_queue.full():
                    self._speech_failed += 1
                    self._speech_status("skipped", sentence_id=sid)
                else:
                    self._speech_queue.put_nowait((sid, translated_text, time.monotonic()))
                    self._speech_pending += 1
                    self._speech_status("queued", sentence_id=sid)

        except Exception as e:
            logger.error(f"Error in segment process pipeline: {e}")
            try:
                from core.errors import error_payload
                payload = error_payload(e, direction=self.direction.value, context="pipeline")
            except Exception:
                payload = {
                    "direction": self.direction.value,
                    "message": str(e),
                    "code": "unknown",
                }
            translation_manager.emit("error", payload)

def _use_gemini_live(*, transcribe_only=False, text_only=False) -> bool:
    return (
        settings.live_speech_mode == "gemini_live"
        and not settings.offline_mode
        and not transcribe_only
        and not text_only
    )


class TranslationManager:
    def __init__(self):
        self.receive_pipeline = None
        self.send_pipeline = None
        self.echo_guard = RecentReceiveSpeechGuard()
        self._send_lock = asyncio.Lock()
        self._receive_sentence_ids = count(time.time_ns() // 1_000_000)
        self._send_sentence_ids = count(time.time_ns() // 1_000_000)
        # Session ids of recently stopped pipelines — drained by the
        # post-session automation trigger (core/automation.py). A list, not a
        # single value, so stop_all() cannot lose either session.
        self.finished_session_ids: list[str] = []
        self._event_sink = lambda _event_type, _data: None

    def set_event_sink(self, sink):
        self._event_sink = sink

    def emit(self, event_type, data):
        self._event_sink(event_type, data)

    def is_receive_playback_blocking_mic(self) -> bool:
        """Return True while RECEIVE translation speech is playing or within its acoustic echo tail."""
        recv = self.receive_pipeline
        playback = getattr(recv, "playback", None)
        blocks_fn = getattr(playback, "blocks_microphone", None)
        return bool(callable(blocks_fn) and blocks_fn())

    async def start_receive(self, source_lang="en", target_lang="zh", device_id=None, process_id=None, resume_session_id=None, receive_tts_enabled=None, output_device=None, **kw):
        await self.stop_receive()
        eff_tts = settings.receive_tts_enabled if receive_tts_enabled is None else bool(receive_tts_enabled)
        eff_output = settings.receive_tts_output_device if output_device is None else output_device
        receive_playback_kw = {"output_device": eff_output, "receive_tts_enabled": True} if eff_tts else {}
        if _use_gemini_live():
            from core.gemini_live_pipeline import GeminiLivePipeline
            pipeline = GeminiLivePipeline(
                PipelineDirection.RECEIVE,
                source_lang,
                target_lang,
                device_id,
                process_id=process_id,
                sentence_ids=self._receive_sentence_ids,
                resume_session_id=resume_session_id,
                **receive_playback_kw,
            )
        else:
            pipeline = AudioTranslationPipeline(
                PipelineDirection.RECEIVE,
                source_lang,
                target_lang,
                device_id,
                process_id=process_id,
                sentence_ids=self._receive_sentence_ids,
                resume_session_id=resume_session_id,
                **receive_playback_kw,
            )
        try:
            pipeline.start()
        except Exception as primary_exc:
            # If the cleanup path itself raises (e.g. capture thread hangs
            # during shutdown), suppress the secondary failure and surface
            # the original one so the user knows *why* the start failed.
            try:
                await pipeline.stop()
            except Exception as cleanup_exc:
                logger.error(
                    f"Pipeline cleanup after start failure also raised: {cleanup_exc}"
                )
            raise
        self.receive_pipeline = pipeline

    async def start_send(self, source_lang="zh", target_lang="en", device_id=None, output_device=None, transcribe_only=None, resume_session_id=None, **kw):
        async with self._send_lock:
            await self._stop_send()
            await self._start_send_pipeline(
                source_lang, target_lang,
                settings.last_send_input_device if device_id is None else device_id,
                settings.last_send_output_device if output_device is None else output_device,
                settings.last_send_transcribe_only if transcribe_only is None else transcribe_only,
                resume_session_id=resume_session_id,
            )

    async def _start_send_pipeline(self, source_lang, target_lang, device_id, output_device, transcribe_only, *, text_only=False, resume_session_id=None):
        if _use_gemini_live(transcribe_only=transcribe_only, text_only=text_only):
            from core.gemini_live_pipeline import GeminiLivePipeline
            pipeline = GeminiLivePipeline(
                PipelineDirection.SEND, source_lang, target_lang, device_id, output_device,
                sentence_ids=self._send_sentence_ids,
                resume_session_id=resume_session_id,
            )
        else:
            pipeline = AudioTranslationPipeline(
                PipelineDirection.SEND, source_lang, target_lang, device_id, output_device,
                transcribe_only=transcribe_only, text_only=text_only, sentence_ids=self._send_sentence_ids,
                resume_session_id=resume_session_id,
            )
        try:
            pipeline.start()
        except Exception:
            needs_cleanup = (
                getattr(pipeline, "_worker", None) is not None
                or getattr(pipeline, "_live_task", None) is not None
                or getattr(pipeline, "capture", None) is not None
            )
            if needs_cleanup:
                try:
                    await pipeline.stop()
                except Exception as cleanup_exc:
                    logger.error(f"Pipeline cleanup after start failure also raised: {cleanup_exc}")
            raise
        self.send_pipeline = pipeline

    @property
    def send_microphone_running(self):
        return self.send_pipeline is not None and not self.send_pipeline.text_only

    @property
    def send_output_busy(self):
        pipeline = self.send_pipeline
        return pipeline is not None and (not pipeline.text_only or pipeline.has_pending_output or pipeline._stopping)

    async def submit_send_text(self, text, source_lang, target_lang, output_device):
        if self._send_lock.locked():
            raise TypedSpeechRejected("typed_wait_for_output")
        async with self._send_lock:
            pipeline = self.send_pipeline
            if pipeline and not pipeline.text_only:
                if pipeline.transcribe_only:
                    raise TypedSpeechRejected("typed_transcription_only")
                if target_lang != pipeline.target_lang or output_device not in (pipeline.output_selection, pipeline.playback.device_id):
                    raise TypedSpeechRejected("typed_route_changed")
            elif pipeline and (
                pipeline._speech_cancelled
                or (source_lang, target_lang, output_device) != (pipeline.source_lang, pipeline.target_lang, pipeline.output_selection)
            ):
                if pipeline.has_pending_output:
                    raise TypedSpeechRejected("typed_wait_for_output")
                await self._stop_send()
                pipeline = None

            created = pipeline is None
            if created:
                await self._start_send_pipeline(source_lang, target_lang, None, output_device, False, text_only=True)
                pipeline = self.send_pipeline
            try:
                pipeline.queue_typed_speech(text)
            except asyncio.QueueFull as exc:
                raise TypedSpeechRejected("typed_queue_full") from exc
            return created

    async def set_receive_playback(self, enabled: bool, output_device=None):
        from core.gemini_live_playback import GeminiLivePlaybackRelay
        from core.receive_playback import apply_live_receive_playback

        await apply_live_receive_playback(
            self.receive_pipeline,
            bool(enabled),
            output_device or settings.receive_tts_output_device,
            AudioPlayback,
            GeminiLivePlaybackRelay,
        )

    async def stop_receive(self):
        if self.receive_pipeline:
            sid = getattr(self.receive_pipeline, "_session_id", "")
            await self.receive_pipeline.stop()
            self.receive_pipeline = None
            if sid:
                self.finished_session_ids.append(sid)
            self._schedule_automation()

    async def stop_send(self):
        async with self._send_lock:
            await self._stop_send()

    async def _stop_send(self):
        if self.send_pipeline:
            sid = getattr(self.send_pipeline, "_session_id", "")
            await self.send_pipeline.stop()
            self.send_pipeline = None
            if sid:
                self.finished_session_ids.append(sid)
            self._schedule_automation()

    def drain_finished_sessions(self) -> list[str]:
        """Pop unique finished session ids (order preserved)."""
        ids = list(dict.fromkeys(self.finished_session_ids))
        self.finished_session_ids.clear()
        return [i for i in ids if i]

    def _schedule_automation(self) -> None:
        """Hand finished sessions to the post-session automation runner.

        Lazy import keeps pipeline free of any automation cost when disabled;
        schedule() is a no-op unless settings.automation_enabled is set.
        """
        try:
            from core.automation import automation_runner
            for sid in self.drain_finished_sessions():
                automation_runner.schedule(sid)
        except Exception as exc:  # automation must never break stopping
            logger.warning(f"automation schedule failed: {exc}")

    async def stop_all(self):
        await self.stop_receive()
        await self.stop_send()

translation_manager = TranslationManager()
