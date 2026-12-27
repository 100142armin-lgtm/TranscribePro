"""Privacy safeguards for the receive (listening) pipeline.

Detects unintentional internal Chinese meetings or prolonged silence so the
receive stream can stop capturing and uploading audio without deleting Chinese
from supported languages or affecting send (speaking) mode.
"""
from __future__ import annotations

import re
import time
from typing import Callable, Optional

_KANA_OR_HANGUL_RE = re.compile(r"[\u3040-\u30ff\uac00-\ud7af]")
_CJK_HAN_RE = re.compile(r"[\u4e00-\u9fff]")
_LETTER_OR_CJK_RE = re.compile(r"[\u4e00-\u9fffA-Za-z\u00c0-\u024f\u0400-\u04ff]")


def count_cjk_and_alpha(text: str) -> tuple[int, int]:
    """Return (cjk_count, total_alpha) for Chinese screening, ignoring JA/KO."""
    cleaned = str(text or "").strip()
    if not cleaned or _KANA_OR_HANGUL_RE.search(cleaned):
        return 0, 0
    cjk_count = len(_CJK_HAN_RE.findall(cleaned))
    total_alpha = len(_LETTER_OR_CJK_RE.findall(cleaned))
    return cjk_count, total_alpha


def is_chinese_dominant_text(
    text: str,
    *,
    min_cjk_chars: int = 6,
    min_ratio: float = 0.6,
) -> bool:
    """Return True when text is predominantly Chinese (excluding Japanese/Korean)."""
    cjk_count, total_alpha = count_cjk_and_alpha(text)
    if cjk_count < min_cjk_chars or total_alpha <= 0:
        return False
    return (cjk_count / total_alpha) >= min_ratio


def has_chinese_tail_switch(
    text: str,
    *,
    tail_window: int = 14,
    min_prefix_non_cjk: int = 8,
    min_cjk_chars: int = 10,
    min_ratio: float = 0.7,
) -> bool:
    """Detect a mid-turn switch from foreign speech into sustained Chinese."""
    cleaned = str(text or "").strip()
    if not cleaned or _KANA_OR_HANGUL_RE.search(cleaned):
        return False
    letters = _LETTER_OR_CJK_RE.findall(cleaned)
    if not letters:
        return False
    non_cjk_total = sum(1 for ch in letters if not _CJK_HAN_RE.match(ch))
    if non_cjk_total < min_prefix_non_cjk:
        return False
    tail = letters[-max(min_cjk_chars, int(tail_window)):]
    tail_cjk = sum(1 for ch in tail if _CJK_HAN_RE.match(ch))
    return tail_cjk >= min_cjk_chars and (tail_cjk / len(tail)) >= min_ratio


