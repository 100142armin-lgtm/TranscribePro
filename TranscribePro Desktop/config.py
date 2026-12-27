"""
TranscribePro - Configuration manager
Unified persistence: .env → settings.json → keyring (API key only)
"""
import errno
import os
import json
import time
from pathlib import Path
from typing import Literal, Optional
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

try:
    import keyring
    HAS_KEYRING = True
except ImportError:
    HAS_KEYRING = False

import sys
if os.getenv("TRANSCRIBEPRO_DATA_DIR"):
    ROOT_DIR = Path(os.environ["TRANSCRIBEPRO_DATA_DIR"]).resolve()
elif getattr(sys, 'frozen', False):
    ROOT_DIR = Path(sys.executable).parent
else:
    ROOT_DIR = Path(__file__).parent

CONFIG_DIR = ROOT_DIR / "config"
LOGS_DIR = ROOT_DIR / "logs"
RECORDINGS_DIR = ROOT_DIR / "recordings"
DATA_DIR = ROOT_DIR
MODELS_DIR = DATA_DIR / "models"
# Always materialize runtime dirs (dev userData under Temp may start empty).
for _dir in (CONFIG_DIR, LOGS_DIR, RECORDINGS_DIR, MODELS_DIR):
    try:
        _dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
APP_VERSION = "2.2.0"
APP_NAME = "TranscribePro"
# GitHub owner/repo for default update + support links (override with TRANSCRIBEPRO_GITHUB_REPO).
GITHUB_REPO = (os.getenv("TRANSCRIBEPRO_GITHUB_REPO") or "100142armin-lgtm/TranscribePro").strip().strip("/")
# Update check endpoint. Priority:
#   1) TRANSCRIBEPRO_UPDATE_URL (full URL)
#   2) GitHub Releases API for GITHUB_REPO (default for open-source BYO)
#   3) empty string → UI shows "not configured"
# Custom JSON example: https://example.com/transcribepro/update.json → { version, url, changelog }
_env_update = (os.getenv("TRANSCRIBEPRO_UPDATE_URL") or "").strip()
UPDATE_CHECK_URL = _env_update or (
    f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest" if GITHUB_REPO else ""
)
_SETTINGS_FILE = CONFIG_DIR / "settings.json"
# Windows Credential Manager can be unavailable when the app is launched in a
# session without an interactive logon (WinError 1312). Keep a DPAPI-protected
# fallback so API keys still survive a restart without ever entering JSON.
_FALLBACK_SECRETS_FILE = CONFIG_DIR / "secrets.bin"
# Serialize settings.json writes so concurrent Settings → API clicks cannot
# tear the file (write+write races were the historical cause of "my
# settings disappeared on restart" bug reports).
import threading as _threading
_settings_save_lock = _threading.Lock()
_fallback_secrets_lock = _threading.Lock()

