"""Tests for long-monologue breath segmentation and streaming repetition guard."""

import base64

import numpy as np
import pytest

from core.gemini_live_stability import LongTurnBreakTracker, collapse_streaming_repetition
from core.gemini_live_turn import GeminiLiveTurnAssembler


def test_collapse_streaming_repetition_stops_chinese_and_french_runaway_loops():
    zh_text = (
        "全能神教会的查经班将于每周一晚上聚会，了解上帝，理解聚会"
        "并跟随圣灵。以及聚会的道路。并跟随圣灵。以及聚会的道路。并跟随圣灵。以及聚会的道路。并跟随"
    )
    zh_clean, zh_hit = collapse_streaming_repetition(zh_text)
    assert zh_hit is True
    assert zh_clean == "全能神教会的查经班将于每周一晚上聚会，了解上帝，理解聚会并跟随圣灵。以及聚会的道路。"

    fr_text = (
        "les mystères de la Bible connaître Dieu comprendre les réunions "
        "et suivre le Saint-Esprit ainsi que le chemin des réunions "
        "et suivre le Saint-Esprit ainsi que le chemin des réunions. "
        "et suivre le Saint-Esprit ainsi que le chemin des réunions. et suivre le"
    )
    fr_clean, fr_hit = collapse_streaming_repetition(fr_text)
    assert fr_hit is True
    assert fr_clean.endswith("et suivre le Saint-Esprit ainsi que le chemin des réunions")


def test_collapse_streaming_repetition_preserves_natural_emphasis_and_normal_text():
    for safe in (
        "是的，是的，好的好的，阿门，阿门。",
        "Amen, Amen, Oui, oui, je sais très bien.",
        "许多地质学家预测地震等重大灾害将频繁发生。",
    ):
        cleaned, hit = collapse_streaming_repetition(safe)
        assert hit is False
        assert cleaned == safe


def test_long_turn_break_tracker_rotates_on_breath_hard_cap_and_loop():
    tracker = LongTurnBreakTracker(
        soft_seconds=35.0,
        soft_min_chars=120,
        breath_pause_seconds=0.28,
        fallback_breath_seconds=55.0,
        fallback_pause_seconds=0.35,
        hard_seconds=90.0,
        cooldown_seconds=15.0,
    )
    loud_pcm = (np.ones(1600, dtype=np.int16) * 5000).tobytes()
    quiet_pcm = np.zeros(1600, dtype=np.int16).tobytes()

    tracker.observe_audio_chunk(loud_pcm, now=10.0)
    assert not tracker.should_rotate_turn(
        turn_started_at=0.0, turn_text_len=200, is_typed=False, loop_detected=False, ends_with_sentence=True, now=20.0,
    )

    # Tier 1 (35s+): 280ms breath pause WITHOUT terminal sentence punctuation must NOT split mid-clause.
    tracker.observe_audio_chunk(loud_pcm, now=35.9)
    tracker.observe_audio_chunk(quiet_pcm, now=36.0)
    tracker.observe_audio_chunk(quiet_pcm, now=36.35)
    assert not tracker.should_rotate_turn(
        turn_started_at=0.0, turn_text_len=200, is_typed=False, loop_detected=False, ends_with_sentence=False, now=36.35,
    )
    # Once a terminal sentence boundary is reached during that breath pause, rotate cleanly.
    assert tracker.should_rotate_turn(
        turn_started_at=0.0, turn_text_len=200, is_typed=False, loop_detected=False, ends_with_sentence=True, now=36.35,
    )

    # Cooldown blocks immediate re-rotation, then Tier 2 fallback rotates at 55s+ on a 350ms pause without punctuation.
    tracker.mark_rotated(now=36.35)
    assert not tracker.should_rotate_turn(
        turn_started_at=36.5, turn_text_len=200, is_typed=False, loop_detected=True, ends_with_sentence=True, now=40.0,
    )
    tracker.observe_audio_chunk(quiet_pcm, now=55.9)
    tracker.observe_audio_chunk(quiet_pcm, now=56.3)
    assert tracker.should_rotate_turn(
        turn_started_at=0.0, turn_text_len=200, is_typed=False, loop_detected=False, ends_with_sentence=False, now=56.3,
    )

    # Tier 3 hard anti-loop ceiling at 90s rotates even during continuous speech; loop rotates immediately; typed never rotates.
    tracker.observe_audio_chunk(loud_pcm, now=91.0)
    assert tracker.should_rotate_turn(
        turn_started_at=0.0, turn_text_len=200, is_typed=False, loop_detected=False, ends_with_sentence=False, now=91.0,
    )
    assert tracker.should_rotate_turn(
        turn_started_at=60.0, turn_text_len=80, is_typed=False, loop_detected=True, ends_with_sentence=False, now=65.0,
    )
    assert not tracker.should_rotate_turn(
        turn_started_at=0.0, turn_text_len=200, is_typed=True, loop_detected=True, ends_with_sentence=True, now=95.0,
    )


