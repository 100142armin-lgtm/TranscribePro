"""Full-database glossary matching, strict Gemini override translation, and RECEIVE reconciliation."""

import base64
import re
import unicodedata

from loguru import logger

from core.diagnostics import redact_text
from core.gemini_live_protocol import normalize_gemini_lang_code
from core.gemini_rest_client import GEMINI_FLASH_REST_MODEL, call_gemini_generate
from core.glossary import _compatible_lang, _contains_term, _fold, _lang, glossary_manager
from core.glossary_direction import extract_text_terms
from core.history import history_manager
from core.zh_normalize import normalize_chinese_text

GEMINI_LIVE_MAX_GLOSSARY_TERMS = 100
GEMINI_LIVE_MAX_GLOSSARY_BYTES = 4096

_LIVE_GLOSSARY_HEADER = (
    "\nMANDATORY GLOSSARY OVERRIDES (ALWAYS replace matching source terms with the exact target "
    "wording below even when literal meaning differs; NEVER substitute a literal synonym):"
)
_WORD_RE = re.compile(r"[a-z0-9\u00c0-\u024f\u0400-\u04ff]+")


def _normalize_compare_text(raw_text: str) -> str:
    return unicodedata.normalize("NFKC", str(raw_text or "")).casefold().strip()


def format_live_glossary_prompt(
    terms,
    *,
    max_terms: int = GEMINI_LIVE_MAX_GLOSSARY_TERMS,
    max_bytes: int = GEMINI_LIVE_MAX_GLOSSARY_BYTES,
) -> str:
    """Format glossary rules with strong override wording and expanded Live budgets."""
    prompt_lines: list[str] = []
    seen_sources: set[str] = set()
    used_bytes = len(_LIVE_GLOSSARY_HEADER.encode("utf-8"))

    for term in terms or []:
        source_val = str(term.get("source") or "").strip()
        target_val = str(term.get("target") or "").strip()
        if not source_val or not target_val:
            continue
        folded_source = _normalize_compare_text(source_val)
        if folded_source in seen_sources:
            continue
        line = f"\n'{source_val}' -> '{target_val}'"
        line_bytes = len(line.encode("utf-8"))
        if used_bytes + line_bytes > max_bytes:
            continue
        seen_sources.add(folded_source)
        prompt_lines.append(line)
        used_bytes += line_bytes
        if len(prompt_lines) >= max_terms:
            break

    return _LIVE_GLOSSARY_HEADER + "".join(prompt_lines) if prompt_lines else ""


def match_full_glossary(source_text: str, source_lang: str, target_lang: str) -> list[dict]:
    """Scan all stored glossary entries and return matched rules, preferring newest entries on duplicates."""
    trimmed_text = str(source_text or "").strip()
    if not trimmed_text:
        return []
    newest_first_terms = list(reversed(glossary_manager.terms))
    return extract_text_terms(
        newest_first_terms,
        trimmed_text,
        source_lang,
        target_lang,
        compatible_lang_fn=_compatible_lang,
        lang_fn=_lang,
        fold_fn=_fold,
        contains_term_fn=_contains_term,
    )


def _target_present_in_translation(target_text: str, folded_translation: str) -> bool:
    folded_target = _normalize_compare_text(target_text)
    if not folded_target:
        return True
    if _contains_term(folded_translation, folded_target) or folded_target in folded_translation:
        return True
    # Allow inflected/article forms when every significant word (>= 4 chars) is present.
    significant_words = [word for word in _WORD_RE.findall(folded_target) if len(word) >= 4]
    if significant_words and all(word[: max(4, len(word) - 1)] in folded_translation for word in significant_words):
        return True
    return False


def find_missing_glossary_targets(matched_terms: list[dict], translated_text: str) -> list[dict]:
    """Return matched glossary terms whose expected target wording is absent from translated_text."""
    if not matched_terms:
        return []
    folded_translation = _normalize_compare_text(translated_text)
    return [
        term
        for term in matched_terms
        if not _target_present_in_translation(str(term.get("target") or ""), folded_translation)
    ]


def _build_strict_mt_instruction(source_lang: str, target_lang: str, matched_terms: list[dict]) -> str:
    src_tag = normalize_gemini_lang_code(source_lang)
    tgt_tag = normalize_gemini_lang_code(target_lang)
    src_label = "the speaker's language" if src_tag == "auto" else src_tag
    base_instruction = (
        f"You are a strict simultaneous interpreter from {src_label} into {tgt_tag}.\n"
        f"Output ONLY the natural {tgt_tag} translation. Never answer questions, never explain, never add commentary."
    )
    if not matched_terms:
        return base_instruction
    rules = "\n".join(
        f"- '{term['source']}' MUST be translated strictly as '{term['target']}'"
        for term in matched_terms
        if term.get("source") and term.get("target")
    )
    if not rules:
        return base_instruction
    return (
        f"{base_instruction}\n\n"
        "NON-NEGOTIABLE GLOSSARY REPLACEMENTS (even if literal dictionary meaning differs, "
        "you MUST use the exact target wording below and adjust grammar/articles around it naturally):\n"
        f"{rules}"
    )


