"""
Build a privacy-safe diagnostic pack for support / self-troubleshooting.
Never includes raw API keys or full transcripts.
"""
from __future__ import annotations

import json
import platform
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from config import APP_NAME, APP_VERSION, DATA_DIR, LOGS_DIR, MODELS_DIR, ROOT_DIR, settings

_SECRET_KEYS = re.compile(
    r"(api[_-]?key|apikey|authorization|token|password|passwd|secret|bearer)",
    re.I,
)
# Match every occurrence per line, not just the first. The previous
# re.sub(re.compile(...)) without a count would actually already match
# all occurrences, but the pattern stopped at the first whitespace /
# quote, which let a trailing extra token slip through (e.g. the
# `password=secret123 somethingelse` case) and a JSON object like
# `{"api_key": "abc", "password": "def"}` would only redact the first
# field. We now use a pattern that consumes the entire quoted value
# (or up to the next separator) so both fields are redacted in one
# pass. We also handle URL-style query params: `?token=abc&api_key=xyz`.
#
# The optional opening quote `['\"]?` lets us match both bare keys
# (`api_key=abc`) and JSON-quoted keys (`"api_key": "abc"`).
_REDACT_INLINE = re.compile(
    r"(?i)(['\"]?)(api[_-]?key|apikey|authorization|token|password|passwd|secret|bearer)\1"
    r"\s*[:=]\s*"
    r"(?:['\"]([^'\"]*)['\"]|([^\s,;\]&}]+))"
)


def redact_text(value: str) -> str:
    value = re.sub(r"(?i)\bbearer\s+[^\s,;\"']+", "Bearer ***REDACTED***", value)
    value = _REDACT_INLINE.sub(r"\g<1>***REDACTED***", value)
    value = re.sub(
        r"\b(?:(?:sk-|gsk_|csk-|xai-)[A-Za-z0-9_-]{12,}|AIza[0-9A-Za-z_-]{20,}|(?:ghp|gho|ghu|ghs)_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})",
        "***REDACTED***",
        value,
    )
    value = re.sub(r"(https?://)[^\s/@]+:[^\s/@]+@", r"\1***REDACTED***@", value)

    def secrets(data: Any, sensitive: bool = False):
        if isinstance(data, dict):
            for key, item in data.items():
                yield from secrets(item, sensitive or bool(_SECRET_KEYS.search(str(key))))
        elif isinstance(data, list):
            for item in data:
                yield from secrets(item, sensitive)
        elif sensitive and isinstance(data, str) and len(data) >= 8:
            yield data

    for secret in sorted(set(secrets(settings.model_dump())), key=len, reverse=True):
        value = value.replace(secret, "***REDACTED***")
    return value


def safe_log_format(record) -> str:
    """Redact the rendered exception chain as well as the log message."""
    import traceback
    record["message"] = redact_text(record["message"])
    exception = record["exception"]
    record["extra"]["safe_exception"] = redact_text(
        "".join(traceback.format_exception(*exception)) if exception else ""
    )
    return "{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | {name}:{function}:{line} - {message}\n{extra[safe_exception]}"


