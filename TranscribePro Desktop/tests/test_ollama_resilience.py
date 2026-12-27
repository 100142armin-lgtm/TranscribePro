"""Tests for Ollama availability recovery, HTTP 500 retry, and output cleanup."""
import httpx
import pytest
from core.mt_engine_ollama import OllamaEngine, _clean_ollama_translation, _strip_reasoning_tags


def test_strip_reasoning_tags_removes_think_blocks():
    assert _strip_reasoning_tags("<think>internal notes</think>\nOlá, bom dia.") == "Olá, bom dia."
    assert _strip_reasoning_tags("Bom dia.<think>unclosed reasoning") == "Bom dia."
    assert _strip_reasoning_tags("Plain translation") == "Plain translation"


def test_clean_ollama_translation_strips_stray_chinese_pinyin():
    raw = "这取决于我们之中一个。（Zhè qǔdùn yú wǒmen zhī yī.）谢谢。"
    assert _clean_ollama_translation(raw, "zh") == "这取决于我们之中一个。谢谢。"
    assert _clean_ollama_translation("先生 莫 (Xiānshēng Mò)", "zh-CN") == "先生 莫"
    # Non-Chinese target languages keep normal parenthetical notes untouched.
    assert _clean_ollama_translation("Obrigado (muito obrigado).", "pt-PT") == "Obrigado (muito obrigado)."


@pytest.mark.asyncio
async def test_ollama_retries_once_on_http_500_and_recovers(monkeypatch):
    engine = OllamaEngine(model="gemma3:4b")
    engine.base_url = "http://127.0.0.1:11434"
    calls = {"n": 0}

    async def fake_post(url, **kwargs):
        calls["n"] += 1
        req = httpx.Request("POST", url)
        if calls["n"] == 1:
            return httpx.Response(500, json={"error": "llama runner process terminated"}, request=req)
        return httpx.Response(200, json={"message": {"content": "谢谢。"}}, request=req)

    async def fast_sleep(_delay):
        return None

    monkeypatch.setattr("core.mt_engine_ollama.provider_post", fake_post)
    monkeypatch.setattr("core.mt_engine_ollama.asyncio.sleep", fast_sleep)

    from core.cache import translation_cache
    translation_cache.clear()
    result = await engine.translate("Obrigado.", "pt-PT", "zh")
    assert result == "谢谢。"
    assert calls["n"] == 2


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
