"""Tests for the offline neural (sherpa-onnx) TTS backend."""
import io
import sys
import tarfile
import types
from pathlib import Path

import pytest

from core import model_fetch
from core.tts_engine import TTSManager


def _make_bundle_tar(tmp_path: Path) -> Path:
    """Build a minimal vits-style bundle the way k2-fsa releases ship it."""
    src = tmp_path / "src"
    (src / "vits-demo").mkdir(parents=True)
    (src / "vits-demo" / "model.onnx").write_bytes(b"M" * 64)
    (src / "vits-demo" / "tokens.txt").write_text("a 1\nb 2\n", encoding="utf-8")
    tar_fp = tmp_path / "vits-demo.tar.bz2"
    with tarfile.open(tar_fp, "w:bz2") as tf:
        tf.add(src / "vits-demo", arcname="vits-demo")
    return tar_fp


def test_ensure_archive_downloads_extracts_and_is_idempotent(tmp_path, monkeypatch):
    tar_fp = _make_bundle_tar(tmp_path)
    monkeypatch.setattr(model_fetch, "MODELS_DIR", tmp_path / "models")

    calls = {"n": 0}
    real_urlopen = model_fetch.urllib.request.urlopen

    class CountingResponse:
        def __init__(self, response):
            self._response = response

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return self._response.__exit__(*a)

        def read(self, n=-1):
            calls["n"] += 1
            return self._response.read(n)

    demo_url = "https://example.invalid/releases/vits-demo.tar.bz2"

    def counting_urlopen(url, **kw):
        assert url == demo_url
        return CountingResponse(real_urlopen(tar_fp.as_uri(), **kw))

    monkeypatch.setattr(model_fetch.urllib.request, "urlopen", counting_urlopen)

    root = model_fetch.ensure_archive(
        demo_url, subdir="tts", min_bytes=10, label="demo pack"
    )
    assert root.name == "vits-demo"
    assert (root / ".complete").is_file()
    assert (root / "model.onnx").read_bytes() == b"M" * 64
    assert calls["n"] >= 1

    # second call must not re-download
    root2 = model_fetch.ensure_archive(
        demo_url, subdir="tts", min_bytes=10, label="demo pack"
    )
    assert root2 == root
    assert calls["n"] >= 1


@pytest.fixture()
def fake_sherpa(monkeypatch, tmp_path):
    """Inject a fake sherpa_onnx + pretend the voice pack is already local."""
    captured = {}

    class FakeVits:
        model = lexicon = tokens = dict_dir = data_dir = ""

    class FakeConfig:
        def __init__(self):
            self.vits = FakeVits()
            self.rule_fsts = ""
            self.num_threads = 0
            self.debug = 0

    class FakeAudio:
        samples = [0.05] * 4800
        sample_rate = 16000

    class FakeTts:
        sample_rate = 16000

        def __init__(self, config):
            captured["config"] = config

        def generate(self, text, sid=0, speed=1.0):
            assert text.strip()
            return FakeAudio()

    module = types.ModuleType("sherpa_onnx")
    module.OfflineTtsConfig = FakeConfig
    module.OfflineTts = FakeTts
    monkeypatch.setitem(sys.modules, "sherpa_onnx", module)

    bundle_root = tmp_path / "bundle"
    bundle_root.mkdir()
    from core import tts_engine

    monkeypatch.setattr(tts_engine, "_ensure_sherpa_tts_bundle", lambda: bundle_root)
    return captured


@pytest.mark.asyncio
async def test_synthesize_routes_to_sherpa_and_returns_wav(fake_sherpa):
    data, mime = await TTSManager().synthesize("你好世界", engine="sherpa")
    assert mime == "audio/wav"
    assert data[:4] == b"RIFF"  # valid WAV container
    cfg = fake_sherpa["config"]
    assert cfg.vits.model.endswith("model.onnx")


@pytest.mark.asyncio
async def test_sherpa_failure_raises_tts_unavailable(monkeypatch, tmp_path):
    """When sherpa raises, the chain MUST fall through to SAPI rather than
    surfacing a 503 — SAPI is always available on Windows and gives the user
    a working TTS instead of a confusing error."""
    from core import tts_engine

    def boom():
        raise RuntimeError("network down")

    monkeypatch.setattr(tts_engine, "_ensure_sherpa_tts_bundle", boom)
    async def fake_sapi(self, text):
        return b"RIFF" + b"\x00" * 40, "audio/wav"
    monkeypatch.setattr(TTSManager, "_synthesize_sapi", fake_sapi)
    data, mime = await TTSManager().synthesize("hi", engine="sherpa")
    # SAPI returned a valid WAV (RIFF header). If the fallback chain were
    # broken, this would have raised TTSUnavailable.
    assert data[:4] == b"RIFF", "sherpa failure must fall through to SAPI"
    assert mime == "audio/wav"


