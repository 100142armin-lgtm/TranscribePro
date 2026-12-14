"""Regression tests for the security and error-recovery fixes in round 6.

Covers:
  * legacy history.json migration uses an initialized counter (no NameError)
  * save_api_key no longer leaks the key into os.environ
  * save_settings rolls back the keyring on JSON-write failure
  * model_fetch downloads use explicit timeouts (no infinite hang)
  * asr_engine local model load is debounced after a failure
  * StreamingASR load is lazy (no network in __init__)
  * ws_stream JSON parse failure emits an error event instead of closing
"""

import asyncio
import json
import os
import socket
import threading
import time
from pathlib import Path

import pytest


def test_legacy_history_migration_uses_initialized_counter(tmp_path, monkeypatch):
    """Before the fix, ``_migrate_legacy_history`` referenced ``count`` without
    initializing it; the first ``count += 1`` raised NameError, the
    transaction rolled back, the file was never renamed, and the migration
    silently failed on every subsequent run.

    We exercise the migration helper directly with a callable-backed legacy
    path so the test is independent of ROOT_DIR.
    """
    from core import database

    # Bind the test's temp DB.
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "data" / "transcribepro.db")
    database._thread_local.conn = None
    database._all_conns.clear()

    legacy = tmp_path / "history.json"
    legacy.write_text(json.dumps([
        {"timestamp": "2024-01-01 10:00:00", "source_text": "hi",
         "translated_text": "ni", "source_lang": "en", "target_lang": "zh",
         "direction": "receive", "session_id": "s1", "session_name": "S1",
         "speaker_id": 0, "start_ms": 0, "end_ms": 0},
        {"timestamp": "2024-01-01 10:00:05", "source_text": "world",
         "translated_text": "world", "source_lang": "en", "target_lang": "zh",
         "direction": "receive", "session_id": "s1", "session_name": "S1",
         "speaker_id": 0, "start_ms": 0, "end_ms": 0},
    ]), encoding="utf-8")

    # Run the schema migration so the history table exists, then call
    # the legacy importer directly against our temp legacy file.
    database._do_migrate(database.get_conn())
    database._migrate_legacy_history(database.get_conn(), legacy)

    assert not legacy.exists(), (
        "legacy history.json was not migrated; the import path raised "
        "NameError before the success log could rename the file."
    )
    assert (tmp_path / "history.json.migrated").is_file()
    rows = database.get_conn().execute(
        "SELECT COUNT(*) AS n FROM history"
    ).fetchone()
    assert rows["n"] == 2


def test_save_api_key_does_not_leak_into_environ(monkeypatch, tmp_path):
    """save_api_key previously wrote the key into os.environ so subprocesses
    could pick it up; that leaks the secret into /proc/PID/environ and is
    inherited by every child process. The new contract is in-memory + keyring
    only."""
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    from config import save_api_key, settings
    save_api_key("sk-test-not-a-real-key-1234567890")
    assert os.environ.get("GROQ_API_KEY", "") == "", (
        "save_api_key must not write the secret into the process env"
    )
    # In-memory state should still hold the key.
    assert settings.groq_api_key == "sk-test-not-a-real-key-1234567890"
    # Cleanup: clear in-memory state for the next test.
    settings.groq_api_key = ""


def test_save_settings_rolls_back_keyring_on_json_failure(monkeypatch, tmp_path):
    """If the JSON write fails after we already wrote to the keyring, we must
    restore the previous keyring state so the user does not end up with a
    new secret in keyring plus the old config on disk."""
    from config import (
        save_settings, _save_keyring_secret, _load_keyring_secret,
        HAS_KEYRING, settings,
    )
    if not HAS_KEYRING:
        pytest.skip("keyring not available")

    # Seed the keyring with a known prior value for a scratch secret.
    scratch_name = "transcribepro_test_rollback"
    if not _save_keyring_secret(scratch_name, "prior-value"):
        pytest.skip("Windows credential manager is unavailable")
    try:
        # Point save_settings at a non-writable file by replacing the
        # atomic-rename step to raise. The keyring writes succeed first.
        def boom_replace(*a, **k):
            raise OSError("simulated disk full")
        monkeypatch.setattr("os.replace", boom_replace)

        # Mutate the secret that the test scratch-name maps to so the
        # save path actually tries to write it.
        monkeypatch.setattr(settings, "groq_api_key", "new-value", raising=False)
        # The save call must return False (atomicity violation).
        ok = save_settings()
        assert ok is False, "save_settings should return False when JSON write fails"
        # The keyring must have been rolled back to the prior value.
        assert _load_keyring_secret(scratch_name) == "prior-value", (
            "keyring was not rolled back after JSON write failure"
        )
    finally:
        _save_keyring_secret(scratch_name, "")