# Retries for os.replace before degrading to an in-place write.
# See _write_settings_file for why retrying alone is not enough.
_SETTINGS_REPLACE_ATTEMPTS = 3
ASR_LOCAL_MODELS = ("tiny", "base", "small", "medium", "large-v3")
GOOGLE_FRENCH_VOICES = {
    "male": (
        "Achird", "Algenib", "Algieba", "Alnilam", "Charon", "Enceladus", "Fenrir",
        "Iapetus", "Orus", "Puck", "Rasalgethi", "Sadachbia", "Sadaltager", "Schedar",
        "Umbriel", "Zubenelgenubi",
    ),
    "female": (
        "Achernar", "Aoede", "Autonoe", "Callirrhoe", "Despina", "Erinome", "Gacrux",
        "Kore", "Laomedeia", "Leda", "Pulcherrima", "Sulafat", "Vindemiatrix", "Zephyr",
    ),
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    groq_api_key: str = Field(default="")
    groq_api_keys: list = Field(default_factory=list)
    groq_api_key_index: int = Field(default=0)
    groq_api_key_auto_rotate: bool = Field(default=True)
    # Text/MT provider mode. Default is profile-based (no built-in vendor).
    api_provider: str = Field(default="custom_openai")
    openai_api_key: str = Field(default="")
    openai_base_url: str = Field(default="")
    openai_model: str = Field(default="")
    provider_profiles: list = Field(default_factory=list)
    legacy_groq_migrated: bool = Field(default=False)
    provider_failover_enabled: bool = Field(default=False)
    provider_failover_profiles: list[str] = Field(default_factory=list)
    text_provider_profile: str = Field(default="")
    asr_provider_profile: str = Field(default="")
    tts_provider_profile: str = Field(default="")
    text_model_id: str = Field(default="")
    asr_model_id: str = Field(default="")
    tts_model_id: str = Field(default="")

    @field_validator("api_provider", mode="before")
    @classmethod
    def _normalize_api_provider(cls, value):
        # Legacy "groq" is still accepted for one release, but UI no longer exposes it.
        return value if value in ("groq", "custom_openai") else "custom_openai"

    def get_all_api_keys(self):
        keys = []
        if self.groq_api_key:
            keys.append(self.groq_api_key)
        keys.extend(k for k in self.groq_api_keys if k)
        return keys

    def get_current_api_key(self):
        keys = self.get_all_api_keys()
        if not keys:
            return ""
        return keys[min(self.groq_api_key_index, len(keys) - 1)]

    def rotate_api_key(self):
        if not self.groq_api_key_auto_rotate:
            return False
        keys = self.get_all_api_keys()
        if len(keys) <= 1:
            return False
        self.groq_api_key_index = (self.groq_api_key_index + 1) % len(keys)
        save_settings()
        return True

    def get_api_key_status(self):
        keys = self.get_all_api_keys()
        if not keys:
            return "Not configured"
        return f"Key {min(self.groq_api_key_index, len(keys)-1)+1}/{len(keys)}"

    def get_provider_profile(self, profile_id: str):
        profiles = self.provider_profiles if isinstance(self.provider_profiles, list) else []
        if profile_id:
            for profile in profiles:
                if profile.get("id") == profile_id:
                    return profile
        if profiles:
            return profiles[0]
        return {
            "id": "legacy",
            "name": "OpenAI-compatible",
            "base_url": self.openai_base_url,
            "api_key": self.openai_api_key,
            "api_format": "chat_completions",
            "text_model": self.openai_model,
            "asr_model": self.asr_openai_model,
            "tts_model": self.tts_openai_model,
        }

    def get_provider_model(self, profile_id: str, kind: str) -> str:
        """Return the configured model for one service, with legacy fallback."""
        profile = self.get_provider_profile(profile_id)
        selected_id = str(getattr(self, f"{kind}_model_id", "") or "")
        models = profile.get("models", []) if isinstance(profile.get("models"), list) else []
        for model in models:
            if isinstance(model, dict) and model.get("id") == selected_id and model.get("type") == kind:
                return str(model.get("name", "")).strip()
        for model in models:
            if isinstance(model, dict) and model.get("type") == kind and model.get("name"):
                return str(model["name"]).strip()
        return str(profile.get(f"{kind}_model", "")).strip()

    def migrate_provider_models(self, *, import_legacy: bool = True) -> bool:
        """Normalize model lists and optionally import former service settings."""
        changed = False
        profiles = list(self.provider_profiles or [])
        active_profiles = {
            kind: self.get_provider_profile(getattr(self, f"{kind}_provider_profile"))
            for kind in ("text", "asr", "tts")
        }
        for profile in profiles:
            if not isinstance(profile, dict):
                continue
            models = profile.get("models", [])
            if not isinstance(models, list):
                models = []
                changed = True
            normalized = [
                {"id": str(model.get("id", "")), "type": model.get("type"), "name": str(model.get("name", "")).strip()}
                for model in models
                if isinstance(model, dict) and model.get("id") and model.get("type") in {"text", "asr", "tts"} and model.get("name")
            ]
            # Keep the selected model ID when collapsing duplicate names.
            unique = {}
            for model in normalized:
                kind = model["type"]
                key = (kind, model["name"])
                if key not in unique or (
                    profile is active_profiles[kind] and model["id"] == getattr(self, f"{kind}_model_id")
                ):
                    unique[key] = model
            normalized = list(unique.values())
            for kind in active_profiles if import_legacy else ():
                legacy = str(profile.get(f"{kind}_model", "")).strip()
                if legacy and not any(model["type"] == kind and model["name"] == legacy for model in normalized):
                    normalized.append({"id": f"legacy-{kind}", "type": kind, "name": legacy})
            if normalized != models:
                changed = True
            profile["models"] = normalized
        if self.provider_profiles != profiles:
            self.provider_profiles = profiles
            changed = True
        if not import_legacy:
            return changed
        for kind, profile_id in (("text", self.text_provider_profile), ("asr", self.asr_provider_profile), ("tts", self.tts_provider_profile)):
            if getattr(self, f"{kind}_model_id", ""):
                continue
            profile = self.get_provider_profile(profile_id)
            models = profile.get("models", []) if isinstance(profile.get("models"), list) else []
            selected = next((model.get("id") for model in models if model.get("type") == kind), "")
            if selected:
                setattr(self, f"{kind}_model_id", str(selected))
                changed = True
        return changed

    def migrate_legacy_groq_to_profile(self) -> bool:
        """One-time: move built-in Groq keys into a normal provider profile."""
        import uuid

        keys = self.get_all_api_keys()
        profiles = list(self.provider_profiles or [])
        has_groq_url = any(
            "api.groq.com" in str(p.get("base_url", "")).lower()
            for p in profiles
            if isinstance(p, dict)
        )
        changed = False
        if not self.legacy_groq_migrated and keys:
            if not has_groq_url:
                profile = {
                    "id": str(uuid.uuid4()),
                    "name": "Groq",
                    "base_url": "https://api.groq.com/openai/v1",
                    "api_key": keys[0],
                    "api_format": "chat_completions",
                    # llama-3.3-70b-versatile was retired by Groq; keep defaults in
                    # sync with models the endpoint actually serves.
                    "text_model": "openai/gpt-oss-120b",
                    "asr_model": "whisper-large-v3-turbo" if self.asr_engine != "groq_standard" else "whisper-large-v3",
                    "tts_model": "",
                }
                profiles = [profile] + profiles
                self.provider_profiles = profiles
                self.text_provider_profile = profile["id"]
                self.asr_provider_profile = profile["id"]
                self.tts_provider_profile = profile["id"] if not self.tts_provider_profile else self.tts_provider_profile
            # Retire legacy standalone Groq secrets once so deleting the profile later is permanent.
            self.legacy_groq_migrated = True
            self.groq_api_key = ""
            self.groq_api_keys = []
            changed = True
        # Always prefer profile-based routing after migration / for new installs.
        if self.api_provider == "groq" and (profiles or keys):
            self.api_provider = "custom_openai"
            changed = True
        if self.asr_engine in ("groq_turbo", "groq_standard") and profiles:
            # Keep model preset only when profile has no asr_model; engine becomes profile-based.
            self.asr_engine = "custom_openai"
            changed = True
        if profiles and not self.text_provider_profile:
            self.text_provider_profile = str(profiles[0].get("id") or "")
            changed = True
        if profiles and not self.asr_provider_profile:
            self.asr_provider_profile = str(profiles[0].get("id") or "")
            changed = True
        return changed

    offline_mode: bool = Field(default=False)
    cloud_engine_backup: dict = Field(default_factory=dict)
    ollama_model: str = Field(default="gemma2:9b")
    ollama_base_url: str = Field(default="http://localhost:11434")
    auto_record: bool = Field(default=True)
    # 0 = keep forever; N = delete recordings older than N days on list/cleanup
    recordings_retention_days: int = Field(default=0)
    vad_silence_duration: float = Field(default=1.3)
    asr_engine: str = Field(default="custom_openai")
    asr_cloud_glossary_hints: bool = Field(default=False)
    asr_openai_model: str = Field(default="whisper-1")
    asr_language: str = Field(default="auto")
    # Local faster-whisper (optional). Models download into MODELS_DIR on first use.
    asr_local_model: str = Field(default="tiny")
    asr_local_device: str = Field(default="cpu")
    asr_local_compute_type: str = Field(default="int8")
    # Energy detection is the public-release default; Silero remains opt-in.
    vad_engine: str = Field(default="silero")
    # Real-time draft captions while speaking (streaming zipformer tap).
    # Final transcript lines always come from the high-accuracy segment path.
    asr_live_captions: bool = Field(default=False)
    mt_engine: str = Field(default="auto")
    live_speech_mode: str = Field(default="pipeline")
    gemini_live_model: str = Field(default="gemini-4-live-translate")
    gemini_live_provider_profile: str = Field(default="")
    gemini_live_voice: str = Field(default="")
    gemini_live_strict_language: bool = Field(default=True)
    gemini_live_strict_glossary: bool = Field(default=False)
    gemini_live_noise_gate: bool = Field(default=False)
    gemini_live_low_vad: bool = Field(default=False)
    tts_engine: str = Field(default="edge" if sys.platform == "darwin" else "local")
    tts_sherpa_voice: str = Field(default="female")
    tts_volume: int = Field(default=100)
    tts_mute: bool = Field(default=False)
    tts_voice_edge: str = Field(default="zh-CN-XiaoxiaoNeural")
    tts_google_voice: str = Field(default="Charon")
    tts_google_monthly_limit: int = Field(default=990_000, ge=0, le=9_007_199_254_740_991, strict=True)
    tts_openai_model: str = Field(default="tts-1")
    tts_openai_voice: str = Field(default="alloy")
    tts_openai_instructions: str = Field(default="")

    @field_validator("offline_mode", mode="before")
    @classmethod
    def _normalize_offline_mode(cls, value):
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)

    def apply_offline_mode_engines(self) -> bool:
        """
        When offline_mode is on, pin engines to the local stack:
        ASR = faster-whisper, MT = Ollama, TTS = Sherpa offline neural (fallback SAPI).
        Returns True if any field changed.
        """
        if not self.offline_mode:
            return False
        changed = False
        if self.asr_engine != "local":
            self.asr_engine = "local"
            changed = True
        if self.mt_engine != "local_ollama":
            self.mt_engine = "local_ollama"
            changed = True
        if self.tts_engine != "sherpa":
            self.tts_engine = "sherpa"
            changed = True
        if self.live_speech_mode != "pipeline":
            self.live_speech_mode = "pipeline"
            changed = True
        return changed

    def snapshot_cloud_engines(self) -> None:
        """Save current cloud engine settings before entering Private/Offline mode."""
        self.cloud_engine_backup = {
            "asr_engine": self.asr_engine,
            "mt_engine": self.mt_engine,
            "tts_engine": self.tts_engine,
            "live_speech_mode": self.live_speech_mode,
        }

    def restore_cloud_engines(self, explicit_keys: set[str] | None = None) -> bool:
        """Restore saved cloud engine settings when leaving Private/Offline mode."""
        backup = self.cloud_engine_backup if isinstance(self.cloud_engine_backup, dict) else {}
        skip = explicit_keys or set()
        changed = False
        if backup:
            for key in ("asr_engine", "mt_engine", "tts_engine", "live_speech_mode"):
                if key in skip or key not in backup:
                    continue
                val = backup.get(key)
                if isinstance(val, str) and val and getattr(self, key, None) != val:
                    setattr(self, key, val)
                    changed = True
            return changed

        # Fallback when leaving offline_mode with no prior snapshot (e.g. upgraded from
        # an older version that saved offline_mode=True): unpin local-only engines cleanly.
        fallback = {
            "asr_engine": "custom_openai" if self.asr_engine == "local" else self.asr_engine,
            "mt_engine": "auto" if self.mt_engine == "local_ollama" else self.mt_engine,
            "tts_engine": "edge" if self.tts_engine in ("local", "sherpa") else self.tts_engine,
        }
        try:
            from core.gemini_live_protocol import resolve_gemini_api_key
            if resolve_gemini_api_key(self):
                fallback["live_speech_mode"] = "gemini_live"
        except Exception:
            pass
        for key, val in fallback.items():
            if key in skip:
                continue
            if getattr(self, key, None) != val:
                setattr(self, key, val)
                changed = True
        return changed

    @field_validator("speaker_diarization_enabled", mode="before")
    @classmethod
    def _normalize_diarization_enabled(cls, value):
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)

    @field_validator("speaker_similarity_threshold", mode="before")
    @classmethod
    def _normalize_diarization_threshold(cls, value):
        try:
            t = float(value)
        except (TypeError, ValueError):
            t = 0.6
        return min(0.95, max(0.25, t))

    @field_validator("speaker_diarization_backend", mode="before")
    @classmethod
    def _normalize_diarization_backend(cls, value):
        v = str(value or "auto").strip().lower()
        return v if v in ("auto", "neural", "acoustic") else "auto"

    @field_validator("speaker_embedding_model", mode="before")
    @classmethod
    def _normalize_speaker_embedding_model(cls, value):
        v = str(value or "eres2net_base").strip().lower()
        return v if v in ("eres2net_base", "titanet_small") else "eres2net_base"

    @field_validator("asr_engine", mode="before")
    @classmethod
    def _normalize_asr_engine(cls, value):
        # turbo/standard are cloud model presets; "local" is faster-whisper on-device.
        return value if value in ("groq_turbo", "groq_standard", "custom_openai", "local") else "custom_openai"

    @field_validator("asr_local_model", mode="before")
    @classmethod
    def _normalize_asr_local_model(cls, value):
        name = str(value or "tiny").strip().lower()
        return name if name in ASR_LOCAL_MODELS else "tiny"

    @field_validator("asr_local_device", mode="before")
    @classmethod
    def _normalize_asr_local_device(cls, value):
        device = str(value or "cpu").strip().lower()
        return device if device in ("cpu", "cuda") else "cpu"

    @field_validator("asr_local_compute_type", mode="before")
    @classmethod
    def _normalize_asr_local_compute_type(cls, value):
        ctype = str(value or "int8").strip().lower()
        allowed = {"int8", "int8_float16", "float16", "float32", "default"}
        return ctype if ctype in allowed else "int8"

    @field_validator("mt_engine", mode="before")
    @classmethod
    def _normalize_mt_engine(cls, value):
        return value if value in ("auto", "local_ollama") else "auto"

    @field_validator("live_speech_mode", mode="before")
    @classmethod
    def _normalize_live_speech_mode(cls, value):
        return value if value == "gemini_live" else "pipeline"

    @field_validator("gemini_live_model", mode="before")
    @classmethod
    def _normalize_gemini_live_model(cls, value):
        return value if value in ("gemini-4-live-translate", "gemini-4-live") else "gemini-4-live-translate"

    @field_validator("tts_engine", mode="before")
    @classmethod
    def _normalize_tts_engine(cls, v):
        if v in ("local", "edge", "openai", "sherpa", "google"):
            return v
        return "edge"

    @field_validator("tts_sherpa_voice", mode="before")
    @classmethod
    def _normalize_tts_sherpa_voice(cls, v):
        allowed = {
            "female",
            "male",
            "pt_pt_dii",
            "pt_pt_tugao",
            "pt_pt_miro",
            "pt_br_dii",
            "pt_br_faber",
            "pt_br_miro",
        }
        val = str(v or "female").strip().lower()
        return val if val in allowed else "female"

    @field_validator("tts_google_voice")
    @classmethod
    def _validate_google_voice(cls, value):
        if not any(value in voices for voices in GOOGLE_FRENCH_VOICES.values()):
            raise ValueError("Select a French Chirp 3 HD voice.")
        return value

    @field_validator("active_scene", mode="before")
    @classmethod
    def _normalize_active_scene(cls, value):
        allowed = {"meeting", "lecture", "media", "customer", "speak"}
        return value if value in allowed else "meeting"

    last_receive_source_lang: str = Field(default="fr")
    last_receive_target_lang: str = Field(default="zh")
    receive_tts_enabled: bool = Field(default=False)
    receive_tts_output_device: str = Field(default="system")
    receive_tts_volume: int = Field(default=70, ge=0, le=100)
    last_send_source_lang: str = Field(default="zh")
    last_send_target_lang: str = Field(default="fr")
    last_send_output_device: str = Field(default="default")
    last_send_input_device: str = Field(default="mic:default")
    last_send_transcribe_only: bool = Field(default=False)
    send_monitor_mode: str = Field(default="off")

    @field_validator("send_monitor_mode", mode="before")
    @classmethod
    def _normalize_send_monitor_mode(cls, value):
        normalized = str(value or "").strip().lower()
        return normalized if normalized in ("off", "chime", "monitor") else "off"
    remember_language: bool = Field(default=True)
    audio_monitoring_device: Optional[str] = Field(default=None)
    subtitle_floating_font_size: int = Field(default=18)
    subtitle_panel_font_size: int = Field(default=11)
    subtitle_opacity: float = Field(default=0.8)
    subtitle_color: str = Field(default="#ffffff")
    subtitle_mode: str = Field(default="bilingual")
    speaker_diarization_enabled: bool = Field(default=False)
    speaker_similarity_threshold: float = Field(default=0.6)
    # auto | neural (sherpa-onnx) | acoustic (numpy fallback)
    speaker_diarization_backend: str = Field(default="auto")
    # eres2net_base | titanet_small — ONNX models under MODELS_DIR/speaker/
    speaker_embedding_model: str = Field(default="eres2net_base")
    app_theme: str = Field(default="dark")
    app_language: str = Field(default="zh")
    sidebar_show_labels: bool = Field(default=False)
    tutorial_completed: bool = Field(default=False)
    # Workflow scene preset: meeting | lecture | media | customer | speak
    active_scene: str = Field(default="meeting")
    hotkey_toggle_receive: str = Field(default="ctrl+shift+r")
    hotkey_toggle_send: str = Field(default="ctrl+shift+s")
    hotkey_toggle_subtitle: str = Field(default="ctrl+shift+t")
    hotkey_toggle_all: str = Field(default="ctrl+shift+space")

    # --- Post-session automation (core/automation.py recipe runner) ---
    # Master switch is OFF by default: automation spends the user's own API
    # budget unattended, so it must never start without explicit consent.
    automation_enabled: bool = Field(default=False)
    # The single LLM step (meeting_brief); everything else is local.
    automation_summary_enabled: bool = Field(default=True)
    automation_glossary_candidates: bool = Field(default=True)
    automation_export_docx: bool = Field(default=True)
    automation_export_srt: bool = Field(default=False)
    # Empty => DATA_DIR/exports
    automation_export_dir: str = Field(default="")
    # Optional POST target receiving the run report JSON.
    automation_webhook_url: str = Field(default="")
    # Hard cap on transcript characters sent to the LLM per run.
    automation_max_transcript_chars: int = Field(default=20000)

    # Recording safety guard (3-layer defense against forgotten Cloud capture):
    # - safety_capsule_enabled: always-on-top mini pill with one-click Stop while active
    # - safety_cloud_silence_minutes: auto-stop Cloud streams after N silent minutes (0 = off)
    # - safety_private_silence_minutes: auto-stop Private streams after N silent minutes (0 = off)
    # - safety_cloud_confirm_minutes: periodic confirmation while Cloud stays active (0 = off)
    safety_capsule_enabled: bool = Field(default=True)
    safety_cloud_silence_minutes: int = Field(default=3)
    safety_private_silence_minutes: int = Field(default=10)
    safety_cloud_confirm_minutes: int = Field(default=45)
    receive_chinese_privacy_guard: bool = Field(default=True)
    acknowledged_notice_app_version: str = Field(default="")
    acknowledged_notice_revision: str = Field(default="")
    acknowledged_notice_at: str = Field(default="")

    @field_validator("safety_capsule_enabled", "receive_chinese_privacy_guard", mode="before")
    @classmethod
    def _normalize_safety_capsule_enabled(cls, value):
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)

    @field_validator("safety_cloud_silence_minutes", mode="before")
    @classmethod
    def _normalize_safety_cloud_silence_minutes(cls, value):
        try:
            n = int(value)
        except (TypeError, ValueError):
            return 3
        return max(0, min(60, n))

    @field_validator("safety_private_silence_minutes", mode="before")
    @classmethod
    def _normalize_safety_private_silence_minutes(cls, value):
        try:
            n = int(value)
        except (TypeError, ValueError):
            return 10
        return max(0, min(120, n))

    @field_validator("safety_cloud_confirm_minutes", mode="before")
    @classmethod
    def _normalize_safety_cloud_confirm_minutes(cls, value):
        try:
            n = int(value)
        except (TypeError, ValueError):
            return 45
        return max(0, min(240, n))