@pytest.mark.asyncio
async def test_turn_assembler_mutes_looping_audio_and_fires_callback():
    transcripts = []
    audio_chunks = []
    loops = []
    pcm = base64.b64encode((np.ones(480, dtype=np.int16) * 600).tobytes()).decode("ascii")
    assembler = GeminiLiveTurnAssembler(
        on_transcript=lambda turn, final: transcripts.append((turn["translated_text"], final)),
        on_audio=lambda data, _tid: audio_chunks.append(data),
        on_loop_detected=lambda: loops.append(True),
    )

    fragments = [
        "并跟随圣灵。",
        "以及聚会的道路。",
        "并跟随圣灵。",
        "以及聚会的道路。",
        "并跟随圣灵。",
        "以及聚会的道路。",
    ]
    for idx, frag in enumerate(fragments):
        assembler.process_server_content({
            "outputTranscription": {"text": frag},
            "modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": pcm}}]},
        })
        if idx < 5:
            assert len(audio_chunks) == idx + 1

    assert len(loops) == 1
    assert transcripts[-1][0] == "并跟随圣灵。以及聚会的道路。"
    # Subsequent audio frame is muted during the loop cooldown window.
    assembler.process_server_content({"modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": pcm}}]}})
    assert len(audio_chunks) == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("frames,expected", [
    ([("First half", ""), ("", "First half and second half")], "First half and second half"),
    ([("", "First half and second half"), ("First half", "")], "First half and second half"),
    ([("We need", ""), ("", "different words")], "We need different words"),
    ([("Bonjour", "Bonjour le monde")], "Bonjour le monde"),
    ([("Bonjour tout", ""), ("", "tout le monde")], "Bonjour tout le monde"),
    ([("First half", ""), ("", "and second half")], "First half and second half"),
    ([("\u4eca\u5929", ""), ("", "\u6211\u4eec\u4e00\u8d77")], "\u4eca\u5929\u6211\u4eec\u4e00\u8d77"),
    ([("First", ""), ("", "First draft"), (" choice", "")], "First choice"),
    ([("First", ""), ("", "First half and more"), (" half", "")], "First half and more"),
    ([("First", ""), ("", "First draft"), ("", "First revision")], "First revision"),
])
async def test_live_preserves_pending_tail(frames, expected):
    events = []
    turns = GeminiLiveTurnAssembler(on_transcript=lambda turn, final: events.append((turn["original_text"], final)))
    for confirmed, interim in frames:
        turns.process_server_content({"inputTranscription": {"text": confirmed},
                                      "interimInputTranscription": {"text": interim}})
    assert events[-1] == (expected, False)
    turns.process_server_content({"turnComplete": True})
    assert events[-1] == (expected, True)
    assert sum(final for _, final in events) == 1


@pytest.mark.asyncio
async def test_live_idle_tail_late_correction_and_next_turn():
    events = []
    turns = GeminiLiveTurnAssembler(on_transcript=lambda turn, final: events.append((turn, final)))
    turns.process_server_content({"inputTranscription": {"text": "Good"}})
    turns.process_server_content({"interimInputTranscription": {"text": "Good mourning"}})
    turns._on_idle()
    assert not events[-1][1]
    turns.process_server_content({"inputTranscription": {"text": " morning"}, "turnComplete": True})
    assert events[-1][0]["original_text"] == "Good morning"
    assert events[0][0]["turn_id"] == events[-1][0]["turn_id"]
    turns.process_server_content({"inputTranscription": {"text": "Next"}})
    turns._on_idle()
    assert [turn["original_text"] for turn, final in events if final] == ["Good morning", "Next"]


@pytest.mark.asyncio
async def test_live_pending_tail_eventually_finalizes_without_more_packets():
    import asyncio
    events = []
    turns = GeminiLiveTurnAssembler(on_transcript=lambda turn, final: events.append((turn, final)))
    turns.process_server_content({"inputTranscription": {"text": "First"},
                                  "interimInputTranscription": {"text": "First half"},
                                  "outputTranscription": {"text": "Premiere partie"}})
    await asyncio.sleep(2.35)
    assert [turn["original_text"] for turn, final in events if final] == ["First half"]
    assert events[-1][0]["translated_text"] == "Premiere partie"
    assert turns._finalize_handle is None

@pytest.mark.asyncio
async def test_live_generation_complete_allows_pending_correction():
    events = []
    turns = GeminiLiveTurnAssembler(on_transcript=lambda turn, final: events.append((turn["original_text"], final)))
    turns.process_server_content({"inputTranscription": {"text": "Good"},
                                  "interimInputTranscription": {"text": "Good mourning"},
                                  "generationComplete": True})
    assert events == [("Good mourning", False)]
    turns.process_server_content({"inputTranscription": {"text": "Good morning"}, "turnComplete": True})
    assert [text for text, final in events if final] == ["Good morning"]
    assert turns._finalize_handle is None