class ReceiveChineseGuard:
    """Trips on sustained Chinese, mixed-turn tail switches, or short fragments."""

    def __init__(
        self,
        *,
        enabled: bool | Callable[[], bool],
        source_lang: str,
        required_hits: int = 2,
        window_sec: float = 20.0,
        immediate_min_cjk: int = 18,
        cumulative_min_cjk: int = 12,
        suppress_partial_min_cjk: int = 3,
    ):
        self.enabled = enabled
        self.source_lang = str(source_lang or "").strip().lower()
        self.required_hits = max(1, int(required_hits))
        self.window_sec = max(1.0, float(window_sec))
        self.immediate_min_cjk = max(6, int(immediate_min_cjk))
        self.cumulative_min_cjk = max(6, int(cumulative_min_cjk))
        self.suppress_partial_min_cjk = max(2, int(suppress_partial_min_cjk))
        self._hit_timestamps: list[float] = []
        self._cjk_events: list[tuple[float, int]] = []

    @property
    def is_active(self) -> bool:
        return self.enabled() if callable(self.enabled) else self.enabled

    @property
    def screen_short_fragments(self) -> bool:
        # Short Han-only phrases can be ambiguous in Japanese and Korean.
        return not self.source_lang.startswith(("ja", "ko"))

    def observe_partial(self, text: str) -> tuple[bool, bool]:
        """Check partial text and return (is_chinese_partial, should_stop_immediately)."""
        if not self.is_active:
            self._hit_timestamps.clear()
            self._cjk_events.clear()
            return False, False
        if (
            is_chinese_dominant_text(text, min_cjk_chars=self.immediate_min_cjk, min_ratio=0.7)
            or has_chinese_tail_switch(text)
        ):
            return True, True
        if is_chinese_dominant_text(text):
            return True, False
        if self.screen_short_fragments:
            cjk_count, total_alpha = count_cjk_and_alpha(text)
            if cjk_count >= self.suppress_partial_min_cjk and total_alpha > 0 and (cjk_count / total_alpha) >= 0.5:
                return True, False
        return False, False

    def record_text(
        self,
        text: str,
        now: Optional[float] = None,
    ) -> tuple[bool, bool]:
        """Record an utterance and return (is_chinese_hit, should_stop_receive)."""
        if not self.is_active:
            self._hit_timestamps.clear()
            self._cjk_events.clear()
            return False, False
        if has_chinese_tail_switch(text):
            return True, True
        cjk_count, total_alpha = count_cjk_and_alpha(text)
        full_hit = is_chinese_dominant_text(text)
        short_fragment_hit = (
            self.screen_short_fragments
            and cjk_count >= 3
            and total_alpha > 0
            and (cjk_count / total_alpha) >= 0.6
        )
        if not full_hit and not short_fragment_hit:
            self._hit_timestamps.clear()
            self._cjk_events.clear()
            return False, False
        ts = time.monotonic() if now is None else float(now)
        cutoff = ts - self.window_sec
        self._hit_timestamps = [t for t in self._hit_timestamps if t >= cutoff]
        self._cjk_events = [(t, c) for t, c in self._cjk_events if t >= cutoff]
        self._cjk_events.append((ts, cjk_count))
        if full_hit:
            self._hit_timestamps.append(ts)
        sustained = is_chinese_dominant_text(
            text,
            min_cjk_chars=self.immediate_min_cjk,
            min_ratio=0.7,
        )
        cumulative_hit = (
            len(self._cjk_events) >= 2
            and sum(c for _, c in self._cjk_events) >= self.cumulative_min_cjk
        )
        return True, sustained or cumulative_hit or len(self._hit_timestamps) >= self.required_hits


class ReceiveSilenceGuard:
    """Trips when receive audio RMS remains below threshold for timeout_minutes."""

    def __init__(
        self,
        *,
        timeout_minutes: int,
        rms_threshold: float = 0.012,
        now: Optional[float] = None,
    ):
        minutes = max(0, int(timeout_minutes or 0))
        self.timeout_sec = minutes * 60.0
        self.rms_threshold = float(rms_threshold)
        self._last_activity_at = time.monotonic() if now is None else float(now)

    @property
    def is_active(self) -> bool:
        return self.timeout_sec > 0

    def mark_activity(self, now: Optional[float] = None) -> None:
        self._last_activity_at = time.monotonic() if now is None else float(now)

    def observe_audio_level(
        self,
        rms: float,
        now: Optional[float] = None,
    ) -> bool:
        """Return True if continuous silence has reached timeout_sec."""
        if not self.is_active:
            return False
        ts = time.monotonic() if now is None else float(now)
        if rms >= self.rms_threshold:
            self._last_activity_at = ts
            return False
        return (ts - self._last_activity_at) >= self.timeout_sec


def trigger_receive_privacy_auto_stop(
    loop,
    reason: str,
    *,
    silence_minutes: int = 0,
) -> None:
    """Emit privacy_auto_stop and schedule receive stop safely from any thread."""
    if loop is None:
        return
    try:
        from core.pipeline import translation_manager
    except Exception:
        return

    payload: dict = {"direction": "receive", "reason": reason}
    if silence_minutes > 0:
        payload["silence_minutes"] = int(silence_minutes)

    async def _stop_and_notify_stopped() -> None:
        try:
            await translation_manager.stop_receive()
        finally:
            translation_manager.emit(
                "status",
                {"direction": "receive", "status": "Stopped", "running": False},
            )

    def _run_on_loop() -> None:
        translation_manager.emit("privacy_auto_stop", payload)
        loop.create_task(_stop_and_notify_stopped())

    import asyncio
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is loop:
        _run_on_loop()
    else:
        try:
            loop.call_soon_threadsafe(_run_on_loop)
        except RuntimeError:
            pass