def _load_json_settings():
    """Load runtime overrides from settings.json."""
    import json
    if not _SETTINGS_FILE.exists():
        return {}
    try:
        return json.loads(_SETTINGS_FILE.read_bytes())
    except Exception as e:
        import logging
        logging.warning(f"Failed to load settings.json: {e}")
        return {}


def _load_fallback_secrets():
    """Read the per-user DPAPI-protected secret map on Windows."""
    if os.name != "nt" or not _FALLBACK_SECRETS_FILE.exists():
        return {}
    try:
        import win32crypt

        protected = _FALLBACK_SECRETS_FILE.read_bytes()
        raw = win32crypt.CryptUnprotectData(protected, None, None, None, 0)[1]
        values = json.loads(raw.decode("utf-8"))
        return values if isinstance(values, dict) else {}
    except Exception:
        return {}


def _save_fallback_secret(name, value):
    """Update one secret in the DPAPI-protected fallback map."""
    if os.name != "nt":
        return not value
    try:
        import win32crypt

        with _fallback_secrets_lock:
            values = _load_fallback_secrets()
            if value:
                values[name] = value
            else:
                values.pop(name, None)
            if not values:
                try:
                    _FALLBACK_SECRETS_FILE.unlink()
                except FileNotFoundError:
                    pass
                return True
            payload = json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            protected_result = win32crypt.CryptProtectData(payload, "TranscribePro", None, None, None, 0)
            # pywin32 returns raw bytes on current Windows builds; older
            # wrappers returned ``(description, bytes)``.
            protected = (
                protected_result[1]
                if isinstance(protected_result, tuple)
                else protected_result
            )
            _atomic_write_bytes(
                _FALLBACK_SECRETS_FILE, protected, label="secrets.bin"
            )
        return True
    except Exception as e:
        import logging
        logging.error(f"Failed to store {name} in encrypted fallback: {e}")
        return False


