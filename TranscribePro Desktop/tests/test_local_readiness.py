"""Unit tests for Private Mode hardware tiering, Ollama tag matching, and lossless cloud restore."""
from fastapi.testclient import TestClient

from core.local_readiness import classify_hardware, is_ollama_model_installed


def test_hardware_tiers_block_low_ram_or_disk():
    low_ram = classify_hardware(ram_gb=6.0, disk_free_gb=50.0, vram_gb=4.0, has_dedicated_gpu=True)
    assert low_ram["tier"] == "blocked"
    assert low_ram["can_run_local"] is False

    low_disk = classify_hardware(ram_gb=16.0, disk_free_gb=6.0, vram_gb=8.0, has_dedicated_gpu=True)
    assert low_disk["tier"] == "blocked"
    assert low_disk["can_run_local"] is False


def test_hardware_tiers_match_vram_budgets():
    vram_4g = classify_hardware(ram_gb=16.0, disk_free_gb=40.0, vram_gb=4.0, has_dedicated_gpu=True)
    assert vram_4g["tier"] == "light"
    assert vram_4g["recommended_ollama_model"] == "gemma2:2b"
    assert all(m["id"] != "gemma2:9b" for m in vram_4g["allowed_models"])

    vram_6g = classify_hardware(ram_gb=16.0, disk_free_gb=40.0, vram_gb=6.0, has_dedicated_gpu=True)
    assert vram_6g["tier"] == "standard"
    assert vram_6g["recommended_ollama_model"] == "gemma3:4b"
    assert any(m["id"] == "gemma3:4b" for m in vram_6g["allowed_models"])
    assert all(m["id"] != "gemma2:9b" for m in vram_6g["allowed_models"])

    vram_8g = classify_hardware(ram_gb=16.0, disk_free_gb=40.0, vram_gb=8.0, has_dedicated_gpu=True)
    assert vram_8g["tier"] == "high"
    assert vram_8g["recommended_ollama_model"] == "gemma3:4b"
    assert any(m["id"] == "gemma2:9b" for m in vram_8g["allowed_models"])

    vram_12g = classify_hardware(ram_gb=16.0, disk_free_gb=40.0, vram_gb=12.0, has_dedicated_gpu=True)
    assert vram_12g["tier"] == "high"
    assert vram_12g["recommended_ollama_model"] == "gemma2:9b"


def test_ollama_model_tag_matching():
    installed = ["llama3.1:latest", "gemma3:4b"]
    assert is_ollama_model_installed("llama3.1", installed) is True
    assert is_ollama_model_installed("llama3.1:latest", installed) is True
    assert is_ollama_model_installed("gemma3:4b", installed) is True
    assert is_ollama_model_installed("gemma2:9b", installed) is False


def test_offline_toggle_restores_cloud_engines_losslessly(monkeypatch, tmp_path):
    import config as config_mod
    import core.server as server
    from config import settings

    monkeypatch.setattr(server, "DAEMON_TOKEN", "secret")
    monkeypatch.setattr(server, "save_settings", lambda: True)
    monkeypatch.setattr(config_mod, "_SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(settings, "offline_mode", False)
    monkeypatch.setattr(settings, "cloud_engine_backup", {})
    monkeypatch.setattr(settings, "asr_engine", "custom_openai")
    monkeypatch.setattr(settings, "mt_engine", "auto")
    monkeypatch.setattr(settings, "tts_engine", "edge")
    monkeypatch.setattr(settings, "live_speech_mode", "gemini_live")

    client = TestClient(server.app)
    headers = {"X-TranscribePro-Token": "secret"}

    # Switch to Private / Offline mode
    r1 = client.post("/api/settings", headers=headers, json={"offline_mode": True})
    assert r1.status_code == 200
    assert r1.json()["offline_mode"] is True
    assert r1.json()["asr_engine"] == "local"
    assert r1.json()["mt_engine"] == "local_ollama"
    assert r1.json()["live_speech_mode"] == "pipeline"

    # Switch back to Cloud mode -> Gemini Live + Edge TTS restored cleanly!
    r2 = client.post("/api/settings", headers=headers, json={"offline_mode": False})
    assert r2.status_code == 200
    body = r2.json()
    assert body["offline_mode"] is False
    assert body["asr_engine"] == "custom_openai"
    assert body["mt_engine"] == "auto"
    assert body["tts_engine"] == "edge"
    assert body["live_speech_mode"] == "gemini_live"


def test_leaving_offline_without_backup_unpins_local_engines(monkeypatch, tmp_path):
    """Upgraded users leaving offline_mode with no prior backup must not remain stuck on local engines."""
    import config as config_mod
    import core.server as server
    from config import settings

    monkeypatch.setattr(server, "DAEMON_TOKEN", "secret")
    monkeypatch.setattr(server, "save_settings", lambda: True)
    monkeypatch.setattr(config_mod, "_SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(settings, "offline_mode", True)
    monkeypatch.setattr(settings, "cloud_engine_backup", {})
    monkeypatch.setattr(settings, "asr_engine", "local")
    monkeypatch.setattr(settings, "mt_engine", "local_ollama")
    monkeypatch.setattr(settings, "tts_engine", "sherpa")
    monkeypatch.setattr(settings, "live_speech_mode", "pipeline")
    monkeypatch.setattr(settings, "provider_profiles", [])

    client = TestClient(server.app)
    headers = {"X-TranscribePro-Token": "secret"}
    res = client.post("/api/settings", headers=headers, json={"offline_mode": False})
    assert res.status_code == 200
    body = res.json()
    assert body["offline_mode"] is False
    assert body["asr_engine"] == "custom_openai"
    assert body["mt_engine"] == "auto"
    assert body["tts_engine"] == "edge"


def test_find_cached_asr_models_detects_completed_whisper_snapshots(tmp_path):
    from core.local_readiness import find_cached_asr_models

    # Incomplete small download (0 bytes) must NOT be reported as cached.
    (tmp_path / "models--Systran--faster-whisper-small" / "blobs").mkdir(parents=True)
    (tmp_path / "models--Systran--faster-whisper-small" / "blobs" / "x.incomplete").write_bytes(b"")

    # Complete medium snapshot (>20 MB) MUST be detected so Private Mode reuses it.
    snap = tmp_path / "models--Systran--faster-whisper-medium" / "snapshots" / "abc123"
    snap.mkdir(parents=True)
    with open(snap / "model.bin", "wb") as fh:
        fh.seek(21_000_000)
        fh.write(b"\x00")

    assert find_cached_asr_models(tmp_path) == ["medium"]
