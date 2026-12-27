"""Regression test for the TTS fallback chain.

Before round 24, ``TTSManager.synthesize()`` was a strict dispatcher:
the user picked an engine and the request either succeeded or returned
503 — no automatic fall-through. In production we have seen Edge TTS
hang or return 200 with no body (the existing comment in tts_engine.py
line 63-67 calls this out), and the OpenAI-compatible endpoint can be
down for routine maintenance. In those cases the user has to manually
open Settings and switch engines, which is a bad UX for a meeting
session in progress.

The fix wraps the dispatch in a chain:
  edge   → sherpa → sapi
  openai → sherpa → sapi
  sherpa → sapi
  local  → sapi
Each engine only catches TTSUnavailable, so programmer errors (TypeError,
KeyError, etc.) still surface immediately. If every step in the chain
fails, the last TTSUnavailable is re-raised so the caller can show a
real error message."""

import inspect

import pytest

from core.tts_engine import TTSManager, TTSUnavailable


def test_edge_engine_falls_back_to_sherpa_when_edge_raises(monkeypatch):
    """When edge fails, the chain must try sherpa next."""
    manager = TTSManager()
    calls = []

    async def fake_edge(self, text, voice=None):
        calls.append("edge")
        raise TTSUnavailable("edge_tts is not installed")

    async def fake_sherpa(self, text):
        calls.append("sherpa")
        return b"RIFF\x00\x00\x00\x00WAVE", "audio/wav"

    monkeypatch.setattr(TTSManager, "_synthesize_edge", fake_edge)
    monkeypatch.setattr(TTSManager, "_synthesize_sherpa", fake_sherpa)

    data, mime = manager.synthesize_sync_if_possible.__wrapped__ if False else None, None
    import asyncio
    data, mime = asyncio.run(manager.synthesize("hello", engine="edge"))
    assert calls == ["edge", "sherpa"]
    assert data.startswith(b"RIFF")
    assert mime == "audio/wav"


def test_openai_engine_falls_back_to_sherpa_then_sapi(monkeypatch):
    """openai failure path: openai → sherpa → sapi (sapi succeeds)."""
    manager = TTSManager()
    calls = []

    async def fake_openai(self, text, voice=None):
        calls.append("openai")
        raise TTSUnavailable("OpenAI 5xx")

    async def fake_sherpa(self, text):
        calls.append("sherpa")
        raise TTSUnavailable("sherpa not loaded")

    async def fake_sapi(self, text):
        calls.append("sapi")
        return b"RIFF\x00\x00\x00\x00WAVE", "audio/wav"

    monkeypatch.setattr(TTSManager, "_synthesize_openai", fake_openai)
    monkeypatch.setattr(TTSManager, "_synthesize_sherpa", fake_sherpa)
    monkeypatch.setattr(TTSManager, "_synthesize_sapi", fake_sapi)

    import asyncio
    data, mime = asyncio.run(manager.synthesize("hello", engine="openai"))
    assert calls == ["openai", "sherpa", "sapi"]
    assert data.startswith(b"RIFF")


def test_all_engines_unavailable_raises_last_error(monkeypatch):
    # If every engine in the chain raises, the LAST TTSUnavailable is
    # re-raised (not the first). This gives the caller the most recent
    # reason, which is usually the most actionable.
    manager = TTSManager()

    async def boom_edge(self, text, voice=None):
        raise TTSUnavailable("edge broken")

    async def boom_sherpa(self, text):
        raise TTSUnavailable("sherpa broken")

    async def boom_sapi(self, text):
        raise TTSUnavailable("sapi broken")

    monkeypatch.setattr(TTSManager, "_synthesize_edge", boom_edge)
    monkeypatch.setattr(TTSManager, "_synthesize_sherpa", boom_sherpa)
    monkeypatch.setattr(TTSManager, "_synthesize_sapi", boom_sapi)

    import asyncio
    with pytest.raises(TTSUnavailable, match="sapi broken"):
        asyncio.run(manager.synthesize("hello", engine="edge"))


def test_non_ttsunavailable_exception_is_not_swallowed(monkeypatch):
    """If an engine raises something other than TTSUnavailable (a real
    bug, e.g. KeyError), the chain must NOT swallow it — the chain is
    for graceful degradation, not for hiding programming errors."""
    manager = TTSManager()

    async def boom(self, text, voice=None):
        raise KeyError("unexpected bug")

    monkeypatch.setattr(TTSManager, "_synthesize_edge", boom)

    import asyncio
    with pytest.raises(KeyError, match="unexpected bug"):
        asyncio.run(manager.synthesize("hello", engine="edge"))


def test_resolve_chain_shape_per_engine():
    """The chain shape is the contract — pinned so we notice if someone
    reorders the fallbacks in a way that breaks UX (e.g. putting sapi
    before sherpa for edge)."""
    manager = TTSManager()
    edge_chain = [m.__name__ for m in manager._resolve_chain("edge")]
    openai_chain = [m.__name__ for m in manager._resolve_chain("openai")]
    sherpa_chain = [m.__name__ for m in manager._resolve_chain("sherpa")]
    local_chain = [m.__name__ for m in manager._resolve_chain("local")]
    assert edge_chain == ["_synthesize_edge", "_synthesize_sherpa", "_synthesize_sapi"]
    assert openai_chain == ["_synthesize_openai", "_synthesize_sherpa", "_synthesize_sapi"]
    assert sherpa_chain == ["_synthesize_sherpa", "_synthesize_sapi"]
    assert local_chain == ["_synthesize_sapi"]


def test_chain_handles_different_signatures():
    """edge, openai, and sherpa take a `voice` arg; sapi does not. The
    fallback loop must introspect each function's signature so the same
    loop can call either shape without hard-coding."""
    edge_params = inspect.signature(TTSManager._synthesize_edge).parameters
    openai_params = inspect.signature(TTSManager._synthesize_openai).parameters
    sherpa_params = inspect.signature(TTSManager._synthesize_sherpa).parameters
    sapi_params = inspect.signature(TTSManager._synthesize_sapi).parameters
    assert "voice" in edge_params
    assert "voice" in openai_params
    assert "voice" in sherpa_params
    assert "voice" not in sapi_params