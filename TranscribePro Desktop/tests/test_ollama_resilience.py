"""Tests for Ollama availability recovery and reasoning-tag stripping."""
import httpx
from core.mt_engine_ollama import OllamaEngine, _strip_reasoning_tags


def test_strip_reasoning_tags_removes_think_blocks():
    assert _strip_reasoning_tags("<think>internal notes</think>\nOlá, bom dia.") == "Olá, bom dia."
    assert _strip_reasoning_tags("Bom dia.<think>unclosed reasoning") == "Bom dia."
    assert _strip_reasoning_tags("Plain translation") == "Plain translation"


def test_ollama_availability_recovers_after_late_startup(monkeypatch):
    engine = OllamaEngine(model="gemma3:4b")
    engine.base_url = "http://127.0.0.1:11434"

    state = {"ready": False, "now": 100.0}

    class FakeResp:
        def raise_for_status(self):
            if not state["ready"]:
                raise httpx.ConnectError("connection refused")

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url):
            return FakeResp()

    monkeypatch.setattr("core.mt_engine_ollama.httpx.Client", FakeClient)
    monkeypatch.setattr("core.mt_engine_ollama.time.monotonic", lambda: state["now"])

    # First probe fails (Ollama still booting)
    assert engine.is_available() is False
    # Within 3s cooldown -> stays False without hammering
    state["now"] = 101.0
    state["ready"] = True
    assert engine.is_available() is False
    # After 3s cooldown -> re-probes and recovers automatically!
    state["now"] = 104.0
    assert engine.is_available() is True
