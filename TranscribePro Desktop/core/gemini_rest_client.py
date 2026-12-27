"""Lightweight Google Gemini REST client with automatic model resolution and 404 fallback."""
import re

from config import settings
from core.diagnostics import redact_text
from core.provider_http import provider_post

_SAFE_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")

GEMINI_FLASH_REST_MODEL = "gemini-3.5-flash-lite"
_FALLBACK_REST_MODELS = ("gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-2.5-flash")
_GEMINI_REST_URL_TEMPLATE = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def strip_models_prefix(model_name: str) -> str:
    """Normalize Gemini model IDs by removing an optional 'models/' prefix."""
    cleaned = str(model_name or "").strip()
    return cleaned.removeprefix("models/").strip()


def _is_usable_flash_text_model(model_name: str) -> bool:
    cleaned = strip_models_prefix(model_name)
    if not _SAFE_MODEL_ID_RE.fullmatch(cleaned):
        return False
    lowered = cleaned.lower()
    if not lowered or "live" in lowered:
        return False
    return lowered.startswith("gemini-")


def resolve_gemini_flash_models(app_settings=None, requested_model: str | None = None) -> list[str]:
    """Return ordered Gemini text/multimodal REST model candidates, preferring active 3.x models."""
    cfg = app_settings or settings
    candidates: list[str] = []

    def _add(name: str | None) -> None:
        clean = strip_models_prefix(name or "")
        if clean and _SAFE_MODEL_ID_RE.fullmatch(clean) and clean not in candidates:
            candidates.append(clean)

    explicit = strip_models_prefix(requested_model or "")
    if explicit and explicit != "gemini-2.5-flash":
        _add(explicit)

    for profile in getattr(cfg, "provider_profiles", None) or []:
        if not isinstance(profile, dict):
            continue
        base_url = str(profile.get("base_url") or "").lower()
        if "generativelanguage.googleapis.com" not in base_url:
            continue
        for entry in profile.get("models") or []:
            if not isinstance(entry, dict) or entry.get("type") not in (None, "", "text"):
                continue
            model_name = strip_models_prefix(entry.get("name") or "")
            if _is_usable_flash_text_model(model_name) and model_name != "gemini-2.5-flash":
                _add(model_name)
        profile_text = strip_models_prefix(profile.get("text_model") or "")
        if _is_usable_flash_text_model(profile_text) and profile_text != "gemini-2.5-flash":
            _add(profile_text)

    for fallback_name in _FALLBACK_REST_MODELS:
        _add(fallback_name)
    return candidates


def extract_gemini_rest_text(payload: dict) -> str:
    """Extract concatenated non-thought text parts from a generateContent JSON payload."""
    candidates = payload.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return ""
    content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list):
        return ""
    collected = [
        str(part["text"])
        for part in parts
        if isinstance(part, dict) and not part.get("thought") and isinstance(part.get("text"), str)
    ]
    return "".join(collected).strip()


def _build_generation_config(candidate_model: str, temperature: float, *, include_thinking: bool = True) -> dict:
    generation_config: dict = {"temperature": temperature}
    if not include_thinking:
        return generation_config
    lowered = candidate_model.lower()
    if lowered.startswith("gemini-2."):
        generation_config["thinkingConfig"] = {"thinkingBudget": 0}
    else:
        generation_config["thinkingConfig"] = {"thinkingLevel": "MINIMAL"}
    return generation_config


async def call_gemini_generate(
    api_key: str,
    contents: list[dict],
    *,
    system_text: str | None = None,
    temperature: float = 0.1,
    model: str | None = None,
    app_settings=None,
    post_fn=None,
) -> str:
    """Invoke Gemini generateContent with automatic 404 fallback and version-safe thinkingConfig."""
    cleaned_key = str(api_key or "").strip()
    if not cleaned_key:
        raise RuntimeError("Google Gemini API key is required.")
    sender = post_fn or provider_post
    candidate_models = resolve_gemini_flash_models(app_settings=app_settings, requested_model=model)
    last_error = "Gemini request failed."

    for candidate_idx, candidate_model in enumerate(candidate_models):
        endpoint = _GEMINI_REST_URL_TEMPLATE.format(model=candidate_model)
        for include_thinking in (True, False):
            request_body: dict = {
                "contents": contents,
                "generationConfig": _build_generation_config(
                    candidate_model, temperature, include_thinking=include_thinking,
                ),
            }
            if system_text:
                request_body["systemInstruction"] = {"parts": [{"text": system_text}]}
            response = await sender(
                endpoint,
                timeout=12.0,
                headers={"Content-Type": "application/json", "x-goog-api-key": cleaned_key},
                json=request_body,
            )
            status_code = getattr(response, "status_code", 0)
            if status_code == 200:
                output_text = extract_gemini_rest_text(response.json())
                if not output_text:
                    raise RuntimeError("Gemini returned empty text response.")
                return output_text
            detail = redact_text(str(getattr(response, "text", "") or "")[:240])
            last_error = f"Gemini request failed ({status_code or '?'}): {detail}"
            if status_code == 400 and include_thinking:
                continue
            break
        if status_code == 404 and candidate_idx + 1 < len(candidate_models):
            continue
        raise RuntimeError(last_error)

    raise RuntimeError(last_error)
