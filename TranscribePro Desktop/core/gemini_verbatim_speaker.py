"""Persistent pre-warmed gemini-4-live WebSocket speaker for verbatim narration."""

import asyncio
import base64
from contextlib import suppress
import json

from loguru import logger

from core.diagnostics import redact_text
from core.gemini_live_protocol import build_text_input_message
from core.gemini_live_turn import GeminiLiveError, decode_live_frame, default_ws_connect
from core.phrases.gemini_live_adapter import build_verbatim_speech_setup


class GeminiVerbatimSpeaker:
    """Keeps one pre-warmed gemini-4-live WebSocket session to narrate pre-translated text."""

    def __init__(
        self,
        *,
        api_key: str,
        target_lang: str,
        voice_name: str = "",
        on_audio=None,
        on_turn_closed=None,
        connect_fn=None,
    ):
        self._api_key = str(api_key or "").strip()
        self._target_lang = target_lang
        self._voice_name = str(voice_name or "").strip()
        self._on_audio = on_audio
        self._on_turn_closed = on_turn_closed
        self._connect_fn = connect_fn or default_ws_connect
        self._socket = None
        self._lock = asyncio.Lock()
        self._closing = False

    async def start(self) -> None:
        """Pre-warm the verbatim Live speaker socket without failing startup on transient errors."""
        self._closing = False
        with suppress(Exception):
            await self._ensure_connected()

    async def _ensure_connected(self):
        if self._socket is not None:
            return self._socket
        if not self._api_key:
            raise GeminiLiveError("auth", "Google Gemini API key is required.")
        socket = await self._connect_fn(self._api_key)
        setup_payload = build_verbatim_speech_setup(self._target_lang, self._voice_name)
        await socket.send(json.dumps(setup_payload))
        async with asyncio.timeout(10.0):
            async for raw_frame in socket:
                payload = decode_live_frame(raw_frame)
                if payload and "setupComplete" in payload:
                    self._socket = socket
                    return socket
        with suppress(Exception):
            await socket.close()
        raise GeminiLiveError("protocol", "Gemini Live speaker closed before setupComplete.")

    async def _drop_socket(self) -> None:
        if self._socket is not None:
            with suppress(Exception):
                await self._socket.close()
            self._socket = None

    async def _stream_turn_on_socket(self, socket, translated_text: str, turn_id: str) -> None:
        await socket.send(json.dumps(build_text_input_message(f'"""\n{translated_text}\n"""')))
        async with asyncio.timeout(20.0):
            async for raw_frame in socket:
                if self._closing:
                    break
                payload = decode_live_frame(raw_frame)
                content = payload.get("serverContent") if isinstance(payload, dict) else None
                if not isinstance(content, dict):
                    continue
                for part in (content.get("modelTurn") or {}).get("parts") or []:
                    if not isinstance(part, dict):
                        continue
                    inline = part.get("inlineData")
                    if isinstance(inline, dict) and str(inline.get("mimeType") or "").startswith("audio/pcm"):
                        raw_b64 = inline.get("data")
                        if isinstance(raw_b64, str) and raw_b64 and self._on_audio:
                            self._on_audio(base64.b64decode(raw_b64), turn_id)
                if content.get("turnComplete"):
                    break

    async def speak_text(self, translated_text: str, turn_id: str) -> None:
        """Narrate translated_text verbatim through the selected Gemini Live voice."""
        clean_text = str(translated_text or "").strip()
        if self._closing or not clean_text:
            return
        async with self._lock:
            for attempt in range(2):
                if self._closing:
                    return
                try:
                    socket = await self._ensure_connected()
                    await self._stream_turn_on_socket(socket, clean_text, turn_id)
                    if self._on_turn_closed:
                        self._on_turn_closed(turn_id)
                    return
                except Exception as exc:
                    await self._drop_socket()
                    if attempt == 1 or self._closing:
                        logger.warning("Gemini verbatim speaker failed: {}", redact_text(str(exc)))
                        if self._on_turn_closed:
                            self._on_turn_closed(turn_id)
                        raise

    async def close(self) -> None:
        """Close the persistent Gemini Live speaker socket cleanly."""
        self._closing = True
        await self._drop_socket()
