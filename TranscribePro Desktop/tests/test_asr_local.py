import numpy as np
import pytest


def test_local_status_rejects_previous_device_configuration(monkeypatch):
    from config import MODELS_DIR, settings
    from core.asr_engine import ASRManager
    manager = ASRManager()
    monkeypatch.setattr(manager, '_faster_whisper_available', lambda: True)
    monkeypatch.setattr(settings, 'asr_local_model', 'tiny')
    monkeypatch.setattr(settings, 'asr_local_device', 'cpu')
    monkeypatch.setattr(settings, 'asr_local_compute_type', 'int8')
    manager._local_model = object()
    manager._local_model_key = ('tiny', 'cpu', 'int8', str(MODELS_DIR.resolve()))
    assert manager.local_status()['loaded'] is True
    monkeypatch.setattr(settings, 'asr_local_device', 'cuda')
    assert manager.local_status()['loaded'] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(("language", "recognized", "expected"), [
    ("en", " hello world ", "hello world"),
    ("zh", " 請開會 ", "请开会"),
])
async def test_local_asr_uses_mock_model(monkeypatch, language, recognized, expected):
    from config import settings
    from core.asr_engine import ASRManager

    manager = ASRManager()
    monkeypatch.setattr(settings, "asr_engine", "local")
    monkeypatch.setattr(settings, "asr_local_model", "tiny")
    monkeypatch.setattr(settings, "asr_local_device", "cpu")
    monkeypatch.setattr(settings, "asr_local_compute_type", "int8")

    class FakeSegment:
        text = recognized

    class FakeInfo:
        pass

    class FakeModel:
        def transcribe(self, audio, **kwargs):
            assert isinstance(audio, np.ndarray)
            assert audio.dtype == np.float32
            assert kwargs.get("vad_filter") is False
            assert kwargs["initial_prompt"] is None
            return [FakeSegment()], FakeInfo()

    monkeypatch.setattr(manager, "_ensure_local_model", lambda: FakeModel())
    monkeypatch.setattr(manager, "_glossary_prompt", lambda: "")

    audio = np.zeros(16000, dtype=np.float32)
    audio[100:400] = 0.1
    text, lang, provider = await manager.transcribe(audio, sample_rate=16000, language=language)
    assert text == expected
    assert lang == language
    assert provider.startswith("local:")


@pytest.mark.asyncio
async def test_local_asr_missing_package_message(monkeypatch):
    from config import settings
    from core.asr_engine import ASRManager

    manager = ASRManager()
    monkeypatch.setattr(settings, "asr_engine", "local")

    def boom():
        raise RuntimeError("faster-whisper is not installed. Run: pip install faster-whisper")

    monkeypatch.setattr(manager, "_ensure_local_model", boom)

    with pytest.raises(RuntimeError, match="faster-whisper"):
        await manager.transcribe(np.zeros(8000, dtype=np.float32), sample_rate=16000, language="en")


def test_local_status_reports_package(monkeypatch):
    from core.asr_engine import ASRManager

    manager = ASRManager()
    monkeypatch.setattr(manager, "_faster_whisper_available", lambda: False)
    status = manager.local_status()
    assert status["available"] is False
    assert status["engine"] == "faster-whisper"
    assert "models_dir" in status


def test_asr_engine_accepts_local():
    from config import Settings

    s = Settings(asr_engine="local", asr_local_model="base", asr_local_device="cpu")
    assert s.asr_engine == "local"
    assert s.asr_local_model == "base"


def test_asr_engine_rejects_unknown_local_model():
    from config import Settings

    s = Settings(asr_local_model="not-a-model")
    assert s.asr_local_model == "tiny"


@pytest.mark.asyncio
async def test_local_asr_falls_back_to_cpu_and_retries_on_cublas_runtime_error(monkeypatch):
    """Reproduces the exact Windows runtime failure when cublas64_12.dll is missing."""
    from config import settings
    from core.asr_engine import ASRManager

    manager = ASRManager()
    monkeypatch.setattr(settings, "asr_engine", "local")
    monkeypatch.setattr(settings, "asr_local_model", "small")
    monkeypatch.setattr(settings, "asr_local_device", "cuda")
    monkeypatch.setattr(settings, "asr_local_compute_type", "int8")
    monkeypatch.setattr(manager, "_glossary_prompt", lambda: "")

    class FakeSegment:
        text = "hello from cpu fallback"

    class FakeInfo:
        language = "en"

    class BrokenCudaModel:
        def transcribe(self, audio, **kwargs):
            raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")

    class WorkingCpuModel:
        def transcribe(self, audio, **kwargs):
            return [FakeSegment()], FakeInfo()

    calls = []

    def fake_ensure():
        calls.append(manager._cuda_disabled)
        return WorkingCpuModel() if manager._cuda_disabled else BrokenCudaModel()

    monkeypatch.setattr(manager, "_ensure_local_model", fake_ensure)

    audio = np.ones(16000, dtype=np.float32) * 0.1
    text, lang, provider = await manager.transcribe(audio, sample_rate=16000, language="en")
    assert text == "hello from cpu fallback"
    assert lang == "en"
    assert provider == "local:small"
    assert manager._cuda_disabled is True
    assert calls == [False, True]


def test_ensure_local_model_uses_cpu_when_cuda12_preflight_fails(monkeypatch):
    import sys
    from types import SimpleNamespace
    from config import settings
    import core.asr_engine as asr_mod

    manager = asr_mod.ASRManager()
    monkeypatch.setattr(settings, "asr_local_model", "small")
    monkeypatch.setattr(settings, "asr_local_device", "cuda")
    monkeypatch.setattr(settings, "asr_local_compute_type", "float16")
    monkeypatch.setattr(asr_mod, "_probe_windows_cuda12_dlls", lambda: False)

    seen = {}

    class FakeWhisperModel:
        def __init__(self, model_size, device=None, compute_type=None, download_root=None):
            seen.update(model_size=model_size, device=device, compute_type=compute_type)

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=FakeWhisperModel))
    model = manager._ensure_local_model()
    assert isinstance(model, FakeWhisperModel)
    assert seen == {"model_size": "small", "device": "cpu", "compute_type": "int8"}
    assert manager._cuda_disabled is True