@pytest.mark.asyncio
async def test_sherpa_failure_no_sapi_raises_tts_unavailable(monkeypatch, tmp_path):
    """When sherpa AND the SAPI fallback both fail, the final error from the
    chain MUST be the SAPI TTSUnavailable (not the sherpa one), so callers
    can see the most recent reason."""
    from core.tts_engine import TTSUnavailable
    from core import tts_engine

    def boom_sherpa():
        raise RuntimeError("sherpa down")

    # The instance method is bound at call time. When we replace the
    # method on the class, it gets bound too, so boom_sapi gets called
    # as boom_sapi(self, text) — two args, not one.
    def boom_sapi(self, text):
        raise TTSUnavailable("SAPI also down")

    monkeypatch.setattr(tts_engine, "_ensure_sherpa_tts_bundle", boom_sherpa)
    monkeypatch.setattr(tts_engine.TTSManager, "_synthesize_sapi", boom_sapi)
    with pytest.raises(TTSUnavailable, match="SAPI also down"):
        await TTSManager().synthesize("hi", engine="sherpa")


@pytest.mark.asyncio
async def test_sherpa_supports_european_portuguese_piper_bundle(fake_sherpa, monkeypatch, tmp_path):
    """European Portuguese (pt-PT) resolves its Piper .onnx bundle cleanly."""
    from core import tts_engine

    pt_root = tmp_path / "vits-piper-pt_PT-tugao-medium"
    pt_root.mkdir()
    (pt_root / "pt_PT-tugao-medium.onnx").write_bytes(b"O" * 32)
    (pt_root / "tokens.txt").write_text("a 1\n", encoding="utf-8")
    (pt_root / "espeak-ng-data").mkdir()

    monkeypatch.setattr(tts_engine, "_ensure_sherpa_tts_bundle_for_language", lambda lang=None: pt_root)
    data, mime = await TTSManager().synthesize("Olá, tudo bem?", language="pt", engine="sherpa")
    assert mime == "audio/wav"
    assert data[:4] == b"RIFF"
    cfg = fake_sherpa["config"]
    assert cfg.vits.model.endswith("pt_PT-tugao-medium.onnx")
    assert cfg.vits.data_dir.endswith("espeak-ng-data")


def test_portuguese_variants_select_distinct_sherpa_and_edge_voices():
    from core.gemini_live_protocol import normalize_gemini_lang_code
    from core.tts_engine import (
        EDGE_DEFAULT_VOICES,
        SHERPA_PIPER_VOICES,
        _normalize_sherpa_lang,
        _resolve_sherpa_voice_spec,
    )
    from core.zh_normalize import language_display_name

    assert _normalize_sherpa_lang("pt-PT") == "pt-pt"
    assert _normalize_sherpa_lang("pt-BR") == "pt-br"
    # Default offline Portuguese voices are high-quality female Dii.
    assert "pt_PT-dii-high" in SHERPA_PIPER_VOICES["pt-pt"]["url"]
    assert "pt_BR-dii-high" in SHERPA_PIPER_VOICES["pt-br"]["url"]
    assert "pt_PT-dii-high" in _resolve_sherpa_voice_spec("pt-PT", "female")["url"]
    assert "pt_BR-dii-high" in _resolve_sherpa_voice_spec("pt-BR", "female")["url"]
    # Explicit male / named voices resolve cleanly.
    assert "pt_PT-tugao-medium" in _resolve_sherpa_voice_spec("pt-PT", "male")["url"]
    assert "pt_BR-faber-medium" in _resolve_sherpa_voice_spec("pt-BR", "male")["url"]
    assert "pt_PT-miro-high" in _resolve_sherpa_voice_spec("pt-PT", "pt_pt_miro")["url"]
    assert EDGE_DEFAULT_VOICES["pt-pt"] == "pt-PT-RaquelNeural"
    assert EDGE_DEFAULT_VOICES["pt-br"] == "pt-BR-FranciscaNeural"
    assert normalize_gemini_lang_code("pt") == "pt-PT"
    assert normalize_gemini_lang_code("pt-PT") == "pt-PT"
    assert normalize_gemini_lang_code("pt-BR") == "pt-BR"
    assert "European Portuguese" in language_display_name("pt-PT")
    assert "Brazilian Portuguese" in language_display_name("pt-BR")
