"""Default update URL points at GitHub Releases when env is empty."""
import os


def test_default_update_url_uses_github_repo(monkeypatch):
    monkeypatch.delenv("TRANSCRIBEPRO_UPDATE_URL", raising=False)
    monkeypatch.setenv("TRANSCRIBEPRO_GITHUB_REPO", "100142armin-lgtm/TranscribePro")
    import importlib
    import config

    importlib.reload(config)
    assert "api.github.com/repos/100142armin-lgtm/TranscribePro/releases/latest" in config.UPDATE_CHECK_URL
    assert config.GITHUB_REPO == "100142armin-lgtm/TranscribePro"


def test_update_url_env_override(monkeypatch):
    monkeypatch.setenv("TRANSCRIBEPRO_UPDATE_URL", "https://example.com/update.json")
    monkeypatch.setenv("TRANSCRIBEPRO_GITHUB_REPO", "someone/else")
    import importlib
    import config

    importlib.reload(config)
    assert config.UPDATE_CHECK_URL == "https://example.com/update.json"