def _load_keyring_secret(name):
    if HAS_KEYRING:
        try:
            value = keyring.get_password("TranscribePro", name)
            if value is not None:
                return value
        except Exception:
            pass
    return _load_fallback_secrets().get(name)


def _save_keyring_secret(name, value):
    keyring_saved = False
    if HAS_KEYRING:
        try:
            if value:
                keyring.set_password("TranscribePro", name, value)
            else:
                try:
                    keyring.delete_password("TranscribePro", name)
                except keyring.errors.PasswordDeleteError:
                    pass
            keyring_saved = True
        except Exception as e:
            import logging
            logging.warning(f"OS keyring unavailable for {name}; using encrypted fallback: {e}")
    # Windows Credential Manager can report a successful write and later
    # return no entry (seen in packaged/dev Electron launches). Mirror every
    # secret to the per-user DPAPI file so a restart cannot silently lose it.
    if os.name == "nt":
        return _save_fallback_secret(name, value)
    return keyring_saved


def _init_settings():
    """Initialize settings with priority: .env < settings.json < keyring."""
    defaults = Settings()
    overrides = _load_json_settings()
    values = defaults.model_dump()
    values.update({k: v for k, v in overrides.items() if k in type(defaults).model_fields and v is not None})
    s = Settings.model_validate(values)
    # OS keyring takes highest priority for every secret.
    if (value := _load_keyring_secret("groq_api_key")) is not None:
        s.groq_api_key = value
    if (value := _load_keyring_secret("groq_api_keys")) is not None:
        try:
            s.groq_api_keys = json.loads(value)
        except (TypeError, ValueError):
            s.groq_api_keys = []
    if (value := _load_keyring_secret("openai_api_key")) is not None:
        s.openai_api_key = value
    for profile in s.provider_profiles:
        profile_id = str(profile.get("id", ""))
        if profile_id and (value := _load_keyring_secret(f"provider:{profile_id}")) is not None:
            profile["api_key"] = value
    return s


