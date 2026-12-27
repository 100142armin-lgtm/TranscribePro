"""Turn assembler, serverContent parser, and connection probe for Gemini Live."""

import asyncio
import base64
from contextlib import suppress
import json
import time
import uuid

import websockets
from websockets.exceptions import ConnectionClosed

from core.diagnostics import redact_text
from core.gemini_live_protocol import (
    GEMINI_LIVE_WS_URL,
    append_streaming_fragment,
    build_setup_message,
    is_voiced_pcm16,
)
from core.gemini_live_stability import collapse_streaming_repetition, ends_with_sentence_boundary

_AUTH_REJECTION_CODES = {1008}


class GeminiLiveError(RuntimeError):
    """Structured error raised by Gemini Live WebSocket operations."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(redact_text(message))


def is_auth_failure(detail: str, close_code: int | None = None) -> bool:
    if close_code in _AUTH_REJECTION_CODES:
        return True
    lowered = detail.lower()
    return any(token in lowered for token in ("401", "403", "api key", "permission", "unauthorized", "forbidden"))


def default_ws_connect(api_key: str):
    return websockets.connect(
        GEMINI_LIVE_WS_URL,
        additional_headers={"x-goog-api-key": api_key},
        open_timeout=15,
        ping_interval=20,
        ping_timeout=20,
        max_size=4 * 1024 * 1024,
    )


def decode_live_frame(raw_frame: str | bytes | bytearray) -> dict | None:
    try:
        text = raw_frame.decode("utf-8") if isinstance(raw_frame, (bytes, bytearray)) else raw_frame
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except (UnicodeDecodeError, ValueError):
        return None


async def test_gemini_live_connection(api_key: str, model: str, connect_fn=None) -> dict:
    """Verify Gemini Live WebSocket handshake by awaiting setupComplete."""
    trimmed_key = str(api_key or "").strip()
    if not trimmed_key:
        raise GeminiLiveError("auth", "Gemini API key is required.")
    connector = connect_fn or default_ws_connect
    try:
        socket = await connector(trimmed_key)
    except Exception as exc:
        detail = redact_text(str(exc) or type(exc).__name__)
        code = "auth" if is_auth_failure(detail) else "network"
        raise GeminiLiveError(code, f"Gemini Live connection failed: {detail}") from exc

    try:
        await socket.send(json.dumps(build_setup_message(model, "en", "zh-Hans")))
        async with asyncio.timeout(10.0):
            async for raw_frame in socket:
                payload = decode_live_frame(raw_frame)
                if payload and "setupComplete" in payload:
                    return {"status": "ok", "model": model}
    except asyncio.TimeoutError as exc:
        raise GeminiLiveError("network", "Gemini Live handshake timed out.") from exc
    except ConnectionClosed as exc:
        close_code = exc.rcvd.code if exc.rcvd is not None else None
        close_reason = exc.rcvd.reason if exc.rcvd is not None else ""
        detail = redact_text(close_reason or str(close_code or ""))
        code = "auth" if is_auth_failure(detail, close_code) else "network"
        raise GeminiLiveError(code, f"Gemini Live rejected connection ({close_code}): {detail}") from exc
    finally:
        with suppress(Exception):
            await socket.close()

    raise GeminiLiveError("protocol", "Gemini Live connection closed before setupComplete.")


class GeminiLiveTurnAssembler:
    """Tracks streaming transcription turns, 24 kHz audio tail, and idle finalization."""

    def __init__(self, *, on_transcript=None, on_audio=None, on_interrupted=None, on_turn_closed=None, on_loop_detected=None):
        self._on_transcript = on_transcript
        self._on_audio = on_audio
        self._on_interrupted = on_interrupted
        self._on_turn_closed = on_turn_closed
        self._on_loop_detected = on_loop_detected
        self._active_turn: dict | None = None
        self._voiced_tail_frames = 0
        self._finalize_handle: asyncio.TimerHandle | None = None
        self._pending_typed_inputs: list[str] = []
        self._loop_audio_mute_until = 0.0

    @property
    def active_turn_metrics(self) -> tuple[float | None, int, bool, bool]:
        """Return (started_at, max_text_len, is_typed, ends_with_sentence) for the open turn."""
        turn = self._active_turn
        if not turn:
            return None, 0, False, False
        orig = turn.get("original_text") or ""
        trans = turn.get("translated_text") or ""
        ended = ends_with_sentence_boundary(orig) or ends_with_sentence_boundary(trans)
        return turn.get("started_at"), max(len(orig), len(trans)), turn.get("input_kind") == "typed", ended

    def queue_typed_input(self, text: str) -> None:
        """Remember typed source text so the next output turn preserves source_text."""
        clean_text = str(text or "").strip()
        if clean_text:
            self._pending_typed_inputs.append(clean_text)

    def process_server_content(self, content: dict) -> None:
        """Process one Gemini serverContent payload and emit transcript/audio callbacks."""
        dirty = False
        loop_detected = False
        input_tr = content.get("inputTranscription")
        if isinstance(input_tr, dict) and input_tr.get("text"):
            turn = self.ensure_turn()
            merged_src = append_streaming_fragment(turn["original_text"], str(input_tr["text"]))
            turn["original_text"], loop_detected = collapse_streaming_repetition(merged_src)
            # Keep only a hypothesis that still extends the newly confirmed prefix.
            pending, confirmed = turn["interim_text"], turn["original_text"]
            if len(pending) <= len(confirmed) or not pending.startswith(confirmed):
                turn["interim_text"] = ""
            dirty = True

        interim = content.get("interimInputTranscription")
        if isinstance(interim, dict) and str(interim.get("text") or "").strip():
            turn = self.ensure_turn()
            if turn["input_kind"] != "typed":
                # Interim frames are replaceable snapshots, never committed deltas.
                confirmed = turn["original_text"]
                piece = str(interim["text"]).rstrip()
                if confirmed.startswith(piece.lstrip()):
                    candidate = confirmed
                elif piece.lstrip().startswith(confirmed):
                    candidate = piece.lstrip()
                else:
                    candidate = append_streaming_fragment(confirmed, piece)
                    # A shared letter across a word boundary is not a repeated word.
                    if (len(piece) > 1 and confirmed[-1:] == piece[:1]
                            and piece[:2].isascii() and piece[:2].isalpha()
                            and candidate == confirmed + " " + piece[1:]):
                        candidate = confirmed + " " + piece
                turn["interim_text"] = candidate if candidate != confirmed else ""
                dirty = True

        output_tr = content.get("outputTranscription")
        if isinstance(output_tr, dict) and output_tr.get("text"):
            turn = self.ensure_turn()
            merged_tgt = append_streaming_fragment(turn["translated_text"], str(output_tr["text"]))
            turn["translated_text"], tgt_loop = collapse_streaming_repetition(merged_tgt)
            loop_detected = loop_detected or tgt_loop
            dirty = True

        if loop_detected:
            self._loop_audio_mute_until = time.monotonic() + 1.8

        emitted_audio = self._dispatch_audio_parts(content.get("modelTurn"))
        if content.get("interrupted"):
            self._voiced_tail_frames = 0
            if self._on_interrupted:
                self._on_interrupted()

        if (dirty or emitted_audio) and self._active_turn is not None:
            if dirty and self._on_transcript:
                snapshot = dict(self._active_turn)
                if snapshot["interim_text"]:
                    snapshot["original_text"] = snapshot["interim_text"]
                self._on_transcript(snapshot, False)
            # Keep the active turn open while translated audio frames are still streaming.
            self._reset_finalize_timer()
        if loop_detected and self._on_loop_detected:
            self._on_loop_detected()
        if content.get("turnComplete"):
            self.flush_turn()
        elif content.get("generationComplete"):
            self._on_idle()

    def _dispatch_audio_parts(self, model_turn: object) -> bool:
        if not isinstance(model_turn, dict):
            return False
        if time.monotonic() < self._loop_audio_mute_until:
            return False
        emitted = False
        for part in model_turn.get("parts") or []:
            if not isinstance(part, dict):
                continue
            inline = part.get("inlineData")
            if not isinstance(inline, dict):
                continue
            mime = str(inline.get("mimeType") or "")
            raw_b64 = inline.get("data")
            if not mime.lower().startswith("audio/pcm") or not isinstance(raw_b64, str):
                continue
            pcm_bytes = base64.b64decode(raw_b64)
            if is_voiced_pcm16(pcm_bytes):
                self._voiced_tail_frames = 4
                if self._on_audio:
                    self._on_audio(pcm_bytes, self.ensure_turn()["turn_id"])
                    emitted = True
            elif self._voiced_tail_frames > 0:
                self._voiced_tail_frames -= 1
                if self._active_turn is not None and self._on_audio:
                    self._on_audio(pcm_bytes, self._active_turn["turn_id"])
                    emitted = True
        return emitted

    def ensure_turn(self) -> dict:
        if self._active_turn is None:
            typed_source = self._pending_typed_inputs.pop(0) if self._pending_typed_inputs else ""
            self._active_turn = {
                "turn_id": uuid.uuid4().hex,
                "original_text": typed_source,
                "interim_text": "",
                "translated_text": "",
                "input_kind": "typed" if typed_source else None,
                "started_at": time.monotonic(),
            }
        return self._active_turn

    def _reset_finalize_timer(self) -> None:
        if self._finalize_handle is not None:
            self._finalize_handle.cancel()
        loop = asyncio.get_running_loop()
        self._finalize_handle = loop.call_later(1.8, self._on_idle)

    def _on_idle(self) -> None:
        # Only provisional text needs a brief chance for a late ASR correction.
        # A real turnComplete or explicit shutdown always flushes immediately.
        if self._active_turn and self._active_turn["interim_text"]:
            if self._finalize_handle is not None:
                self._finalize_handle.cancel()
            self._finalize_handle = asyncio.get_running_loop().call_later(0.35, self.flush_turn)
        else:
            self.flush_turn()

    def flush_turn(self) -> None:
        """Finalize and emit any buffered partial transcript turn."""
        if self._finalize_handle is not None:
            self._finalize_handle.cancel()
            self._finalize_handle = None
        self._loop_audio_mute_until = 0.0
        turn = self._active_turn
        self._active_turn = None
        if not turn:
            return
        turn_id = turn["turn_id"]
        original = turn["interim_text"].strip() or turn["original_text"].strip()
        translated = turn["translated_text"].strip()
        if not original and not translated:
            if self._on_turn_closed:
                self._on_turn_closed(turn_id)
            return
        turn["original_text"] = original
        turn["interim_text"] = ""
        turn["translated_text"] = translated
        if self._on_transcript:
            self._on_transcript(turn, True)
        if self._on_turn_closed:
            self._on_turn_closed(turn_id)
