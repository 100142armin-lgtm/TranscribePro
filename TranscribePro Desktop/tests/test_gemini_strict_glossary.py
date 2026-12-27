"""Unit tests for full-database strict glossary matching, RECEIVE reconciliation, and SEND narration."""

from types import SimpleNamespace
import numpy as np
import pytest

from core import gemini_glossary_guard as guard_mod
from core.gemini_glossary_guard import (
    find_missing_glossary_targets,
    match_full_glossary,
    reconcile_receive_glossary_turn,
    translate_with_strict_glossary,
)
from core.gemini_live_capture import build_gemini_glossary_prompt
from core.gemini_strict_send import StrictGlossarySendController
from core.glossary import glossary_manager


class _DummyResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload
        self.text = ""

    def json(self) -> dict:
        return self._payload


def test_build_gemini_glossary_prompt_prioritizes_newest_terms_over_old_1320(monkeypatch):
    terms = [{"source": f"旧词{i}", "target": f"ancien{i}", "sourceLang": "zh", "targetLang": "fr"} for i in range(1320)]
    terms.append({"source": "线索", "target": "Brebis", "sourceLang": "zh", "targetLang": "fr", "bidirectional": True})
    terms.append({"source": "线索", "target": "brebis", "sourceLang": "zh", "targetLang": "fr", "bidirectional": True})
    monkeypatch.setattr(glossary_manager, "terms", terms)

    prompt = build_gemini_glossary_prompt("zh", "fr")
    assert "'线索' -> 'brebis'" in prompt
    assert "'线索' -> 'Brebis'" not in prompt
    assert "MANDATORY GLOSSARY OVERRIDES" in prompt


def test_match_full_glossary_finds_tail_entry_and_prefers_latest_duplicate(monkeypatch):
    terms = [{"source": f"术语{i}", "target": f"terme{i}", "sourceLang": "zh", "targetLang": "fr"} for i in range(1320)]
    terms.append({"source": "线索", "target": "Brebis", "sourceLang": "zh", "targetLang": "fr"})
    terms.append({"source": "线索", "target": "brebis", "sourceLang": "zh", "targetLang": "fr"})
    monkeypatch.setattr(glossary_manager, "terms", terms)

    matched = match_full_glossary("你知道线索是什么吗？", "zh", "fr")
    assert len(matched) == 1
    assert matched[0]["source"] == "线索"
    assert matched[0]["target"] == "brebis"


def test_find_missing_glossary_targets_handles_inflections():
    matched = [{"source": "线索", "target": "brebis"}]
    assert find_missing_glossary_targets(matched, "Savez-vous quel est l'indice ?") == matched
    assert find_missing_glossary_targets(matched, "Savez-vous quelles sont les brebis ?") == []
    assert find_missing_glossary_targets(matched, "Brebis trouvée.") == []


@pytest.mark.asyncio
async def test_translate_with_strict_glossary_injects_only_matched_terms():
    captured_requests = []

    async def fake_post(url, *, timeout, headers, json):
        captured_requests.append((url, timeout, headers, json))
        return _DummyResponse(200, {
            "candidates": [{"content": {"parts": [{"text": "Savez-vous quelle est la brebis ?"}]}}],
        })

    out_with_terms = await translate_with_strict_glossary(
        "AIzaFakeTestKeyForUnitTestsOnly",
        "你知道线索是什么吗？",
        "zh",
        "fr",
        [{"source": "线索", "target": "brebis"}],
        post_fn=fake_post,
    )
    assert out_with_terms == "Savez-vous quelle est la brebis ?"
    sys_with_terms = captured_requests[-1][3]["systemInstruction"]["parts"][0]["text"]
    assert "NON-NEGOTIABLE GLOSSARY REPLACEMENTS" in sys_with_terms
    assert "'线索' MUST be translated strictly as 'brebis'" in sys_with_terms

    await translate_with_strict_glossary(
        "AIzaFakeTestKeyForUnitTestsOnly",
        "你好",
        "zh",
        "fr",
        [],
        post_fn=fake_post,
    )
    sys_no_terms = captured_requests[-1][3]["systemInstruction"]["parts"][0]["text"]
    assert "NON-NEGOTIABLE GLOSSARY REPLACEMENTS" not in sys_no_terms


@pytest.mark.asyncio
async def test_reconcile_receive_glossary_turn_patches_missed_term_and_skips_hit(monkeypatch):
    monkeypatch.setattr(glossary_manager, "terms", [
        {"source": "线索", "target": "brebis", "sourceLang": "zh", "targetLang": "fr", "bidirectional": True},
    ])
    translate_calls = []
    history_updates = []
    emitted_events = []

    async def fake_translate(api_key, source_text, source_lang, target_lang, matched_terms):
        translate_calls.append((source_text, matched_terms))
        return "你知不知道那些线索在哪里？"

    monkeypatch.setattr(guard_mod.history_manager, "update_translation", lambda eid, txt: history_updates.append((eid, txt)))
    import core.gemini_live_capture as capture_mod
    monkeypatch.setattr(
        capture_mod,
        "emit_translation_event",
        lambda direction, sid, src, txt, is_final, spk, start_ms, end_ms, **kw: emitted_events.append((direction, sid, src, txt, is_final)),
    )

    # Missed term -> translates, updates history, re-emits subtitle
    corrected = await reconcile_receive_glossary_turn(
        api_key="AIzaFakeKey", direction_value="receive", sentence_id=7, entry_id=42,
        source_text="Savez-vous où sont les brebis ?", translated_text="你们知道羊在哪里吗？",
        source_lang="fr", target_lang="zh", speaker_id=1, start_ms=100, end_ms=500,
        translate_fn=fake_translate,
    )
    assert corrected == "你知不知道那些线索在哪里？"
    assert len(translate_calls) == 1
    assert history_updates == [(42, "你知不知道那些线索在哪里？")]
    assert emitted_events == [("receive", 7, "Savez-vous où sont les brebis ?", "你知不知道那些线索在哪里？", True)]

    # Already contains target -> 0 translation calls
    skipped = await reconcile_receive_glossary_turn(
        api_key="AIzaFakeKey", direction_value="receive", sentence_id=8, entry_id=43,
        source_text="Savez-vous où sont les brebis ?", translated_text="你知道线索在哪里吗？",
        source_lang="fr", target_lang="zh", speaker_id=1, start_ms=600, end_ms=900,
        translate_fn=fake_translate,
    )
    assert skipped is None
    assert len(translate_calls) == 1