def _is_rename_refused(exc: OSError) -> bool:
    """True when a rename was refused by access policy rather than by real I/O failure.

    Windows returns WinError 5 (ERROR_ACCESS_DENIED) when the redirector still
    holds a delete-pending reference to the destination, which is what happens
    on SMB shares and cloud-synced folders after a read. Some network/FUSE
    mounts report EBUSY or EPERM for the same situation. ENOSPC, EROFS and
    plain I/O errors are *not* rename refusals and must surface to the caller.
    """
    if isinstance(exc, PermissionError):
        return True
    if getattr(exc, "winerror", None) in (5, 32):  # ACCESS_DENIED, SHARING_VIOLATION
        return True
    return getattr(exc, "errno", None) in (errno.EACCES, errno.EPERM, errno.EBUSY)


def _atomic_write_bytes(path: Path, data: bytes, *, label: str) -> None:
    """Write data to path atomically, tolerating filesystems that refuse rename.

    The fast path is write tmp then os.replace, so a crash mid-write cannot leave a
    truncated file. That path is not universally available:

    * On SMB/network shares and some cloud-sync folders (OneDrive, roaming profiles),
      os.replace over a file this process has *just read* raises PermissionError
      (WinError 5) on every attempt. The Windows redirector keeps a short-lived
      delete-pending hold on the target after the read, so the replacement rename is
      denied even though every handle is closed. Both callers here read the file
      first: save_settings diffs removed provider profiles and _save_fallback_secret
      merges into the existing map. That makes this the common case on those
      filesystems rather than an edge case.
    * Some FUSE/network mounts do not support rename between the two names.

    Strategy:
      1. Try os.replace with a few short backoff retries. This absorbs the transient
         sharing-violation window on local NTFS and on shares where the hold has
         already been released.
      2. If every retry is refused, fall back to an in-place truncating write. That
         gives up crash-atomicity but preserves the user data, which is strictly
         better than returning False and rolling back the keyring entries that were
         just written.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "wb") as handle:
        handle.write(data)
        handle.flush()
        try:
            os.fsync(handle.fileno())
        except OSError:
            pass

    last_error = None
    for attempt in range(_SETTINGS_REPLACE_ATTEMPTS):
        try:
            os.replace(tmp, path)
            return
        except OSError as exc:
            if not _is_rename_refused(exc):
                # A genuine failure (ENOSPC, EROFS, IO error) must NOT be masked
                # by the in-place fallback: the caller has to see it so it can
                # roll the keyring back and keep on-disk state consistent.
                try:
                    tmp.unlink()
                except OSError:
                    pass
                raise
            last_error = exc
            if attempt < _SETTINGS_REPLACE_ATTEMPTS - 1:
                time.sleep(0.05 * (attempt + 1))

    import logging
    logging.warning(
        "atomic %s replace refused (%s); falling back to in-place write",
        label,
        last_error,
    )
    with open(path, "wb") as handle:
        handle.write(data)
        handle.flush()
        try:
            os.fsync(handle.fileno())
        except OSError:
            pass
    try:
        tmp.unlink()
    except OSError:
        pass


def _write_settings_file(payload: str) -> None:
    """Persist settings.json through the shared atomic writer."""
    _atomic_write_bytes(_SETTINGS_FILE, payload.encode("utf-8"), label="settings.json")


def save_settings():
    """Persist non-secrets to JSON and secrets to the OS keyring.

    Atomicity contract:
      * Keyring writes happen *first*. If ANY keyring write fails, the
        JSON file is NOT rewritten, so we never end up with the on-disk
        file disagreeing with the in-memory state.
      * For the keyring batch itself, we write to a snapshot of the
        current desired state. If a single write fails (e.g. one
        profile's key was rejected by the OS), we still attempt the
        remaining writes and only fail the whole call at the end — this
        keeps the partial state observable so the UI can warn the user
        that some secrets did not persist.
    """
    # Serialize so two concurrent settings save calls cannot tear the file.
    # The keyring writes below are OS-level and safe on their own; the file
    # write was the one prone to clobbering under load.
    with _settings_save_lock:
        data = settings.model_dump()
        secrets = {
            "groq_api_key": data.pop("groq_api_key", ""),
            "groq_api_keys": json.dumps(data.pop("groq_api_keys", [])),
            "openai_api_key": data.pop("openai_api_key", ""),
        }
        profiles = data.get("provider_profiles", [])
        stored_profiles = _load_json_settings().get("provider_profiles", [])
        active_profile_ids = {str(profile.get("id", "")) for profile in profiles}
        for profile in stored_profiles if isinstance(stored_profiles, list) else []:
            profile_id = str(profile.get("id", ""))
            if profile_id and profile_id not in active_profile_ids:
                secrets[f"provider:{profile_id}"] = ""
        for profile in profiles:
            profile_id = str(profile.get("id", ""))
            api_key = profile.pop("api_key", "")
            if profile_id:
                secrets[f"provider:{profile_id}"] = api_key
        # Snapshot the on-disk state BEFORE any writes so we can roll back
        # the keyring to the pre-save state if the JSON write fails. This
        # is best-effort: not all keyring backends support undo, but on
        # Windows Credential Manager and macOS Keychain the delete+set
        # round-trip is at least idempotent.
        keyring_snapshot = {name: _load_keyring_secret(name) for name in secrets}
        keyring_failures: list[str] = []
        for name, value in secrets.items():
            if not _save_keyring_secret(name, value):
                keyring_failures.append(name)
        if keyring_failures:
            import logging
            logging.error(
                f"Failed to persist secrets to keyring: {keyring_failures}. "
                "settings.json not rewritten to keep on-disk and in-memory "
                "state in sync."
            )
            return False
        try:
            _SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(data, ensure_ascii=False, indent=2)
            _write_settings_file(payload)
        except Exception as e:
            import logging
            logging.error(f"Failed to save settings: {e}")
            # Roll back the keyring writes we just made so the in-memory
            # state and the persistent state agree. Without this the user
            # would see the new secrets in keyring but the old config in
            # the JSON file, which leads to "my settings disappeared on
            # restart" bug reports.
            for name, previous in keyring_snapshot.items():
                try:
                    if previous is None:
                        try:
                            if HAS_KEYRING:
                                keyring.delete_password("TranscribePro", name)
                        except Exception:
                            pass
                    else:
                        _save_keyring_secret(name, previous)
                except Exception as rb_exc:
                    logging.warning(
                        f"Could not roll back keyring entry {name!r}: {rb_exc}"
                    )
            return False
        return True


def save_api_key(api_key):
    """Convenience: set key in-memory, persist to keyring.

    Historically this also wrote the key to ``os.environ['GROQ_API_KEY']``
    so subprocesses (e.g. ``ffmpeg`` invocations) could pick it up. That
    leaks the key into the process environment, where it is inherited by
    every child process and can be observed via ``/proc/<pid>/environ``
    on Linux or ``Get-CimInstance Win32_Process`` on Windows. Modern
    TranscribePro only needs the key in-process and the keyring; if a
    legacy subprocess still depends on the env var, callers can opt in
    explicitly with ``set_legacy_env=True``.
    """
    settings.groq_api_key = api_key
    _save_keyring_secret("groq_api_key", api_key)


def _migrate_plaintext_secrets():
    data = _load_json_settings()
    profiles = data.get("provider_profiles", [])
    profiles = profiles if isinstance(profiles, list) else []
    if (any(key in data for key in ("groq_api_key", "groq_api_keys", "openai_api_key")) or
            any(isinstance(profile, dict) and profile.get("api_key")
                for profile in profiles)):
        return save_settings()
    return True


settings = _init_settings()
_migrate_plaintext_secrets()
if settings.migrate_legacy_groq_to_profile():
    save_settings()
if settings.migrate_provider_models():
    save_settings()
