"""Strict full-glossary SEND controller with persistent Gemini Live verbatim narration."""

import asyncio
from contextlib import suppress
import time

from loguru import logger
import numpy as np

from core.asr_streaming import PartialThrottle, create_streaming_asr
from core.diagnostics import redact_text
from core.echo_guard import is_foreign_bleed_on_cjk_send, should_suppress_gemini_send_turn
from core.gemini_glossary_guard import (
    match_full_glossary,
    transcribe_wav_via_gemini,
    translate_with_strict_glossary,
)
from core.gemini_live_capture import emit_translation_event
from core.gemini_verbatim_speaker import GeminiVerbatimSpeaker
from core.history import history_manager
from core.send_monitor import clean_send_monitor_source_text
from core.stats import stats_manager
from core.vad import VADProcessor


class StrictGlossarySendController:
    """Runs VAD + fast ASR + full-database glossary match + Gemini strict translation + Live voice."""

    def __init__(
        self,
        *,
        api_key: str,
        source_lang: str,
        target_lang: str,
        voice_name: str,
        session_id: str,
        session_name: str,
        scene: str,
        timeline_start: float,
        timeline_offset_ms: int,
        sentence_ids,
        capture,
        on_audio,
        on_turn_closed,
        on_error,
        transcribe_fn=None,
        translate_fn=None,
        speaker=None,
    ):
        self._api_key = api_key
        self._source_lang = source_lang
        self._target_lang = target_lang
        self._session_id = session_id
        self._session_name = session_name
        self._scene = scene
        self._timeline_start = timeline_start
        self._timeline_offset_ms = timeline_offset_ms
        self._sentence_ids = sentence_ids
        self._capture = capture
        self._on_error = on_error
        self._transcribe_fn = transcribe_fn or transcribe_wav_via_gemini
        self._translate_fn = translate_fn or translate_with_strict_glossary
        self._speaker = speaker or GeminiVerbatimSpeaker(
            api_key=api_key,
            target_lang=target_lang,
            voice_name=voice_name,
            on_audio=on_audio,
            on_turn_closed=on_turn_closed,
        )
        self._segment_queue: asyncio.Queue = asyncio.Queue(maxsize=16)
        self._loop = None
        self._worker_task: asyncio.Task | None = None
        self._stopping = False
        self._suppressed_echo_turns: set[str] = set()
        self._active_partial_sid: int | None = None
        self._partial_throttle = PartialThrottle(min_interval=0.18)
        self._streaming_asr = create_streaming_asr(16000) if _supports_streaming_partial(source_lang) else None
        self._vad = VADProcessor(
            sample_rate=16000,
            min_silence_duration=0.45,
            on_speech_segment=self._enqueue_segment,
        )

    def _enqueue_segment(self, segment) -> None:
        if self._stopping or self._loop is None:
            return
        if self._streaming_asr is not None:
            self._streaming_asr.finalize_segment()
        self._partial_throttle.reset()
        with suppress(RuntimeError):
            self._loop.call_soon_threadsafe(self._push_segment_nowait, segment)

    def _push_segment_nowait(self, segment) -> None:
        if self._stopping:
            return
        if self._segment_queue.full():
            with suppress(asyncio.QueueEmpty):
                self._segment_queue.get_nowait()
        with suppress(asyncio.QueueFull):
            self._segment_queue.put_nowait(segment)

    def feed_audio_chunk(self, samples: np.ndarray, loop) -> None:
        """Feed captured audio frames from capture thread to VAD and optional local partial ASR."""
        if self._stopping:
            return
        self._loop = loop
        self._vad.process_audio(samples)
        if self._streaming_asr is not None:
            partial = self._streaming_asr.feed(samples)
            if partial and self._partial_throttle.allow(partial):
                sid = self._active_partial_sid or next(self._sentence_ids)
                self._active_partial_sid = sid
                now_ms = self._current_offset_ms()
                with suppress(RuntimeError):
                    loop.call_soon_threadsafe(
                        emit_translation_event, "send", sid, partial, "", False, 2, now_ms, now_ms,
                    )

    def _current_offset_ms(self) -> int:
        return self._timeline_offset_ms + round(max(0.0, time.monotonic() - self._timeline_start) * 1000)

    async def start(self) -> None:
        """Start pre-warmed speaker session and segment worker."""
        self._stopping = False
        self._loop = asyncio.get_running_loop()
        await self._speaker.start()
        self._worker_task = asyncio.create_task(self._run_segment_worker())
        await self._worker_task

    async def _run_segment_worker(self) -> None:
        try:
            while not self._stopping:
                segment = await self._segment_queue.get()
                try:
                    await self.process_speech_segment(segment)
                finally:
                    self._segment_queue.task_done()
        except asyncio.CancelledError:
            raise

    async def process_speech_segment(self, segment) -> None:
        """Transcribe segment, match full glossary, translate strictly, and narrate via Live."""
        sid = self._active_partial_sid or next(self._sentence_ids)
        self._active_partial_sid = None
        turn_id = f"strict-{sid}"
        start_ms = self._timeline_offset_ms + round(max(0.0, float(getattr(segment, "start_time", 0.0))) * 1000)
        try:
            wav_bytes = self._vad.segment_to_wav(segment)
            source_text = (await self._transcribe_fn(self._api_key, wav_bytes, self._source_lang)).strip()
            if not source_text:
                return
            source_text = clean_send_monitor_source_text(source_text, "", "speech").strip()
            if not source_text:
                return
            if getattr(self._capture, "filter_system_playback", self._capture is None) and should_suppress_gemini_send_turn(
                turn_id, source_text, "", "speech", self._suppressed_echo_turns,
            ):
                return
            if is_foreign_bleed_on_cjk_send(source_text, "", self._source_lang, self._target_lang, "speech"):
                return
            await self._translate_and_speak(sid, turn_id, source_text, start_ms, input_kind=None)
        except Exception as exc:
            logger.warning("Strict glossary SEND segment failed: {}", redact_text(str(exc)))
            self._on_error("network", redact_text(str(exc)))

    async def handle_typed_text(self, raw_text: str) -> None:
        """Translate typed SEND text against the full glossary and narrate via Live voice."""
        clean_text = str(raw_text or "").strip()
        if not clean_text or self._stopping:
            return
        sid = next(self._sentence_ids)
        turn_id = f"strict-typed-{sid}"
        await self._translate_and_speak(sid, turn_id, clean_text, self._current_offset_ms(), input_kind="typed")

    async def _translate_and_speak(
        self, sid: int, turn_id: str, source_text: str, start_ms: int, *, input_kind: str | None,
    ) -> None:
        matched_terms = match_full_glossary(source_text, self._source_lang, self._target_lang)
        translated = await self._translate_fn(
            self._api_key, source_text, self._source_lang, self._target_lang, matched_terms,
        )
        end_ms = self._current_offset_ms()
        history_manager.add(
            source_text=source_text,
            translated_text=translated,
            source_lang=self._source_lang,
            target_lang=self._target_lang,
            direction="send",
            session_id=self._session_id,
            session_name=self._session_name,
            speaker_id=2,
            start_ms=start_ms,
            end_ms=end_ms,
            scene=self._scene,
        )
        stats_manager.record_translation(source_text, translated)
        emit_translation_event(
            "send", sid, source_text, translated, True, 2, start_ms, end_ms, input_kind=input_kind,
        )
        await self._speaker.speak_text(translated, turn_id)

    async def stop(self) -> None:
        """Flush stopping flags and close streaming ASR + verbatim speaker cleanly."""
        self._stopping = True
        if self._worker_task is not None:
            self._worker_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._worker_task
            self._worker_task = None
        if self._streaming_asr is not None:
            self._streaming_asr.close()
            self._streaming_asr = None
        await self._speaker.close()


