import asyncio
import re
import time

import httpx
from loguru import logger
from config import settings
from core.mt_engine_base import MTEngine
from core.provider_http import provider_post, provider_url


_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_UNCLOSED_THINK_RE = re.compile(r"<think>.*$", re.IGNORECASE | re.DOTALL)
# Matches stray parenthesized pinyin annotations that small Gemma models sometimes append,
# e.g. "（Zhè qǔdùn yú wǒmen zhī yī.）" or "(Xiānshēng Mò)".
_PINYIN_TONE_CHARS = "āáǎàēéěèīíǐìōóǒòūúǔùǖǘǚǜĀÁǍÀĒÉĚÈĪÍǏÌŌÓǑÒŪÚǓÙ"
_PAREN_PINYIN_RE = re.compile(
    rf"\s*[（(][^)）\n]*[{_PINYIN_TONE_CHARS}][^)）\n]*[）)]"
)


def _strip_reasoning_tags(text: str) -> str:
    cleaned = _THINK_BLOCK_RE.sub("", text or "")
    cleaned = _UNCLOSED_THINK_RE.sub("", cleaned)
    return cleaned.strip()


def _clean_ollama_translation(text: str, target_lang: str) -> str:
    cleaned = _strip_reasoning_tags(text)
    if str(target_lang or "").strip().lower().startswith("zh"):
        cleaned = _PAREN_PINYIN_RE.sub("", cleaned).strip()
    return cleaned


def _extract_ollama_error(response: httpx.Response) -> str:
    try:
        data = response.json()
        if isinstance(data, dict):
            err = str(data.get("error") or "").strip()
            if err:
                return err
    except Exception:
        pass
    body = (response.text or "").strip()
    if body and len(body) <= 240:
        return body
    return f"HTTP {response.status_code}"


OLLAMA_MT_OPTIONS = {
    # Keep KV cache compact so 4B-9B models stay 100% in GPU VRAM on 6-8 GB laptops
    # instead of spilling layers to CPU RAM (~150 ms on GPU vs 20-30 s timeout on CPU).
    "num_ctx": 2048,
    "num_predict": 256,
    "temperature": 0.2,
}
OLLAMA_KEEP_ALIVE = "15m"


async def warmup_ollama_model(model: str, base_url: str | None = None) -> dict:
    """Pre-load the selected Ollama model into GPU VRAM with compact KV cache."""
    clean = str(model or "").strip()
    if not clean:
        return {"ok": False, "error": "No Ollama model specified."}
    raw_base = (base_url or settings.ollama_base_url or "http://localhost:11434").strip().rstrip("/")
    base = provider_url(raw_base).rstrip("/")
    payload = {
        "model": clean,
        "messages": [{"role": "user", "content": "hi"}],
        "stream": False,
        "keep_alive": OLLAMA_KEEP_ALIVE,
        "options": {**OLLAMA_MT_OPTIONS, "num_predict": 1},
    }
    try:
        response = await provider_post(f"{base}/api/chat", timeout=60, json=payload)
        if response.status_code == 404:
            detail = ""
            try:
                detail = str(response.json().get("error") or "").strip()
            except Exception:
                detail = ""
            return {"ok": False, "error": detail or f"Ollama model '{clean}' is not installed."}
        response.raise_for_status()
        return {"ok": True, "model": clean}
    except httpx.TimeoutException:
        return {"ok": False, "error": f"Ollama warmup timed out for '{clean}'."}
    except Exception as exc:
        detail = str(exc).strip() or type(exc).__name__
        return {"ok": False, "error": detail}