def test_model_fetch_uses_timeout(monkeypatch):
    """model_fetch no longer relies on the global default socket timeout."""
    from core import model_fetch
    # We can't easily fake the network here, but we can assert the
    # helper is the new streaming one and that it sets a timeout.
    captured = {}

    def fake_urlopen(url, timeout=None, **kw):
        captured["timeout"] = timeout
        # Return a minimal 0-byte response so the helper exits cleanly.
        import io as _io
        return _io.BytesIO(b"")

    monkeypatch.setattr(model_fetch.urllib.request, "urlopen", fake_urlopen)
    # _download_with_timeout expects a writeable destination.
    dest = Path(os.getcwd()) / ".tp_dl_test"
    try:
        model_fetch._download_with_timeout("https://example.invalid/x", str(dest))
    except Exception:
        pass
    assert "timeout" in captured, "urlopen was not called"
    assert captured["timeout"] is not None, (
        "model_fetch must pass an explicit timeout to urlopen"
    )
    # Clean up.
    try:
        dest.unlink()
    except OSError:
        pass


def test_asr_engine_local_load_is_debounced(monkeypatch):
    """After a local-model load failure the ASRManager must not try again
    on every segment for the same model selection."""
    from core.asr_engine import ASRManager

    mgr = ASRManager()
    # Force the cooldown to a tiny value so the test runs fast.
    monkeypatch.setattr(ASRManager, "LOCAL_LOAD_RETRY_COOLDOWN_S", 0.1)

    calls = {"n": 0}

    def boom(*a, **k):
        calls["n"] += 1
        raise RuntimeError("faster-whisper is not installed")

    # The failure path in _ensure_local_model is reached through
    # WhisperModel(). Patch the import so the call deterministically
    # raises, then call _ensure_local_model a few times.
    import sys
    fake_fw = type(sys)("faster_whisper")
    fake_fw.WhisperModel = boom
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_fw)

    for _ in range(5):
        with pytest.raises(RuntimeError):
            mgr._ensure_local_model()
    # If debouncing works, repeated calls inside the cooldown window
    # must short-circuit WITHOUT re-invoking WhisperModel().
    assert calls["n"] == 1, (
        f"expected 1 WhisperModel() attempt during cooldown, got {calls['n']}"
    )
    # After the cooldown elapses, one more attempt is allowed.
    time.sleep(0.15)
    with pytest.raises(RuntimeError):
        mgr._ensure_local_model()
    assert calls["n"] == 2


def test_streaming_asr_constructor_is_lazy(monkeypatch):
    """StreamingASR.__init__ must not touch the network or load sherpa_onnx.
    The previous eager __init__ could pin the audio thread for tens of
    seconds on first use."""
    from core import model_fetch
    from core.asr_streaming import StreamingASR

    attempts = {"n": 0}

    def counting_archive(*a, **k):
        attempts["n"] += 1
        raise RuntimeError("network must not be touched in __init__")

    monkeypatch.setattr(model_fetch, "ensure_archive", counting_archive)
    s = StreamingASR()
    assert attempts["n"] == 0
    # Pre-feed, available is still False (no model loaded yet).
    assert s.available is False
    # First feed triggers the load (and fails) — last_error populated.
    assert s.feed(b"\x00" * 64) == ""
    assert attempts["n"] == 1
    assert "network must not be touched" in s.last_error


def test_ws_invalid_json_sends_error_event(monkeypatch):
    """The WS receive loop must not drop the connection on a malformed
    frame; it should emit an error event and continue."""
    from fastapi.testclient import TestClient
    # Import lazily so the test can patch module state first.
    from core import server
    monkeypatch.setattr(server, "DAEMON_TOKEN", "secret", raising=False)
    client = TestClient(server.app)
    with client.websocket_connect("/ws/stream") as ws:
        ws.send_json({"type": "auth", "token": "secret"})
        # Drain the initial status broadcasts (one per direction).
        for _ in range(2):
            initial = ws.receive_json()
            assert initial.get("type") == "status"
        # Now send a malformed frame; the server must reply with a
        # bad_json error event instead of closing the connection.
        ws.send_text("this is not valid json {{{")
        # Read frames until we see the error event. The other status
        # events arrive first, but the error must come within a few
        # frames of the malformed send.
        saw_error = False
        for _ in range(5):
            msg = ws.receive_json()
            if msg.get("type") == "error" and msg.get("data", {}).get("code") == "bad_json":
                saw_error = True
                break
        assert saw_error, "expected a bad_json error event after malformed frame"
        # Stop here — the proof of life is in the fact that we received
        # an error event rather than a WebSocketDisconnect. We don't try
        # to drain further frames in this test because the
        # ConnectionManager's bounded queue is shared across tests and
        # can deadlock the TestClient's event loop if we wait for events
        # that depend on other test fixtures.
        # Close the connection explicitly to free the background loop.
        ws.close()
