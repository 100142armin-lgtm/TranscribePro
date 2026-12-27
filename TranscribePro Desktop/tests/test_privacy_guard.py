"""Unit tests for receive-side Chinese privacy guard and silence auto-stop."""

import asyncio

import pytest

from core.privacy_guard import (
    ReceiveChineseGuard,
    ReceiveSilenceGuard,
    has_chinese_tail_switch,
    is_chinese_dominant_text,
    trigger_receive_privacy_auto_stop,
)


def test_is_chinese_dominant_text_filters_short_non_cn_and_japanese():
    assert is_chinese_dominant_text("大家今天主要对齐一下下周的发布计划") is True
    assert is_chinese_dominant_text("OK，好的") is False
    assert is_chinese_dominant_text("We need to review the API contract today.") is False
    assert is_chinese_dominant_text("今日は会議の時間を確認しましょう。") is False
    assert is_chinese_dominant_text("이것은 한국어 테스트 문장입니다.") is False


@pytest.mark.parametrize("source", ["zh", "zh-CN", "zh-Hant", "zh-TW", "auto", "fr", "ja", "ko"])
def test_chinese_guard_switch_controls_all_receive_languages(source):
    text = "这是一段完整的中文内部会议发言今天我们一起讨论"
    for enabled in (True, False):
        guard = ReceiveChineseGuard(enabled=enabled, source_lang=source)
        assert guard.is_active is enabled
        assert guard.observe_partial(text) == (enabled, enabled)
        assert guard.record_text(text) == (enabled, enabled)
        assert guard.record_text("Bonjour tout le monde") == (False, False)


def test_switch_changes_apply_during_receive():
    enabled = True
    guard = ReceiveChineseGuard(enabled=lambda: enabled, source_lang="zh")
    assert guard.record_text("大家现在开始开会") == (True, False)
    enabled = False
    assert guard.observe_partial("现在进行内部会议请所有人都认真听讲做好记录") == (False, False)
    enabled = True
    assert guard.record_text("大家现在开始开会") == (True, False)
    assert guard.record_text("我们先看第一件事") == (True, True)


def test_chinese_guard_requires_two_hits_within_window_and_resets_on_foreign():
    guard = ReceiveChineseGuard(enabled=True, source_lang="en", required_hits=2, window_sec=20.0)
    assert guard.is_active is True

    # First Chinese line is suppressed/flagged but does not immediately stop.
    assert guard.record_text("不好意思我先确认一下这个需求细节", now=100.0) == (True, False)
    # A normal English sentence resets the consecutive streak.
    assert guard.record_text("Let us continue with the architecture review.", now=103.0) == (False, False)
    assert guard.record_text("我们还是先按照内部方案来推进吧", now=105.0) == (True, False)
    # Second Chinese line outside the 20s window does not trip either.
    assert guard.record_text("请大家注意保密不要外传这份文档", now=130.0) == (True, False)
    # Another Chinese line within window triggers auto-stop.
    assert guard.record_text("下面我们来看一下具体预算明细", now=135.0) == (True, True)


def test_silence_guard_tracks_timeout_and_resets_on_voice_activity():
    disabled = ReceiveSilenceGuard(timeout_minutes=0, now=0.0)
    assert disabled.is_active is False
    assert disabled.observe_audio_level(0.0, now=9999.0) is False

    guard = ReceiveSilenceGuard(timeout_minutes=3, rms_threshold=0.012, now=1000.0)
    assert guard.is_active is True
    assert guard.observe_audio_level(0.002, now=1179.0) is False
    # Speech activity resets the silence timer.
    assert guard.observe_audio_level(0.05, now=1179.5) is False
    assert guard.observe_audio_level(0.002, now=1300.0) is False
    # Reaches 180s after last activity at 1179.5 -> 1359.5.
    assert guard.observe_audio_level(0.002, now=1360.0) is True


def test_observe_partial_stops_immediately_on_sustained_chinese():
    guard = ReceiveChineseGuard(enabled=True, source_lang="fr")
    # Short partial hides caption but waits before tripping.
    assert guard.observe_partial("你好，我们开始吧") == (True, False)
    # Sustained Chinese partial (18+ CJK chars) triggers immediate stop without waiting for final.
    assert guard.observe_partial("儿子在西班牙瓦伦西亚，快三年了。这期间我们俩换过两次居留卡了。") == (True, True)

    disabled = ReceiveChineseGuard(enabled=False, source_lang="fr")
    assert disabled.observe_partial("儿子在西班牙瓦伦西亚，快三年了。这期间我们俩换过两次居留卡了。") == (False, False)


def test_record_text_stops_on_single_sustained_chinese_utterance():
    guard = ReceiveChineseGuard(enabled=True, source_lang="fr")
    assert guard.record_text("儿子在西班牙瓦伦西亚，快三年了。这期间我们俩换过两次居留卡了。", now=10.0) == (True, True)


def test_trigger_receive_privacy_auto_stop_emits_stopped_even_on_error(monkeypatch):
    from core import pipeline as pipeline_mod

    emitted: list[tuple[str, dict]] = []
    stop_calls = 0

    async def _failing_stop():
        nonlocal stop_calls
        stop_calls += 1
        raise RuntimeError("teardown warning")

    monkeypatch.setattr(pipeline_mod.translation_manager, "emit", lambda kind, data: emitted.append((kind, data)))
    monkeypatch.setattr(pipeline_mod.translation_manager, "stop_receive", _failing_stop)

    async def _exercise():
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _loop, _ctx: None)
        trigger_receive_privacy_auto_stop(loop, "chinese_detected")
        await asyncio.sleep(0.02)

    asyncio.run(_exercise())
    assert stop_calls == 1
    assert ("privacy_auto_stop", {"direction": "receive", "reason": "chinese_detected"}) in emitted
    assert ("status", {"direction": "receive", "status": "Stopped", "running": False}) in emitted


def test_mixed_turn_tail_switch_triggers_immediate_stop():
    mixed = "Sur la poursuite de la vérité. Comment poursuivre la vérité ? 31.中涉及我们今天的内部安排讨论"
    assert has_chinese_tail_switch(mixed) is True
    assert has_chinese_tail_switch("Bonjour tout le monde, merci d'être présents aujourd'hui.") is False

    guard = ReceiveChineseGuard(enabled=True, source_lang="fr")
    assert guard.observe_partial(mixed) == (True, True)
    assert guard.record_text(mixed, now=50.0) == (True, True)


@pytest.mark.parametrize("source", ["fr", "zh", "zh-Hant"])
def test_short_chinese_fragments_suppressed_and_cumulative_stop(source):
    guard = ReceiveChineseGuard(enabled=True, source_lang=source, cumulative_min_cjk=12, window_sec=20.0)
    # 3-5 char Chinese partials are hidden without tripping immediately.
    assert guard.observe_partial("一项是") == (True, False)
    assert guard.observe_partial("与各组") == (True, False)

    # Short fragments accumulate across consecutive turns until >= 12 CJK chars.
    assert guard.record_text("一项是", now=10.0) == (True, False)
    assert guard.record_text("与各组", now=12.0) == (True, False)
    assert guard.record_text("听得到吗", now=14.0) == (True, False)
    assert guard.record_text("好的开始", now=16.0) == (True, True)

    # Foreign speech clears cumulative counter.
    assert guard.record_text("Merci beaucoup pour votre patience aujourd'hui.", now=18.0) == (False, False)
    assert guard.record_text("一项是", now=19.0) == (True, False)