class OllamaEngine(MTEngine):
    def __init__(self, model="gemma2:9b"):
        self.model = model
        self.base_url = settings.ollama_base_url or "http://localhost:11434"
        self._available = None
        self._available_checked_at = 0.0

    def _check_availability(self):
        now = time.monotonic()
        if self._available is True:
            return True
        if self._available is False and (now - self._available_checked_at) < 3.0:
            return False
        self._available_checked_at = now
        try:
            base = provider_url(self.base_url).rstrip("/")
            with httpx.Client(timeout=2, trust_env=base.startswith("https://"), follow_redirects=False) as client:
                client.get(f"{base}/api/tags").raise_for_status()
            self._available = True
        except (httpx.HTTPError, ValueError) as e:
            logger.warning(f"Ollama unavailable: {e}")
            self._available = False
        return self._available

    def is_available(self):
        return self._check_availability()

    async def translate(self, text, source_lang, target_lang, context=None):
        from core.cache import translation_cache
        generation = translation_cache.generation
        cached = translation_cache.get(text, source_lang, target_lang)
        if cached:
            return cached
        from core.glossary import glossary_manager
        from core.zh_normalize import language_display_name, normalize_chinese_text
        terms = glossary_manager.get_terms_for_text(text, source_lang, target_lang)
        glossary_prompt = glossary_manager.format_prompt(terms)
        source_name = language_display_name(source_lang)
        target_name = language_display_name(target_lang)
        system_prompt = (
            f"You are a translator. Translate from {source_name} to {target_name}. "
            "Use natural spoken phrasing and punctuation for pauses. Preserve meaning and do not invent missing words. "
            f"Output ONLY the translated text. Never include pinyin, pronunciation guides, romanization, or explanations.{glossary_prompt}"
        )
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system_prompt}],
            "stream": False,
            "think": False,
            "keep_alive": OLLAMA_KEEP_ALIVE,
            "options": dict(OLLAMA_MT_OPTIONS),
        }
        if context:
            for item in context:
                payload["messages"].append({"role": "user", "content": item["source"]})
                payload["messages"].append({"role": "assistant", "content": item["translated"]})
        payload["messages"].append({"role": "user", "content": f"Translate: {text}"})

        translated = ""
        base = provider_url(self.base_url).rstrip("/")
        for attempt in range(2):
            try:
                response = await provider_post(f"{base}/api/chat", timeout=60, json=payload)
                if response.status_code == 404:
                    detail = _extract_ollama_error(response)
                    raise RuntimeError(
                        detail or f"Ollama model '{self.model}' is not installed on this computer."
                    )
                if response.status_code >= 500:
                    detail = _extract_ollama_error(response)
                    if attempt == 0:
                        logger.warning(
                            f"Ollama returned HTTP {response.status_code} ({detail}); "
                            "retrying once after 1.5s..."
                        )
                        await asyncio.sleep(1.5)
                        continue
                    low = detail.lower()
                    if "memory" in low or "vram" in low or "cuda" in low or "oom" in low:
                        raise RuntimeError(
                            f"Ollama memory error ({detail}). Try a smaller local model such as gemma3:4b or gemma2:2b."
                        )
                    raise RuntimeError(
                        f"Ollama internal error (HTTP {response.status_code}): {detail}"
                    )
                response.raise_for_status()
                translated = _clean_ollama_translation(
                    response.json().get("message", {}).get("content", ""),
                    target_lang,
                )
                break
            except httpx.TimeoutException as exc:
                raise RuntimeError(
                    f"Ollama request timed out after 60s for '{self.model}'. "
                    "The model may be too large for available GPU VRAM; try gemma3:4b or gemma2:2b."
                ) from exc
            except RuntimeError:
                raise
            except (httpx.RemoteProtocolError, httpx.ReadError, httpx.ConnectError) as exc:
                if attempt == 0:
                    logger.warning(f"Ollama connection interrupted ({exc}); retrying once after 1.5s...")
                    await asyncio.sleep(1.5)
                    continue
                detail = str(exc).strip() or type(exc).__name__
                raise RuntimeError(f"Ollama request failed: {detail}") from exc
            except Exception as exc:
                detail = str(exc).strip() or type(exc).__name__
                raise RuntimeError(f"Ollama request failed: {detail}") from exc
        if not translated:
            raise RuntimeError("Ollama returned an empty translation.")
        translated = normalize_chinese_text(translated, target_lang)
        translation_cache.put(text, translated, source_lang, target_lang, generation=generation)
        return translated
