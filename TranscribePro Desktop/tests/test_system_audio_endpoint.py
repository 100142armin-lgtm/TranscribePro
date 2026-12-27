"""A headset's identical input/output names must not select its microphone."""
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from core import audio_capture as ac


@pytest.fixture(autouse=True)
def fake_com(monkeypatch):
    import ctypes

    monkeypatch.setattr(ctypes, "OleDLL", lambda _: SimpleNamespace(
        CoInitializeEx=lambda *_: 0, CoUninitialize=lambda: None,
    ), raising=False)


def test_system_capture_selects_output_endpoint_id(monkeypatch):
    speaker = SimpleNamespace(name="USB Headset", id="output-endpoint")
    monkeypatch.setattr(ac.sc, "default_speaker", lambda: speaker)
    selected = []

    def get_microphone(device_id, include_loopback):
        selected.append((device_id, include_loopback))
        assert device_id == speaker.id, "Name lookup can select the headset microphone"
        return SimpleNamespace(id=device_id, isloopback=True, recorder=lambda **_: nullcontext())

    monkeypatch.setattr(ac.sc, "get_microphone", get_microphone)
    capture = ac.SystemAudioCapture()
    capture._run()  # Initialize and close without recording audio.
    assert capture._error is None
    assert capture._ready.is_set()
    assert selected == [("output-endpoint", True)]


@pytest.fixture
def outputs(monkeypatch):
    a = SimpleNamespace(id="a", name="Headset")
    b = SimpleNamespace(id="b", name="Headset")
    state = SimpleNamespace(a=a, b=b, default=a, events=[], now=0, disconnected=False)

    def record(endpoint, numframes):
        state.now += 0.3
        if state.disconnected:
            raise OSError("Device disconnected")
        return np.full((numframes, 1), 1 if endpoint == "a" else 2, dtype=np.float32)

    @contextmanager
    def recorder(endpoint, **kwargs):
        state.events.append(("open", endpoint))
        try:
            yield SimpleNamespace(record=lambda numframes: record(endpoint, numframes))
        finally:
            state.events.append(("close", endpoint))

    def loopback(endpoint, include_loopback):
        assert include_loopback
        return SimpleNamespace(id=endpoint, isloopback=True, recorder=lambda **kw: recorder(endpoint, **kw))

    monkeypatch.setattr(ac, "time", SimpleNamespace(monotonic=lambda: state.now))
    monkeypatch.setattr(ac.sc, "all_speakers", lambda: [a, b])
    monkeypatch.setattr(ac.sc, "default_speaker", lambda: state.default)
    monkeypatch.setattr(ac.sc, "get_microphone", loopback)
    return state


@pytest.mark.parametrize("device", [None, "system:default"])
def test_follows_default_by_id_without_restarting_session(outputs, device):
    capture = ac.SystemAudioCapture(device)
    capture.playback_canceller = Mock(cancel_frame=lambda data: data)
    data = []

    def collect(frame):
        data.append(frame[0])
        if len(data) == 2:
            outputs.default = outputs.b
        if len(data) == 5:
            capture.stop()

    capture.add_callback(collect)
    capture.start()
    if capture._thread:
        capture._thread.join(2)
    assert data == [1, 1, 2, 2, 2]
    assert outputs.events == [("open", "a"), ("close", "a"), ("open", "b"), ("close", "b")]
    assert capture.playback_canceller.reset.call_count == 2
    assert capture._error is None


def test_explicit_output_stays_fixed(outputs):
    capture = ac.SystemAudioCapture("system:Headset")
    outputs.default = outputs.b
    capture._running = True
    frames = capture._loopback_frames()
    for _ in range(5):
        assert next(frames)[0, 0] == 1
    frames.close()
    assert outputs.events == [("open", "a"), ("close", "a")]


def test_disconnect_retries_until_replacement_then_stop_interrupts_wait(outputs, monkeypatch):
    capture = ac.SystemAudioCapture("system:default")
    capture._running = True
    frames = capture._loopback_frames()
    assert next(frames)[0, 0] == 1
    outputs.disconnected = True
    waits = []

    def retry(delay):
        waits.append(delay)
        if len(waits) == 1:
            outputs.default = None
        elif len(waits) == 2:
            outputs.disconnected = False
            outputs.default = outputs.b
        else:
            capture.stop()

    monkeypatch.setattr(capture._stop_event, "wait", retry)
    assert next(frames)[0, 0] == 2
    outputs.disconnected = True
    assert next(frames, None) is None
    assert waits == [0.5] * 3
    assert outputs.events == [("open", "a"), ("close", "a"), ("open", "b"), ("close", "b")]


def test_initial_failure_does_not_retry_or_capture_microphone(outputs, monkeypatch):
    monkeypatch.setattr(ac.sc, "get_microphone", lambda *a, **kw: SimpleNamespace(id="a", isloopback=False))
    with pytest.raises(RuntimeError, match="failed to start"):
        ac.SystemAudioCapture("system:default").start()


def test_callback_error_is_not_a_device_disconnect(outputs, monkeypatch):
    capture = ac.SystemAudioCapture("system:default")
    capture._running = True
    callback = Mock(side_effect=ValueError("consumer failed"))
    capture.add_callback(callback)
    monkeypatch.setattr(capture._stop_event, "wait", lambda _: capture.stop())
    capture._run()
    assert isinstance(capture._error, ValueError)
    assert callback.call_count == 1
    assert outputs.events == [("open", "a"), ("close", "a")]
