"""Offline mode pins local engines."""


def test_apply_offline_mode_engines():
    from config import Settings

    s = Settings(
        offline_mode=True,
        asr_engine="custom_openai",
        mt_engine="auto",
        tts_engine="edge",
    )
    assert s.apply_offline_mode_engines() is True
    assert s.asr_engine == "local"
    assert s.mt_engine == "local_ollama"
    assert s.tts_engine == "sherpa"
    # second call is a no-op
    assert s.apply_offline_mode_engines() is False


def test_settings_post_pins_offline_engines(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import core.server as server
    from config import settings
    import config as config_mod

    monkeypatch.setattr(server, "DAEMON_TOKEN", "secret")
    monkeypatch.setattr(server, "save_settings", lambda: True)
    monkeypatch.setattr(config_mod, "_SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(settings, "offline_mode", False)
    monkeypatch.setattr(settings, "asr_engine", "custom_openai")
    monkeypatch.setattr(settings, "mt_engine", "auto")
    monkeypatch.setattr(settings, "tts_engine", "edge")

    client = TestClient(server.app)
    headers = {"X-TranscribePro-Token": "secret"}
    res = client.post("/api/settings", headers=headers, json={"offline_mode": True})
    assert res.status_code == 200
    body = res.json()
    assert body.get("offline_mode") is True
    assert body.get("asr_engine") == "local"
    assert body.get("mt_engine") == "local_ollama"
    assert body.get("tts_engine") == "sherpa"
