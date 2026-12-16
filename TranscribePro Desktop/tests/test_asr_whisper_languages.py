"""Verify all UI language codes normalize safely for Whisper cloud and local ASR."""

from faster_whisper.tokenizer import _LANGUAGE_CODES

from core.asr_engine import _normalize_whisper_language

ALL_APP_LANG_CODES = [
    "auto", "zh", "en", "ja", "ko", "fr", "de", "es", "ru", "pt", "it",
    "vi", "th", "ar", "hi", "id", "ms", "tr", "nl", "pl", "sv", "da",
    "fi", "no", "cs", "mg", "sw", "fil", "uk", "ne", "ro", "bg", "my",
    "hu", "el", "sr", "sk", "mn", "hmn", "he", "km", "lo", "hr", "ka",
    "hy", "lt", "ht",
]


def test_every_app_language_normalizes_for_whisper():
    for code in ALL_APP_LANG_CODES:
        normalized = _normalize_whisper_language(code)
        assert normalized is None or normalized in _LANGUAGE_CODES, (
            f"App code {code!r} normalized to {normalized!r}, which Whisper rejects"
        )

    assert _normalize_whisper_language("fil") == "tl"
    assert _normalize_whisper_language("fil-PH") == "tl"
    assert _normalize_whisper_language("hmn") is None
    assert _normalize_whisper_language("zh-CN") == "zh"
    assert _normalize_whisper_language("pt-PT") == "pt"
    assert _normalize_whisper_language("pt-BR") == "pt"
    assert _normalize_whisper_language("uk") == "uk"