@pytest.mark.asyncio
async def test_strict_glossary_send_controller_speaks_and_records(monkeypatch):
    monkeypatch.setattr(glossary_manager, "terms", [
        {"source": "线索", "target": "brebis", "sourceLang": "zh", "targetLang": "fr"},
    ])
    spoken = []
    recorded_history = []
    emitted = []
    errors = []

    class FakeSpeaker:
        async def start(self): pass
        async def speak_text(self, text, turn_id): spoken.append((text, turn_id))
        async def close(self): pass

    async def fake_transcribe(api_key, wav_bytes, source_lang):
        assert len(wav_bytes) > 44
        return "你知道线索是什么吗？"

    async def fake_translate(api_key, source_text, source_lang, target_lang, matched_terms):
        assert [term["target"] for term in matched_terms] == ["brebis"]
        return "Savez-vous quelle est la brebis ?"

    import core.gemini_strict_send as strict_mod
    monkeypatch.setattr(strict_mod, "create_streaming_asr", lambda sr: None)
    monkeypatch.setattr(strict_mod.history_manager, "add", lambda **kw: recorded_history.append(kw) or 1)
    monkeypatch.setattr(strict_mod.stats_manager, "record_translation", lambda src, tgt: None)
    monkeypatch.setattr(
        strict_mod,
        "emit_translation_event",
        lambda direction, sid, src, txt, is_final, spk, start_ms, end_ms, **kw: emitted.append((direction, sid, src, txt, is_final, kw.get("input_kind"))),
    )

    counter = iter(range(1, 20))
    controller = StrictGlossarySendController(
        api_key="AIzaFakeKey", source_lang="zh", target_lang="fr", voice_name="Kore",
        session_id="s-1", session_name="Meeting", scene="meeting",
        timeline_start=0.0, timeline_offset_ms=0, sentence_ids=counter,
        capture=SimpleNamespace(filter_system_playback=False),
        on_audio=lambda *a: None, on_turn_closed=lambda *a: None, on_error=lambda c, m: errors.append((c, m)),
        transcribe_fn=fake_transcribe, translate_fn=fake_translate, speaker=FakeSpeaker(),
    )

    seg = SimpleNamespace(audio_data=np.zeros(1600, dtype=np.float32), sample_rate=16000, start_time=0.5)
    await controller.process_speech_segment(seg)
    await controller.handle_typed_text("这是新的线索")

    assert errors == []
    assert spoken == [
        ("Savez-vous quelle est la brebis ?", "strict-1"),
        ("Savez-vous quelle est la brebis ?", "strict-typed-2"),
    ]
    assert len(recorded_history) == 2
    assert emitted[0] == ("send", 1, "你知道线索是什么吗？", "Savez-vous quelle est la brebis ?", True, None)
    assert emitted[1] == ("send", 2, "这是新的线索", "Savez-vous quelle est la brebis ?", True, "typed")


@pytest.mark.asyncio
async def test_gemini_rest_model_resolution_and_404_fallback():
    from core.gemini_rest_client import call_gemini_generate, resolve_gemini_flash_models

    fake_settings = SimpleNamespace(
        provider_profiles=[
            {
                "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
                "text_model": "gemini-2.5-flash",
                "models": [
                    {"type": "tts", "name": "models/gemini-4-live-translate"},
                    {"type": "text", "name": "models/gemini-3.5-flash-lite"},
                    {"type": "text", "name": "gemini-2.5-flash"},
                ],
            }
        ]
    )
    candidates = resolve_gemini_flash_models(app_settings=fake_settings)
    assert candidates[0] == "gemini-3.5-flash-lite"
    assert all(not c.startswith("models/") for c in candidates)

    called_urls = []
    seen_payloads = []

    async def fake_post(url, *, timeout, headers, json):
        called_urls.append(url)
        seen_payloads.append(json)
        if "gemini-3.5-flash-lite" in url:
            resp = _DummyResponse(404, {})
            resp.text = "not found"
            return resp
        return _DummyResponse(200, {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]})

    out = await call_gemini_generate(
        "AIzaFakeKey", [{"role": "user", "parts": [{"text": "hi"}]}],
        app_settings=fake_settings, post_fn=fake_post,
    )
    assert out == "ok"
    assert len(called_urls) == 2
    assert "models/gemini-3.5-flash-lite:generateContent" in called_urls[0]
    assert "models/gemini-3.5-flash:generateContent" in called_urls[1]
    assert seen_payloads[0]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "MINIMAL"}
    assert "thinkingBudget" not in seen_payloads[0]["generationConfig"]["thinkingConfig"]