def create_strict_send_for_pipeline(pipeline):
    """Instantiate a StrictGlossarySendController bound to a GeminiLivePipeline instance."""
    return StrictGlossarySendController(
        api_key=pipeline._api_key,
        source_lang=pipeline.source_lang,
        target_lang=pipeline.target_lang,
        voice_name=pipeline._voice_name,
        session_id=pipeline._session_id,
        session_name=pipeline._session_name,
        scene=pipeline._scene,
        timeline_start=pipeline._timeline_start,
        timeline_offset_ms=pipeline._timeline_offset_ms,
        sentence_ids=pipeline._sentence_ids,
        capture=pipeline.capture,
        on_audio=pipeline._handle_translated_audio,
        on_turn_closed=pipeline._handle_turn_closed,
        on_error=pipeline._handle_live_error,
    )


async def cleanup_strict_glossary_runtime(bg_tasks: set, strict_send) -> None:
    """Cancel RECEIVE reconciliation tasks and tear down any active StrictGlossarySendController."""
    for bg_task in list(bg_tasks):
        bg_task.cancel()
    bg_tasks.clear()
    if strict_send is not None:
        await strict_send.stop()


def _supports_streaming_partial(source_lang: str) -> bool:
    base = str(source_lang or "").strip().lower().replace("_", "-").split("-")[0]
    return base in ("zh", "cmn", "en")