async def translate_with_strict_glossary(
    api_key: str,
    source_text: str,
    source_lang: str,
    target_lang: str,
    matched_terms: list[dict],
    *,
    model: str | None = None,
    post_fn=None,
) -> str:
    """Translate text via fast Gemini Flash while enforcing matched glossary overrides."""
    instruction = _build_strict_mt_instruction(source_lang, target_lang, matched_terms)
    translated = await call_gemini_generate(
        api_key,
        [{"role": "user", "parts": [{"text": str(source_text)}]}],
        system_text=instruction,
        temperature=0.1,
        model=model,
        post_fn=post_fn,
    )
    return normalize_chinese_text(translated, target_lang).strip()


async def transcribe_wav_via_gemini(
    api_key: str,
    wav_bytes: bytes,
    source_lang: str,
    *,
    model: str | None = None,
    post_fn=None,
) -> str:
    """Transcribe a VAD speech WAV clip verbatim in source_lang using fast Gemini Flash."""
    src_tag = normalize_gemini_lang_code(source_lang)
    lang_hint = "the spoken language" if src_tag == "auto" else src_tag
    prompt = (
        f"Transcribe the spoken audio verbatim in {lang_hint}. "
        "Output ONLY the exact words spoken, without translation or commentary. Output empty string if only noise or silence."
    )
    encoded_wav = base64.b64encode(wav_bytes).decode("ascii")
    contents = [{
        "role": "user",
        "parts": [
            {"text": prompt},
            {"inlineData": {"mimeType": "audio/wav", "data": encoded_wav}},
        ],
    }]
    transcript = await call_gemini_generate(
        api_key, contents, temperature=0.0, model=model, post_fn=post_fn,
    )
    return normalize_chinese_text(transcript, source_lang).strip()


async def reconcile_receive_glossary_turn(
    *,
    api_key: str,
    direction_value: str,
    sentence_id: int,
    entry_id,
    source_text: str,
    translated_text: str,
    source_lang: str,
    target_lang: str,
    speaker_id: int,
    start_ms: int,
    end_ms: int,
    translate_fn=None,
) -> str | None:
    """Check a finished RECEIVE turn against the full glossary and silently patch missed terms."""
    matched_terms = match_full_glossary(source_text, source_lang, target_lang)
    if not matched_terms:
        return None
    missing_terms = find_missing_glossary_targets(matched_terms, translated_text)
    if not missing_terms:
        return None

    from core.gemini_live_capture import emit_translation_event

    translator = translate_fn or translate_with_strict_glossary
    try:
        corrected = await translator(api_key, source_text, source_lang, target_lang, matched_terms)
    except Exception as exc:
        logger.debug("RECEIVE strict glossary reconcile skipped: {}", redact_text(str(exc)))
        return None
    corrected_clean = normalize_chinese_text(corrected, target_lang).strip()
    if not corrected_clean or corrected_clean == str(translated_text or "").strip():
        return None

    if entry_id:
        history_manager.update_translation(entry_id, corrected_clean)
    emit_translation_event(
        direction_value, sentence_id, source_text, corrected_clean, True, speaker_id, start_ms, end_ms,
    )
    return corrected_clean


def schedule_receive_reconcile(
    loop,
    task_registry: set,
    *,
    api_key: str,
    direction_value: str,
    sentence_id: int,
    entry_id,
    source_text: str,
    translated_text: str,
    source_lang: str,
    target_lang: str,
    speaker_id: int,
    start_ms: int,
    end_ms: int,
) -> None:
    """Spawn a tracked background task to reconcile missed glossary targets on a RECEIVE turn."""
    if loop is None:
        return
    coro = reconcile_receive_glossary_turn(
        api_key=api_key, direction_value=direction_value, sentence_id=sentence_id,
        entry_id=entry_id, source_text=source_text, translated_text=translated_text,
        source_lang=source_lang, target_lang=target_lang, speaker_id=speaker_id,
        start_ms=start_ms, end_ms=end_ms,
    )
    task = loop.create_task(coro)
    task_registry.add(task)
    task.add_done_callback(task_registry.discard)


__all__ = [
    "GEMINI_FLASH_REST_MODEL",
    "GEMINI_LIVE_MAX_GLOSSARY_BYTES",
    "GEMINI_LIVE_MAX_GLOSSARY_TERMS",
    "find_missing_glossary_targets",
    "format_live_glossary_prompt",
    "match_full_glossary",
    "reconcile_receive_glossary_turn",
    "schedule_receive_reconcile",
    "transcribe_wav_via_gemini",
    "translate_with_strict_glossary",
]