def _redact_value(key: str, value: Any) -> Any:
    if _SECRET_KEYS.search(str(key or "")):
        if value in (None, "", [], {}):
            return value
        return "***REDACTED***"
    if isinstance(value, dict):
        return {k: _redact_value(k, v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_value(key, v) for v in value]
    if isinstance(value, str):
        # Drop everything from the (optional) opening quote through the
        # value, replacing with a single `***REDACTED***` marker. The
        # backreference `\g<1>` is needed when group 1 is the leading
        # quote (so JSON-style keys keep their structure around the
        # redaction); we just replace the value portion with the marker.
        return redact_text(value)
    return value


def _tail_logs(max_files: int = 3, max_lines: int = 80) -> List[Dict[str, Any]]:
    logs: List[Dict[str, Any]] = []
    roots = [LOGS_DIR, ROOT_DIR / "logs"]
    files: List[Path] = []
    for root in roots:
        try:
            if root.is_dir():
                files.extend(root.glob("*.log"))
                files.extend(root.glob("*.txt"))
        except Exception:
            pass
    files = sorted({f.resolve() for f in files if f.is_file()}, key=lambda p: p.stat().st_mtime, reverse=True)
    for path in files[:max_files]:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            tail = lines[-max_lines:]
            redacted = [redact_text(ln) for ln in tail]
            logs.append(
                {
                    "file": path.name,
                    "path": str(path),
                    "lines": redacted,
                }
            )
        except Exception as exc:
            logs.append({"file": path.name, "error": str(exc)[:120]})
    return logs


def _settings_snapshot() -> Dict[str, Any]:
    data = settings.model_dump()
    # Strip known secret fields aggressively
    for key in list(data.keys()):
        if _SECRET_KEYS.search(key):
            data[key] = "***REDACTED***" if data.get(key) else ""
    profiles = []
    for p in data.get("provider_profiles") or []:
        if not isinstance(p, dict):
            continue
        profiles.append(
            {
                "id": p.get("id"),
                "name": p.get("name"),
                "base_url": p.get("base_url"),
                "api_format": p.get("api_format"),
                "has_api_key": bool(p.get("api_key")),
                "models": p.get("models") or [],
                "text_model": p.get("text_model"),
                "asr_model": p.get("asr_model"),
                "tts_model": p.get("tts_model"),
            }
        )
    data["provider_profiles"] = profiles
    data["groq_api_key"] = ""
    data["groq_api_keys"] = []
    data["openai_api_key"] = ""
    data["has_groq_api_key"] = bool(settings.get_current_api_key()) if hasattr(settings, "get_current_api_key") else False
    return _redact_value("settings", data)


def _device_snapshot() -> Dict[str, Any]:
    out: Dict[str, Any] = {"system_loopback": [], "microphones": [], "outputs": []}
    try:
        from core.audio_capture import AudioPlayback, MicrophoneCapture, SystemAudioCapture

        out["system_loopback"] = [{"name": d.name} for d in SystemAudioCapture.list_devices()]
        out["microphones"] = [{"name": d.name} for d in MicrophoneCapture.list_devices()]
        out["outputs"] = [{"name": d.name} for d in AudioPlayback.list_devices()]
    except Exception as exc:
        out["error"] = str(exc)[:200]
    return out


def build_diagnostic_pack() -> Dict[str, Any]:
    pack: Dict[str, Any] = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "app": {
            "name": APP_NAME,
            "version": APP_VERSION,
            "root_dir": str(ROOT_DIR),
            "data_dir": str(DATA_DIR),
            "models_dir": str(MODELS_DIR),
            "logs_dir": str(LOGS_DIR),
        },
        "runtime": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "machine": platform.machine(),
            "processor": platform.processor(),
        },
        "settings": _settings_snapshot(),
        "devices": _device_snapshot(),
        "engines": {},
        "logs_tail": _tail_logs(),
    }

    try:
        from core.asr_engine import asr_manager

        pack["engines"]["asr_local"] = asr_manager.local_status()
    except Exception as exc:
        pack["engines"]["asr_local"] = {"error": str(exc)[:200]}

    try:
        from core.speaker_diarization import speaker_diarizer

        pack["engines"]["speaker"] = speaker_diarizer.status()
    except Exception as exc:
        pack["engines"]["speaker"] = {"error": str(exc)[:200]}

    pack["engines"]["asr_engine"] = getattr(settings, "asr_engine", "")
    pack["engines"]["mt_engine"] = getattr(settings, "mt_engine", "")
    pack["engines"]["tts_engine"] = getattr(settings, "tts_engine", "")
    pack["engines"]["speaker_diarization_enabled"] = bool(
        getattr(settings, "speaker_diarization_enabled", False)
    )
    return _redact_value("", pack)


def diagnostic_text(pack: Dict[str, Any] | None = None) -> str:
    data = pack or build_diagnostic_pack()
    return json.dumps(_redact_value("", data), ensure_ascii=False, indent=2)
