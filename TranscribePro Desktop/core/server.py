"""
TranscribePro - Backend API & WebSocket daemon
"""
import asyncio, json, os, re, secrets
# hf-xet can stall indefinitely at 0 MB behind Windows proxies/VPNs; force reliable HTTP downloads.
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "60")
import httpx
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from pathlib import Path
from fastapi import FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, FileResponse, Response
from pydantic import BaseModel, ConfigDict, StrictBool
from starlette.background import BackgroundTask
from loguru import logger
from config import GOOGLE_FRENCH_VOICES, LOGS_DIR, settings, save_settings
from urllib.parse import quote as _quote

def _safe_content_disposition(filename: str, fallback: str = "download.bin") -> str:
    """Build a Content-Disposition header that survives user-controlled filenames.

    The default ``filename=`` value is percent-encoded so the header is always
    ASCII-safe, and a parallel RFC 5987 ``filename*=`` carries the original
    UTF-8 name for browsers that follow the modern spec. Old ASCII-only
    browsers see the percent-encoded form; modern browsers display the
    UTF-8 form. A ``fallback`` is used when ``filename`` is empty after
    stripping control characters and path separators."""
    cleaned = ''.join(c for c in str(filename or '') if c.isprintable() and c not in '"\'')
    if not cleaned:
        cleaned = fallback
    ascii_fallback = cleaned.encode("ascii", "replace").decode("ascii").replace("?", "_")
    utf8_encoded = _quote(cleaned, safe="")
    return (
        f'attachment; filename="{ascii_fallback}"; '
        f"filename*=UTF-8''{utf8_encoded}"
    )

from core.pipeline import translation_manager
from core.diagnostics import redact_text
from core.provider_http import provider_url

DAEMON_TOKEN = os.getenv("TRANSCRIBEPRO_DAEMON_TOKEN", "")


class ConnectionManager:
    # Bounded outgoing queue: if a WS client is so slow that we back up by
    # EVENT_QUEUE_MAXSIZE messages, we drop the oldest. This protects the
    # daemon from unbounded memory growth when a single UI hangs. The status
    # loop still drains the queue as fast as it can, so a brief stall is
    # absorbed; a sustained stall gets `dropped` events logged.
    EVENT_QUEUE_MAXSIZE = 1024

    def __init__(self):
        self.active = set()
        self.q: asyncio.Queue = asyncio.Queue(maxsize=self.EVENT_QUEUE_MAXSIZE)
        self._dropped = 0

    async def connect(self, ws):
        await ws.accept()
        self.active.add(ws)

    def disconnect(self, ws):
        self.active.discard(ws)

    def send(self, t, d):
        # ``get_running_loop`` is the only loop accessor that is safe to call
        # from worker threads in 3.10+ — ``get_event_loop`` is deprecated and
        # can create a new loop on demand when none is running, which would
        # orphan the queued event. Fall back to the policy's loop if we are
        # not in an asyncio context yet (e.g. during interpreter shutdown).
        try:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = asyncio.get_event_loop_policy().get_event_loop()
            if not loop or not loop.is_running():
                # No live loop: usually means the daemon is mid-shutdown.
                # Log at debug so the user can grep the daemon log if they
                # wonder why a translation never reached the UI.
                logger.debug(
                    f"Event {t!r} dropped: no running asyncio loop."
                )
                return
            event = {"type": t, "data": d}
            # Drain a slot first so the new event can always be enqueued;
            # this trades per-event throughput for bounded memory.
            try:
                self.q.put_nowait(event)
            except asyncio.QueueFull:
                try:
                    self.q.get_nowait()  # drop oldest
                    self._dropped += 1
                except Exception:
                    pass
                try:
                    self.q.put_nowait(event)
                except Exception:
                    pass
        except Exception as exc:
            # Never let a logging/event failure crash the producer, but
            # do log it once so a silent-drop stream doesn't go completely
            # unnoticed in the daemon log.
            logger.debug(f"Event {t!r} dispatch raised: {exc!r}")

    @property
    def dropped(self) -> int:
        return self._dropped

    async def loop(self):
        while True:
            e = await self.q.get()
            for ws in list(self.active):
                try:
                    await ws.send_json(e)
                except Exception:
                    self.disconnect(ws)


mgr = ConnectionManager()
translation_manager.set_event_sink(mgr.send)


def pipeline_status(direction):
    pipeline = getattr(translation_manager, f"{direction}_pipeline")
    text_only = bool(getattr(pipeline, "text_only", False))
    running = pipeline is not None and not text_only
    data = {
        "direction": direction,
        "status": "Stopping" if getattr(pipeline, "_stopping", False) else "Running" if running else "Stopped",
        "running": running,
    }
    if pipeline is not None:
        data.update(
            session_id=getattr(pipeline, "_session_id", None),
            resumed=bool(getattr(pipeline, "_resumed", False)),
        )
    if direction == "send" and pipeline:
        playback = getattr(pipeline, "playback", None)
        data.update(
            input_device=getattr(pipeline, "device_id", None) or "mic:default",
            output_device=(playback.device_id or "default") if playback else None,
            text_only=text_only,
            source_lang=getattr(pipeline, "source_lang", None),
            target_lang=getattr(pipeline, "target_lang", None),
        )
    return data


def send_status(direction):
    mgr.send("status", pipeline_status(direction))


@asynccontextmanager
async def lifespan(app: FastAPI):
    from core.provider_http import provider_http_pool
    from core.tts_engine import tts_manager

    async with provider_http_pool():
        mgr.q = asyncio.Queue(maxsize=mgr.EVENT_QUEUE_MAXSIZE)
        event_task = asyncio.create_task(mgr.loop())
        try:
            yield
        finally:
            try:
                await translation_manager.stop_all()
            finally:
                event_task.cancel()
                with suppress(asyncio.CancelledError):
                    await event_task
                await tts_manager.close_google_client()


app = FastAPI(title="TranscribePro Backend", lifespan=lifespan)
from core.phrases import phrase_router as _phrase_router, phrase_store as _phrase_store
app.include_router(_phrase_router)
app.add_middleware(CORSMiddleware,
    # Packaged renderer uses file:// (reported as null by some Chromium
    # versions); development uses only the fixed Vite port.
    allow_origins=["app://.", "file://", "null"],
    allow_origin_regex=r"^http://(localhost|127\.0\.0\.1):5175$",
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-TranscribePro-Token"],
)


@app.middleware("http")
async def require_daemon_token(request: Request, call_next):
    if request.method == "OPTIONS":
        return await call_next(request)
    if not DAEMON_TOKEN:
        logger.error("Daemon request rejected because TRANSCRIBEPRO_DAEMON_TOKEN is not configured")
        return JSONResponse(status_code=503, content={"error": "Daemon authentication is not configured"})
    provided_token = request.headers.get("X-TranscribePro-Token") or ""
    if not secrets.compare_digest(provided_token, DAEMON_TOKEN):
        return JSONResponse(status_code=401, content={"error": "Unauthorized"})
    return await call_next(request)


@app.exception_handler(Exception)
async def handler(request, exc):
    logger.exception("Unhandled daemon exception")
    return JSONResponse(
        status_code=500,
        content={"error": "Internal server error", "error_code": "INTERNAL_ERROR"},
    )


def _public_provider_profiles(profiles):
    return [
        {**profile, "api_key": "", "has_api_key": bool(profile.get("api_key"))}
        for profile in profiles
    ]


@app.get("/api/settings")
def get_s():
    _resolve_text_provider()
    data = settings.model_dump()
    data["tts_google_voices"] = GOOGLE_FRENCH_VOICES
    data["provider_profiles"] = _public_provider_profiles(data.get("provider_profiles", []))
    # Never return raw secrets to the renderer.
    data["has_groq_api_key"] = False
    data["groq_api_key_count"] = 0
    data["groq_api_key"] = ""
    data["groq_api_keys"] = []
    data["has_openai_api_key"] = bool(data.get("openai_api_key"))
    data["openai_api_key"] = ""
    return data


@app.post("/api/settings")
def set_s(d: dict):
    fields = type(settings).model_fields
    values = settings.model_dump()
    # Groq secrets: never accept accidental wipes from unrelated settings posts.
    # - groq_keys_merge + groq_key_slots: empty slot keeps existing key at that index
    # - groq_keys_replace: full overwrite from groq_api_key / groq_api_keys
    merge_groq_keys = bool(d.pop("groq_keys_merge", False))
    replace_groq_keys = bool(d.pop("groq_keys_replace", False))
    replace_openai_key = bool(d.pop("openai_key_replace", False))
    groq_key_slots = d.pop("groq_key_slots", None)

    if merge_groq_keys and isinstance(groq_key_slots, list):
        old_keys = []
        if values.get("groq_api_key"):
            old_keys.append(values["groq_api_key"])
        old_keys.extend(k for k in (values.get("groq_api_keys") or []) if k)
        slots = [str(s or "").strip() for s in groq_key_slots]
        if slots and all(not s for s in slots):
            merged = []
        else:
            merged = []
            for index, slot in enumerate(slots):
                if slot:
                    merged.append(slot)
                elif index < len(old_keys):
                    merged.append(old_keys[index])
        values["groq_api_key"] = merged[0] if merged else ""
        values["groq_api_keys"] = merged[1:]
        d.pop("groq_api_key", None)
        d.pop("groq_api_keys", None)
    elif not replace_groq_keys:
        d.pop("groq_api_key", None)
        d.pop("groq_api_keys", None)
    if not replace_openai_key:
        d.pop("openai_api_key", None)
    if "provider_profiles" in d:
        previous = {profile.get("id"): profile for profile in values.get("provider_profiles", [])}
        profiles = []
        for profile in d["provider_profiles"] if isinstance(d["provider_profiles"], list) else []:
            if not isinstance(profile, dict) or not profile.get("id"):
                continue
            merged = {key: profile.get(key, "") for key in ("id", "name", "base_url", "api_key", "api_format", "text_model", "asr_model", "tts_model", "models")}
            merged["api_format"] = merged["api_format"] or "chat_completions"
            merged["models"] = merged["models"] if isinstance(merged["models"], list) else []
            if not merged["api_key"] and merged["id"] in previous:
                merged["api_key"] = previous[merged["id"]].get("api_key", "")
            profiles.append(merged)
        had_groq_profile = any(
            isinstance(profile, dict) and "api.groq.com" in str(profile.get("base_url", "")).lower()
            for profile in (values.get("provider_profiles") or [])
        )
        has_groq_profile = any("api.groq.com" in str(profile.get("base_url", "")).lower() for profile in profiles)
        if (
            not has_groq_profile
            and not merge_groq_keys
            and not replace_groq_keys
            and (had_groq_profile or values.get("groq_api_key") or values.get("groq_api_keys"))
        ):
            values["legacy_groq_migrated"] = True
            values["groq_api_key"] = ""
            values["groq_api_keys"] = []
        d = {**d, "provider_profiles": profiles}
    prev_offline = bool(settings.offline_mode)
    if "offline_mode" in d and bool(d["offline_mode"]) and not prev_offline:
        settings.snapshot_cloud_engines()
        values["cloud_engine_backup"] = dict(settings.cloud_engine_backup)
    values.update({k: v for k, v in d.items() if k in fields})
    try:
        validated = type(settings).model_validate(values)
    except Exception as e:
        return JSONResponse(status_code=422, content={"error": "Invalid settings"})
    if "provider_profiles" in d:
        validated.migrate_provider_models(import_legacy=False)
    for key in fields:
        setattr(settings, key, getattr(validated, key))
    # Offline / Private mode pins ASR/MT/TTS to the local stack (whisper + Ollama + SAPI)
    # and restores the saved cloud stack cleanly when toggled back off.
    if prev_offline and not settings.offline_mode:
        if settings.restore_cloud_engines(explicit_keys=set(d.keys())):
            d = {
                **d,
                "asr_engine": settings.asr_engine,
                "mt_engine": settings.mt_engine,
                "tts_engine": settings.tts_engine,
                "live_speech_mode": settings.live_speech_mode,
            }
    if settings.apply_offline_mode_engines():
        d = {
            **d,
            "asr_engine": settings.asr_engine,
            "mt_engine": settings.mt_engine,
            "tts_engine": settings.tts_engine,
            "live_speech_mode": settings.live_speech_mode,
        }
    if set(d) & {"api_provider", "openai_base_url", "openai_model", "provider_profiles", "text_provider_profile", "text_model_id", "mt_engine", "ollama_model", "ollama_base_url", "offline_mode", "live_speech_mode"}:
        from core.cache import translation_cache
        translation_cache.clear()
    if not save_settings():
        return JSONResponse(status_code=500, content={"error": "Settings saved, but credentials could not be stored securely."})
    return {
        "status": "ok",
        "groq_api_key_count": len(settings.get_all_api_keys()),
        "has_groq_api_key": bool(settings.get_all_api_keys()),
        "asr_engine": settings.asr_engine,
        "mt_engine": settings.mt_engine,
        "tts_engine": settings.tts_engine,
        "live_speech_mode": settings.live_speech_mode,
        "offline_mode": settings.offline_mode,
        **({"provider_profiles": _public_provider_profiles(settings.provider_profiles)} if "provider_profiles" in d else {}),
    }


def _resolve_text_provider():
    """Resolve text/MT provider. Prefer profiles; migrate legacy built-in Groq keys once."""
    try:
        if settings.migrate_legacy_groq_to_profile():
            save_settings()
    except Exception as exc:
        logger.warning(f"provider migration skipped: {exc}")

    profile = settings.get_provider_profile(settings.text_provider_profile)
    base = str(profile.get("base_url", "") or settings.openai_base_url or "").rstrip("/")
    if base:
        return "custom_openai", False
    if settings.get_current_api_key():
        return "groq", False
    return "custom_openai", False


@app.get("/api/providers/connectivity")
async def provider_connectivity():
    """Probe whether the active text/ASR cloud provider is reachable from this network."""
    from core.errors import classify_exception, format_http_error, http_error_detail

    checks = []
    provider, healed = _resolve_text_provider()

    if settings.asr_engine == "local":
        from core.asr_engine import asr_manager
        local = asr_manager.local_status()
        checks.append({
            "id": "local_asr",
            "ok": bool(local.get("available")),
            "status_code": 200 if local.get("available") else 0,
            "code": None if local.get("available") else "local_asr",
            "message": (
                f"Local ASR ready ({local.get('model', 'tiny')})"
                if local.get("available")
                else (local.get("error") or "Local ASR package missing")
            ),
        })

    if settings.mt_engine == "local_ollama":
        from core.local_readiness import is_ollama_model_installed

        base = (settings.ollama_base_url or "http://localhost:11434").rstrip("/")
        configured_model = (settings.ollama_model or "").strip()
        try:
            base = provider_url(base).rstrip("/")
            async with httpx.AsyncClient(timeout=5.0, trust_env=base.startswith("https://"), follow_redirects=False) as client:
                response = await client.get(f"{base}/api/tags")
            if response.status_code >= 400:
                checks.append({
                    "id": "ollama",
                    "ok": False,
                    "status_code": response.status_code,
                    "code": "ollama",
                    "message": f"Ollama HTTP {response.status_code}",
                })
            else:
                installed = []
                has_models_list = False
                try:
                    raw_models = response.json().get("models")
                    if isinstance(raw_models, list):
                        has_models_list = True
                        installed = [
                            str(item.get("name") or "").strip()
                            for item in raw_models
                            if isinstance(item, dict) and str(item.get("name") or "").strip()
                        ]
                except Exception:
                    installed = []
                # If /api/tags returns a model list, verify the configured model is actually installed.
                if configured_model and has_models_list:
                    has_model = is_ollama_model_installed(configured_model, installed)
                else:
                    has_model = True
                checks.append({
                    "id": "ollama",
                    "ok": has_model,
                    "status_code": response.status_code,
                    "code": None if has_model else "ollama",
                    "message": (
                        f"Ollama ready ({configured_model})" if has_model and configured_model else
                        "Ollama reachable" if has_model else
                        f"Ollama model '{configured_model}' is not downloaded yet. Open Private Mode to download it."
                    ),
                })
        except Exception as exc:
            checks.append({
                "id": "ollama",
                "ok": False,
                "status_code": 0,
                "code": "ollama",
                "message": redact_text(str(exc))[:200],
            })
    elif provider == "custom_openai":
        profile = settings.get_provider_profile(settings.text_provider_profile)
        base = str(profile.get("base_url", "") or settings.openai_base_url or "").rstrip("/")
        if not base:
            checks.append({
                "id": "custom_openai",
                "ok": False,
                "status_code": 0,
                "code": "provider_config",
                "message": (
                    "Translation provider is OpenAI-compatible, but Base URL is empty. "
                    "Switch to Groq in Settings → Translation, or add a compatible provider with a Base URL."
                ),
            })
        else:
            headers = {"Authorization": f"Bearer {profile['api_key']}"} if profile.get("api_key") else {}
            try:
                base = provider_url(base).rstrip("/")
                async with httpx.AsyncClient(timeout=8.0, trust_env=base.startswith("https://"), follow_redirects=False) as client:
                    response = await client.get(f"{base}/models", headers=headers)
                if response.status_code < 400:
                    checks.append({
                        "id": "custom_openai",
                        "ok": True,
                        "status_code": response.status_code,
                        "code": None,
                        "message": "Provider reachable",
                    })
                else:
                    msg = format_http_error("OpenAI-compatible", response, "connectivity")
                    checks.append({
                        "id": "custom_openai",
                        "ok": False,
                        "status_code": response.status_code,
                        "code": classify_exception(RuntimeError(msg)),
                        "message": msg,
                        "detail": http_error_detail(response),
                    })
            except Exception as exc:
                checks.append({
                    "id": "custom_openai",
                    "ok": False,
                    "status_code": 0,
                    "code": "network",
                    "message": redact_text(f"Connection failed: {exc}")[:200],
                })
    else:
        key = settings.get_current_api_key()
        if not key:
            checks.append({
                "id": "groq",
                "ok": False,
                "status_code": 0,
                "code": "api_key",
                "message": "Groq API key is not configured.",
            })
        else:
            try:
                async with httpx.AsyncClient(timeout=8.0) as client:
                    response = await client.get(
                        "https://api.groq.com/openai/v1/models",
                        headers={"Authorization": f"Bearer {key}"},
                    )
                if response.status_code < 400:
                    checks.append({
                        "id": "groq",
                        "ok": True,
                        "status_code": response.status_code,
                        "code": None,
                        "message": "Groq reachable",
                    })
                else:
                    msg = format_http_error("Groq", response, "connectivity")
                    code = classify_exception(RuntimeError(msg))
                    checks.append({
                        "id": "groq",
                        "ok": False,
                        "status_code": response.status_code,
                        "code": code,
                        "message": msg,
                        "detail": http_error_detail(response),
                    })
            except Exception as exc:
                checks.append({
                    "id": "groq",
                    "ok": False,
                    "status_code": 0,
                    "code": "network",
                    "message": redact_text(f"Connection failed: {exc}")[:200],
                })

    if settings.live_speech_mode == "gemini_live" and not settings.offline_mode:
        from core.gemini_live_protocol import resolve_gemini_api_key
        gemini_key = resolve_gemini_api_key(settings)
        checks.append({
            "id": "gemini_live",
            "ok": bool(gemini_key),
            "status_code": 200 if gemini_key else 0,
            "code": None if gemini_key else "provider_config",
            "message": (
                f"Gemini Live ready ({settings.gemini_live_model})"
                if gemini_key
                else "Gemini Live mode requires a Google Gemini provider profile with an API key."
            ),
        })

    ok = all(item.get("ok") for item in checks) if checks else False
    primary = next((item for item in checks if not item.get("ok")), None)
    return {
        "status": "ok",
        "ok": ok,
        "provider": provider,
        "healed_to_groq": healed,
        "checks": checks,
        "code": None if ok else (primary or {}).get("code") or "network",
        "message": "ok" if ok else (primary or {}).get("message") or "Provider unreachable",
    }


@app.post("/api/providers/test")
async def test_provider(d: dict):
    profile = settings.get_provider_profile(str(d.get("profile_id", "")))
    base = str(profile.get("base_url", "")).rstrip("/")
    if not base:
        return JSONResponse(status_code=422, content={"error": "A Base URL is required."})
    headers = {"Authorization": f"Bearer {profile['api_key']}"} if profile.get("api_key") else {}
    try:
        base = provider_url(base).rstrip("/")
        async with httpx.AsyncClient(timeout=10.0, trust_env=base.startswith("https://"), follow_redirects=False) as client:
            response = await client.get(f"{base}/models", headers=headers)
    except Exception as exc:
        return JSONResponse(status_code=502, content={"error": redact_text(f"Connection failed: {exc}")})
    if response.status_code >= 400:
        from core.errors import format_http_error
        return JSONResponse(status_code=502, content={"error": format_http_error("Provider", response, "test")})
    return {"status": "ok"}


@app.post("/api/providers/models")
async def list_provider_models(d: dict):
    """Fetch available model IDs exposed by a configured provider profile."""
    from core.provider_models import fetch_provider_models

    profile = settings.get_provider_profile(str(d.get("profile_id", "")))
    if not str(profile.get("base_url", "")).strip():
        return JSONResponse(status_code=422, content={"error": "A Base URL is required."})
    try:
        discovered_models = await fetch_provider_models(profile)
    except Exception as exc:
        return JSONResponse(status_code=502, content={"error": redact_text(str(exc))})
    return {"models": discovered_models}


@app.get("/api/gemini-live/readiness")
def gemini_live_readiness():
    """Explain whether Gemini Live will actually be used for the next session.

    ``settings.live_speech_mode`` alone does not decide it: offline mode,
    transcribe-only capture and text-only send all bypass Gemini Live, and a
    session without a resolvable Google API key silently falls back to the
    standard pipeline. Returning the decision plus the reason lets the UI warn
    before the user starts a meeting instead of after it produced no
    translation.
    """
    from core.gemini_live_protocol import GEMINI_LIVE_MODELS, resolve_gemini_api_key

    mode = getattr(settings, "live_speech_mode", "pipeline")
    requested_model = str(getattr(settings, "gemini_live_model", "") or "")
    model = requested_model if requested_model in GEMINI_LIVE_MODELS else GEMINI_LIVE_MODELS[0]

    blockers: list[str] = []
    if mode != "gemini_live":
        blockers.append("mode_is_pipeline")
    if getattr(settings, "offline_mode", False):
        blockers.append("offline_mode")
    if not resolve_gemini_api_key(settings, str(getattr(settings, "gemini_live_provider_profile", "") or "")):
        blockers.append("missing_api_key")

    return {
        "mode": mode,
        "active": not blockers,
        "blockers": blockers,
        "model": model,
        "model_recognized": requested_model in GEMINI_LIVE_MODELS,
        "requested_model": requested_model,
        "known_models": list(GEMINI_LIVE_MODELS),
    }


@app.post("/api/gemini-live/test")
async def test_gemini_live(d: dict):
    """Verify Google Gemini Live WebSocket handshake using configured credentials."""
    from core.gemini_live_turn import GeminiLiveError, test_gemini_live_connection
    from core.gemini_live_protocol import GEMINI_LIVE_MODELS, resolve_gemini_api_key

    profile_id = str(d.get("profile_id") or "")
    requested_model = str(d.get("model") or settings.gemini_live_model or GEMINI_LIVE_MODELS[0])
    model = requested_model if requested_model in GEMINI_LIVE_MODELS else GEMINI_LIVE_MODELS[0]
    api_key = resolve_gemini_api_key(settings, profile_id)
    if not api_key:
        return JSONResponse(
            status_code=422,
            content={"error": "Add a Google Gemini provider profile with an API key first."},
        )
    try:
        return await test_gemini_live_connection(api_key, model)
    except GeminiLiveError as exc:
        return JSONResponse(status_code=502, content={"error": redact_text(str(exc))})


@app.post("/api/gemini-live/preview-voice")
async def preview_gemini_live_voice_endpoint(d: dict):
    """Synthesize a brief spoken sample using the chosen Gemini Live voice."""
    from core.gemini_live_preview import preview_gemini_live_voice
    from core.gemini_live_protocol import GEMINI_LIVE_VOICES, resolve_gemini_api_key
    from core.gemini_live_turn import GeminiLiveError

    profile_id = str((d or {}).get("profile_id") or "")
    voice_name = str((d or {}).get("voice_name") or "").strip()
    if voice_name and voice_name not in GEMINI_LIVE_VOICES:
        return JSONResponse(status_code=422, content={"error": "Unsupported Gemini Live voice."})
    language = str((d or {}).get("language") or settings.app_language or "zh")
    api_key = resolve_gemini_api_key(settings, profile_id)
    if not api_key:
        return JSONResponse(
            status_code=422,
            content={"error": "Add a Google Gemini provider profile with an API key first."},
        )
    try:
        wav_bytes = await preview_gemini_live_voice(api_key, voice_name=voice_name, language=language)
        return Response(content=wav_bytes, media_type="audio/wav")
    except GeminiLiveError as exc:
        return JSONResponse(status_code=502, content={"error": redact_text(str(exc))})


@app.post("/api/providers/test-model")
async def test_provider_model(d: dict):
    """Verify that one configured model is exposed by its provider.

    The model record stored on the profile is shaped like
    ``{"id": "<uuid>", "type": "text", "name": "<user-typed display>"}``.
    The user-typed ``name`` is the value we expect to see in the
    provider's ``/v1/models`` response (OpenAI / Groq / etc. all expose
    ``data[*].id``). To be tolerant of casing / ``provider/`` prefixes,
    we also accept a case-insensitive match and a ``provider/``-prefix
    match. If nothing matches we still return 422 — but with the actual
    listed model names so the user can fix the typo."""
    profile = settings.get_provider_profile(str(d.get("profile_id", "")))
    model_id = str(d.get("model_id", ""))
    models = profile.get("models", []) if isinstance(profile.get("models"), list) else []
    model = next((item for item in models if isinstance(item, dict) and item.get("id") == model_id), None)
    if not model:
        return JSONResponse(status_code=404, content={"error": "Model not found."})
    base = str(profile.get("base_url", "")).rstrip("/")
    if not base:
        return JSONResponse(status_code=422, content={"error": "A Base URL is required."})
    headers = {"Authorization": f"Bearer {profile['api_key']}"} if profile.get("api_key") else {}
    try:
        base = provider_url(base).rstrip("/")
        async with httpx.AsyncClient(timeout=10.0, trust_env=base.startswith("https://"), follow_redirects=False) as client:
            response = await client.get(f"{base}/models", headers=headers)
    except Exception as exc:
        return JSONResponse(status_code=502, content={"error": redact_text(f"Connection failed: {exc}")})
    if response.status_code >= 400:
        from core.errors import format_http_error
        return JSONResponse(status_code=502, content={"error": format_http_error("Provider", response, "model test")})
    try:
        listed = [str(item.get("id", "")) for item in response.json().get("data", []) if isinstance(item, dict) and item.get("id")]
    except (TypeError, ValueError):
        listed = []
    listed_set = {entry for entry in listed}
    listed_lower = {entry.lower() for entry in listed}
    requested = str(model.get("name", "")).strip()
    requested_lower = requested.lower()
    if not requested:
        return JSONResponse(status_code=422, content={"error": "Model name is empty."})
    matched = requested if requested in listed_set else next(
        (entry for entry in listed if entry.lower() == requested_lower), ""
    )
    if not matched:
        matched = next(
            (entry for entry in listed if entry.rsplit("/", 1)[-1].lower() == requested_lower),
            "",
        )
    if not matched:
        sample = ", ".join(listed[:8])
        if sample and len(listed) > 8:
            sample = f"{sample}, … (+{len(listed) - 8} more)"
        return JSONResponse(status_code=422, content={
            "error": f"Model {requested!r} is not listed by this provider. Listed: {sample or '(none)'}",
        })

    # A model-list lookup only proves that the key can read metadata. Probe
    # the actual runtime endpoint so the green check also validates quota,
    # permissions and the request format used by live translation.
    try:
        kind = str(model.get("type", ""))
        if kind == "text":
            from core.mt_engine_openai import OpenAILLMEngine
            await OpenAILLMEngine().complete(
                "Return exactly OK.",
                "OK",
                timeout=15.0,
                profile_id=str(d.get("profile_id", "")),
                model=matched,
            )
        elif kind == "asr":
            import math
            from core.asr_engine import asr_manager
            sample_rate = 16000
            tone = [0.02 * math.sin(2 * math.pi * 440 * i / sample_rate) for i in range(sample_rate)]
            await asr_manager._transcribe_compatible(
                f"{base}/audio/transcriptions",
                str(profile.get("api_key", "") or ""),
                matched,
                tone,
                sample_rate,
                "en",
                str(profile.get("name") or "provider"),
                allow_empty=True,
            )
    except Exception as exc:
        return JSONResponse(status_code=502, content={"error": redact_text(str(exc))[:500]})

    return {"status": "ok", "model": matched, "tested": str(model.get("type", ""))}


@app.get("/api/asr/local-status")
def asr_local_status():
    """Report faster-whisper availability without downloading models."""
    from core.asr_engine import asr_manager
    return asr_manager.local_status()


@app.post("/api/asr/prepare")
def asr_prepare():
    """Prepare the selected model before capture; explicit retries bypass cooldown."""
    from core.asr_engine import asr_manager
    try:
        asr_manager._ensure_local_model(retry=True)
        return asr_manager.local_status()
    except Exception as exc:
        return JSONResponse(status_code=503, content={"error": redact_text(str(exc))[:500]})


@app.get("/api/local/status")
async def local_private_status():
    """Return hardware tier, Ollama status/installed models, local ASR status, and pull progress."""
    from core.asr_engine import asr_manager
    from core.local_readiness import (
        fetch_ollama_tags,
        find_cached_asr_models,
        is_ollama_model_installed,
        ollama_pull_manager,
        probe_hardware,
    )

    hardware = await asyncio.to_thread(probe_hardware)
    ollama = await fetch_ollama_tags()
    asr = {**asr_manager.local_status(), "cached_models": find_cached_asr_models()}
    configured_model = (settings.ollama_model or "").strip() or hardware.get("recommended_ollama_model") or "gemma2:2b"
    model_installed = ollama["running"] and is_ollama_model_installed(configured_model, ollama["models"])
    has_cached_asr = bool(asr.get("cached_models"))
    ready = bool(
        hardware["can_run_local"]
        and ollama["running"]
        and model_installed
        and asr.get("available")
        and has_cached_asr
    )
    return {
        "hardware": hardware,
        "ollama": {
            **ollama,
            "configured_model": configured_model,
            "configured_model_installed": model_installed,
        },
        "asr": asr,
        "pull": ollama_pull_manager.status(),
        "offline_mode": bool(settings.offline_mode),
        "ready": ready,
    }


@app.post("/api/ollama/pull")
async def ollama_pull_model(d: dict):
    """Start streaming download of an Ollama model directly from the app (no terminal)."""
    from core.local_readiness import ollama_pull_manager, probe_hardware

    model = str((d or {}).get("model") or "").strip()
    if not model:
        return JSONResponse(status_code=422, content={"error": "Model name is required."})
    hardware = await asyncio.to_thread(probe_hardware)
    if not hardware["can_run_local"]:
        reasons = "; ".join(hardware.get("block_reasons") or [])
        return JSONResponse(
            status_code=409,
            content={"error": f"Local model download locked on this hardware ({reasons}).", "hardware": hardware},
        )
    try:
        state = ollama_pull_manager.start(model)
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": str(exc)})
    except RuntimeError as exc:
        return JSONResponse(status_code=409, content={"error": str(exc)})
    return state


@app.get("/api/ollama/pull-status")
def ollama_pull_status():
    """Return live progress for an in-flight Ollama model pull."""
    from core.local_readiness import ollama_pull_manager
    return ollama_pull_manager.status()


@app.post("/api/ollama/warmup")
async def ollama_warmup_model(d: dict | None = None):
    """Pre-load the active Ollama model into GPU VRAM so the first spoken line is fast."""
    from core.mt_engine_ollama import warmup_ollama_model

    model = str((d or {}).get("model") or settings.ollama_model or "").strip()
    if not model:
        return JSONResponse(status_code=422, content={"error": "Model name is required."})
    result = await warmup_ollama_model(model)
    if not result.get("ok"):
        return JSONResponse(status_code=503, content={"error": redact_text(str(result.get("error") or "Warmup failed."))[:300]})
    return result


@app.post("/api/tts/prepare-offline")
async def prepare_offline_tts(d: dict | None = None):
    """Pre-download offline Sherpa neural voice pack(s) for active target languages."""
    from core.tts_engine import (
        SHERPA_SUPPORTED_LANGUAGES,
        _ensure_sherpa_tts_bundle_for_language,
        _normalize_sherpa_lang,
    )

    raw_langs = (d or {}).get("languages")
    if isinstance(raw_langs, list) and raw_langs:
        candidates = [str(item) for item in raw_langs]
    else:
        candidates = [settings.last_send_target_lang]
        if settings.receive_tts_enabled:
            candidates.append(settings.last_receive_target_lang)
    prepared: list[str] = []
    skipped: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        lang = _normalize_sherpa_lang(raw)
        if not lang or lang in seen:
            continue
        seen.add(lang)
        if lang not in SHERPA_SUPPORTED_LANGUAGES:
            skipped.append(lang)
            continue
        try:
            await asyncio.to_thread(_ensure_sherpa_tts_bundle_for_language, lang)
            prepared.append(lang)
        except Exception as exc:
            return JSONResponse(
                status_code=503,
                content={"error": redact_text(str(exc))[:300], "prepared": prepared, "failed_language": lang},
            )
    return {"status": "ok", "prepared": prepared, "skipped": skipped}


@app.post("/api/setup/check")
async def setup_check():
    """Check the configured inference paths, rather than just model metadata."""
    import numpy as np
    from core.asr_engine import asr_manager
    from core.mt_engine import mt_manager

    checks = []
    try:
        if settings.asr_engine == "local":
            local = asr_manager.local_status()
            if not local.get("available") or not local.get("loaded"):
                raise RuntimeError(local.get("load_error") or local.get("error") or
                                   "Prepare the local ASR model before starting.")
        else:
            sample_rate = 16000
            tone = (0.02 * np.sin(2 * np.pi * 440 * np.arange(sample_rate) / sample_rate)).astype(np.float32)
            await asr_manager.transcribe(tone, sample_rate, "en", allow_empty=True)
        checks.append({"id": "asr", "ok": True, "message": "ASR ready"})
    except Exception as exc:
        checks.append({"id": "asr", "ok": False, "message": redact_text(str(exc))[:500]})

    local_mt = settings.offline_mode or settings.mt_engine == "local_ollama"
    try:
        if settings.live_speech_mode == "gemini_live" and not settings.offline_mode:
            from core.gemini_live_turn import test_gemini_live_connection
            from core.gemini_live_protocol import resolve_gemini_api_key

            gemini_key = resolve_gemini_api_key(settings)
            if not gemini_key:
                raise RuntimeError("Add a Google Gemini provider profile with an API key first.")
            await test_gemini_live_connection(gemini_key, settings.gemini_live_model)
        elif local_mt:
            # Use inference directly: /api/tags alone cannot prove the model works.
            base = (settings.ollama_base_url or "http://localhost:11434").rstrip("/")
            base = provider_url(base).rstrip("/")
            async with httpx.AsyncClient(timeout=30.0, trust_env=base.startswith("https://"), follow_redirects=False) as client:
                response = await client.post(f"{base}/api/chat", json={
                    "model": settings.ollama_model or "gemma2:9b",
                    "messages": [{"role": "user", "content": "Reply OK."}],
                    "stream": False,
                })
                response.raise_for_status()
                if not response.json().get("message", {}).get("content", "").strip():
                    raise RuntimeError("Ollama returned an empty response.")
        else:
            await mt_manager._complete_text_provider("Reply OK.", "OK", timeout=15.0)
        checks.append({"id": "ollama" if local_mt else "translation", "ok": True, "message": "Translation ready"})
    except Exception as exc:
        checks.append({"id": "ollama" if local_mt else "translation", "ok": False, "message": redact_text(str(exc))[:500]})

    return {"ok": all(c["ok"] for c in checks), "checks": checks}


@app.get("/api/speaker/status")
def speaker_status():
    """Report speaker diarization availability and current session stats."""
    from core.speaker_diarization import speaker_diarizer
    speaker_diarizer.configure(
        threshold=settings.speaker_similarity_threshold,
        backend=getattr(settings, "speaker_diarization_backend", "auto"),
        model_id=getattr(settings, "speaker_embedding_model", "eres2net_base"),
    )
    status = speaker_diarizer.status()
    status["enabled"] = bool(settings.speaker_diarization_enabled)
    status["threshold"] = float(settings.speaker_similarity_threshold)
    return status


@app.post("/api/speaker/prepare")
def speaker_prepare():
    """Download/load the neural speaker embedding model (may take a minute)."""
    from core.speaker_diarization import speaker_diarizer
    speaker_diarizer.configure(
        threshold=settings.speaker_similarity_threshold,
        backend=getattr(settings, "speaker_diarization_backend", "auto") or "neural",
        model_id=getattr(settings, "speaker_embedding_model", "eres2net_base"),
    )
    ok = speaker_diarizer._ensure_neural()
    status = speaker_diarizer.status()
    status["prepared"] = bool(ok)
    if not ok:
        return JSONResponse(status_code=503, content=status)
    return status


@app.get("/api/devices")
def get_dev():
    from core.audio_capture import MAC_AUDIO, AudioPlayback, SystemAudioCapture, MicrophoneCapture
    r = {"system_loopback": [], "microphones": [], "outputs": [], "receive_outputs": [], "mac_audio": MAC_AUDIO}
    try:
        for d in SystemAudioCapture.list_devices():
            r["system_loopback"].append({"id": d.id, "name": d.name})
    except Exception:
        pass
    try:
        seen = set()
        for d in MicrophoneCapture.list_devices():
            if d.name not in seen:
                seen.add(d.name)
                r["microphones"].append({"id": d.id, "name": d.name, "is_loopback": d.is_loopback})
    except Exception:
        pass
    try:
        for d in AudioPlayback.list_devices():
            r["outputs"].append({"id": d.id, "name": d.name})
    except Exception:
        pass
    try:
        for d in AudioPlayback.list_receive_devices():
            r["receive_outputs"].append({"id": d.id, "name": d.name})
    except Exception:
        pass
    return r


@app.get("/api/processes")
def get_proc():
    from core.audio_capture import MAC_AUDIO, SystemAudioCapture
    if MAC_AUDIO:
        return {"processes": [], "helper_ok": False, "source": "virtual-device"}
    try:
        return SystemAudioCapture.list_audio_processes_info()
    except Exception as exc:
        logger.warning(f"/api/processes failed: {exc}")
        return {
            "processes": [],
            "helper_ok": False,
            "source": "none",
            "message": redact_text(str(exc)),
        }


@app.get("/api/history")
def get_hist(count: int = 100, offset: int = Query(default=0, ge=0, le=2**63 - 1)):
    from core.history import history_manager
    entries = history_manager.get_recent(count, offset=offset)
    return [{"id": getattr(e, "id", 0), "timestamp": e.timestamp, "source_text": e.source_text, "translated_text": e.translated_text,
             "source_lang": e.source_lang, "target_lang": e.target_lang, "direction": e.direction,
             "session_id": e.session_id, "session_name": e.session_name,
             "speaker_id": getattr(e, "speaker_id", 0) or 0,
             "start_ms": e.start_ms, "end_ms": e.end_ms, "scene": getattr(e, "scene", "meeting") or "meeting"}
            for e in entries]


@app.post("/api/history/rename")
def rename_hist(d: dict):
    from core.history import history_manager
    sid, name = d.get("session_id", ""), d.get("new_name", "")
    if name:
        history_manager.rename_session(sid, name)
        return {"status": "ok"}
    return {"status": "error"}


@app.post("/api/history/clear")
def clear_hist():
    from core.history import history_manager
    history_manager.clear()
    return {"status": "ok"}


class ClearLocalDataRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    history: StrictBool = False
    recordings: StrictBool = False
    stats: StrictBool = False
    cache: StrictBool = False


@app.post("/api/data/clear")
async def clear_local_data(request: ClearLocalDataRequest):
    from core.cache import translation_cache
    from core.history import history_manager
    from core.phrases import phrase_player
    from core.recorder import audio_recorder
    from core.session_artifacts import clear_all as clear_session_artifacts
    from core.stats import stats_manager

    if translation_manager.receive_pipeline or translation_manager.send_output_busy or audio_recorder.is_recording:
        return JSONResponse(status_code=409, content={"code": "session_active", "error": "Stop the active session before clearing local data."})

    result = {"history": False, "recordings_deleted": 0, "stats": False, "cache": False, "errors": []}
    for name, clear in (
        ("history", history_manager.clear),
        ("stats", stats_manager.clear),
        ("cache", translation_cache.clear),
    ):
        if getattr(request, name):
            try:
                clear()
                if name == "history":
                    clear_session_artifacts()
                elif name == "cache":
                    phrase_player.clear_audio_cache()
                result[name] = True
            except Exception:
                logger.exception("Could not clear local {}", name)
                result["errors"].append(name)

    if request.recordings:
        try:
            for path in audio_recorder.dir.glob("rec_*.wav"):
                if path.is_file() and not path.is_symlink():
                    if audio_recorder.delete_recording(path.name):
                        result["recordings_deleted"] += 1
                    elif "recordings" not in result["errors"]:
                        result["errors"].append("recordings")
        except OSError:
            logger.exception("Could not enumerate local recordings")
            if "recordings" not in result["errors"]:
                result["errors"].append("recordings")
    return {"status": "partial" if result["errors"] else "ok", **result}


_retrying_translation_ids: set[int] = set()


@app.post("/api/history/session/{session_id}/entry/{entry_id}/translate")
async def retry_history_translation(session_id: str, entry_id: int):
    from core.history import history_manager
    from core.mt_engine import mt_manager
    entry = history_manager.get_session_entry(session_id, entry_id)
    if entry is None:
        return JSONResponse(status_code=404, content={"error": "History entry not found."})
    if entry.translated_text.strip():
        return {"id": entry_id, "text": entry.translated_text}
    if not entry.source_text or not entry.target_lang:
        return JSONResponse(status_code=422, content={"error": "This entry has no source text or target language."})
    for pipeline in (translation_manager.receive_pipeline, translation_manager.send_pipeline):
        if pipeline and pipeline._session_id == session_id and entry_id not in pipeline.failed_translation_ids:
            return JSONResponse(status_code=409, content={"error": "The original translation is still in progress."})
    if entry_id in _retrying_translation_ids:
        return JSONResponse(status_code=409, content={"error": "A retry is already in progress for this subtitle."})
    _retrying_translation_ids.add(entry_id)
    try:
        try:
            text, _provider = await mt_manager.translate(entry.source_text, entry.source_lang, entry.target_lang)
            if not text.strip():
                raise RuntimeError("The translation model returned an empty result.")
        except Exception as exc:
            return JSONResponse(status_code=502, content={"error": redact_text(str(exc))})
        if not history_manager.update_translation(entry_id, text):
            return JSONResponse(status_code=500, content={"error": "Could not save translation; original text is retained."})
        from core.stats import stats_manager
        stats_manager.record_mt(text)
        return {"id": entry_id, "text": text}
    finally:
        _retrying_translation_ids.discard(entry_id)


@app.post("/api/subtitles/summarize-selection")
async def summarize_subtitle_selection(d: dict):
    from core.mt_engine import mt_manager, subtitle_summary_markdown

    text = d.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 240000:
        return JSONResponse(status_code=422, content={"error": "Select between 1 and 240,000 characters of subtitle text."})
    try:
        summary = subtitle_summary_markdown(await mt_manager.summarize(text.strip(), "subtitle_selection"))
    except RuntimeError as exc:
        return JSONResponse(status_code=503, content={"error": redact_text(str(exc))})
    return {"summary": summary}


@app.post("/api/history/summarize")
async def summarize_hist(d: dict):
    from core.history import history_manager
    from core.mt_engine import mt_manager
    sid = d.get("session_id", "")
    entries = history_manager.get_by_session(sid) if sid else history_manager.get_recent(200)
    lines = [e.translated_text or e.source_text for e in entries if (e.translated_text or e.source_text)]
    if not lines:
        return JSONResponse(status_code=404, content={"status": "error", "message": "No transcript for this session."})
    try:
        summary = await mt_manager.summarize("\n".join(lines), str(d.get("mode", "meeting")))
    except RuntimeError as exc:
        return JSONResponse(status_code=503, content={"status": "error", "message": redact_text(str(exc))})
    try:
        from core.session_artifacts import set_summary as _persist_summary
        if sid:
            _persist_summary(str(sid), summary, str(d.get("mode", "meeting")))
    except Exception as exc:
        logger.warning(f"persist summary failed: {exc}")
    return {"status": "ok", "summary": summary}


@app.post("/api/history/scene-pack")
async def scene_pack(d: dict):
    """One-click post-session output driven by the session's scene preset."""
    from core.history import history_manager
    from core.mt_engine import mt_manager
    from core.scenes import get_scene, normalize_scene

    sid = str(d.get("session_id", "") or "")
    entries = history_manager.get_by_session(sid) if sid else history_manager.get_recent(200)
    if not entries:
        return JSONResponse(status_code=404, content={"status": "error", "message": "No transcript for this session."})

    scene_id = normalize_scene(
        d.get("scene")
        or getattr(entries[0], "scene", None)
        or settings.active_scene
    )
    scene = get_scene(scene_id)
    lines = [e.translated_text or e.source_text for e in entries if (e.translated_text or e.source_text)]
    if not lines:
        return JSONResponse(status_code=404, content={"status": "error", "message": "No transcript for this session."})

    if scene.get("prefer_brief"):
        timed = [
            f"[{entry.start_ms}] {entry.translated_text or entry.source_text}"
            for entry in entries
            if entry.translated_text or entry.source_text
        ]
        try:
            raw_brief = await mt_manager.summarize("\n".join(timed), "meeting_brief")
            from core.errors import parse_llm_json
            payload = parse_llm_json(raw_brief)
        except json.JSONDecodeError:
            return JSONResponse(status_code=502, content={"status": "error", "message": "The AI returned an invalid meeting brief."})
        except RuntimeError as exc:
            return JSONResponse(status_code=503, content={"status": "error", "message": redact_text(str(exc))})
        if not isinstance(payload, dict):
            return JSONResponse(status_code=502, content={"status": "error", "message": "The AI returned an invalid meeting brief."})
        valid_timestamps = {entry.start_ms for entry in entries}
        for key in ("decisions", "action_items", "risks", "open_questions"):
            payload[key] = [item for item in payload.get(key, []) if isinstance(item, dict)]
            for item in payload[key]:
                if item.get("timestamp_ms") not in valid_timestamps:
                    item.pop("timestamp_ms", None)
        payload["summary"] = str(payload.get("summary", ""))
        try:
            from core.session_artifacts import set_brief as _persist_brief
            if sid:
                _persist_brief(sid, payload)
        except Exception as exc:
            logger.warning(f"persist scene brief failed: {exc}")
        return {
            "status": "ok",
            "kind": "brief",
            "scene": scene_id,
            "summary_mode": scene["summary_mode"],
            "brief": payload,
        }

    try:
        summary = await mt_manager.summarize("\n".join(lines), str(scene["summary_mode"]))
    except RuntimeError as exc:
        return JSONResponse(status_code=503, content={"status": "error", "message": redact_text(str(exc))})
    try:
        from core.session_artifacts import set_summary as _persist_summary
        if sid:
            _persist_summary(sid, summary, str(scene["summary_mode"]))
    except Exception as exc:
        logger.warning(f"persist scene summary failed: {exc}")
    return {
        "status": "ok",
        "kind": "summary",
        "scene": scene_id,
        "summary_mode": scene["summary_mode"],
        "summary": summary,
    }


@app.post("/api/history/meeting-brief")
async def meeting_brief(d: dict):
    from core.history import history_manager
    from core.mt_engine import mt_manager

    sid = d.get("session_id", "")
    entries = history_manager.get_by_session(sid) if sid else history_manager.get_recent(200)
    lines = [
        f"[{entry.start_ms}] {entry.translated_text or entry.source_text}"
        for entry in entries
        if entry.translated_text or entry.source_text
    ]
    if not lines:
        return JSONResponse(status_code=404, content={"status": "error", "message": "No transcript for this session."})

    try:
        raw_brief = await mt_manager.summarize("\n".join(lines), "meeting_brief")
        from core.errors import parse_llm_json
        payload = parse_llm_json(raw_brief)
    except json.JSONDecodeError:
        return JSONResponse(status_code=502, content={"status": "error", "message": "The AI returned an invalid meeting brief."})
    except RuntimeError as exc:
        return JSONResponse(status_code=503, content={"status": "error", "message": redact_text(str(exc))})

    if not isinstance(payload, dict):
        return JSONResponse(status_code=502, content={"status": "error", "message": "The AI returned an invalid meeting brief."})
    valid_timestamps = {entry.start_ms for entry in entries}
    for key in ("decisions", "action_items", "risks", "open_questions"):
        payload[key] = [item for item in payload.get(key, []) if isinstance(item, dict)]
        for item in payload[key]:
            if item.get("timestamp_ms") not in valid_timestamps:
                item.pop("timestamp_ms", None)
    payload["summary"] = str(payload.get("summary", ""))
    try:
        from core.session_artifacts import set_brief as _persist_brief
        if sid:
            _persist_brief(str(sid), payload)
    except Exception as exc:
        logger.warning(f"persist meeting brief failed: {exc}")
    return {"status": "ok", "brief": payload}


@app.get("/api/history/artifacts")
def history_artifacts():
    """All cached session briefs/summaries/reviewed actions."""
    from core.session_artifacts import list_artifacts
    return {"sessions": list_artifacts()}


@app.get("/api/history/session/{session_id}/artifacts")
def history_session_artifacts(session_id: str):
    from core.session_artifacts import get_session
    return {"session_id": session_id, **get_session(session_id)}


@app.get("/api/history/session/{session_id}/artifact/{kind}")
def download_history_artifact(session_id: str, kind: str):
    from core.automation import resolve_session_artifact
    try:
        path = resolve_session_artifact(session_id, kind)
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "Invalid artifact request"})
    except (FileNotFoundError, OSError):
        return JSONResponse(status_code=404, content={"error": "Session artifact has not been generated or is no longer available"})
    media = {
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "srt": "text/plain; charset=utf-8",
    }.get(kind, "application/json")
    return FileResponse(path, media_type=media, headers={
        "Content-Disposition": _safe_content_disposition(path.name),
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    })


@app.put("/api/history/session/{session_id}/brief")
def history_put_brief(session_id: str, d: dict):
    from core.session_artifacts import set_brief
    brief = d.get("brief") if isinstance(d, dict) else None
    if not isinstance(brief, dict):
        return JSONResponse(status_code=400, content={"status": "error", "message": "brief object required"})
    row = set_brief(session_id, brief)
    return {"status": "ok", "session": row}


@app.put("/api/history/session/{session_id}/summary")
def history_put_summary(session_id: str, d: dict):
    from core.session_artifacts import set_summary
    summary = str((d or {}).get("summary") or "")
    mode = str((d or {}).get("mode") or "")
    row = set_summary(session_id, summary, mode)
    return {"status": "ok", "session": row}


@app.put("/api/history/session/{session_id}/reviewed-actions")
def history_put_reviewed(session_id: str, d: dict):
    from core.session_artifacts import set_reviewed_actions
    indices = (d or {}).get("indices") or []
    if not isinstance(indices, list):
        indices = []
    row = set_reviewed_actions(session_id, indices)
    return {"status": "ok", "session": row}


INSIGHT_TYPES = {"meeting", "tutorial", "news", "customer", "interview", "lecture", "media", "general"}


def session_transcript(session_id: str):
    from core.history import history_manager
    entries = history_manager.get_by_session(session_id) if session_id else history_manager.get_recent(200)
    lines = [entry.translated_text or entry.source_text for entry in entries if entry.translated_text or entry.source_text]
    return entries, "\n".join(lines)


@app.post("/api/history/insight-recommendation")
async def insight_recommendation(d: dict):
    from core.mt_engine import mt_manager

    _, transcript = session_transcript(d.get("session_id", ""))
    if not transcript:
        return JSONResponse(status_code=404, content={"status": "error", "message": "No transcript for this session."})
    try:
        raw = await mt_manager.summarize(transcript, "insight_recommendation")
        from core.errors import parse_llm_json
        recommendation = parse_llm_json(raw)
    except (json.JSONDecodeError, RuntimeError) as exc:
        return JSONResponse(status_code=503, content={"status": "error", "message": redact_text(str(exc))})
    if not isinstance(recommendation, dict) or recommendation.get("type") not in INSIGHT_TYPES:
        recommendation = {"type": "general", "confidence": 0, "reason": "The content is best handled as a general summary."}
    recommendation["confidence"] = max(0, min(100, int(recommendation.get("confidence", 0))))
    recommendation["reason"] = str(recommendation.get("reason", ""))
    return {"status": "ok", "recommendation": recommendation}


@app.post("/api/history/insight")
async def generate_insight(d: dict):
    from core.mt_engine import mt_manager

    insight_type = d.get("type", "general")
    if insight_type not in INSIGHT_TYPES:
        return JSONResponse(status_code=400, content={"status": "error", "message": "Unsupported insight type."})
    _, transcript = session_transcript(d.get("session_id", ""))
    if not transcript:
        return JSONResponse(status_code=404, content={"status": "error", "message": "No transcript for this session."})
    custom_goal = str(d.get("custom_goal", "")).strip()[:500]
    mode = f"insight_{insight_type}"
    if custom_goal:
        transcript = f"User goal: {custom_goal}\n\nTranscript:\n{transcript}"
    try:
        insight = await mt_manager.summarize(transcript, mode)
    except RuntimeError as exc:
        return JSONResponse(status_code=503, content={"status": "error", "message": redact_text(str(exc))})
    return {"status": "ok", "insight": insight}


@app.get("/api/history/export")
def export_hist(fmt: str = "txt", session_id: str = ""):
    from core.history import history_manager
    import tempfile
    exporters = {
        "txt": history_manager.export_txt,
        "srt": history_manager.export_srt,
        "json": history_manager.export_json,
        "docx": history_manager.export_docx,
    }
    if fmt not in exporters:
        return JSONResponse(content={"error": "Unsupported export format"}, status_code=400)
    suffix = ".docx" if fmt == "docx" else f".{fmt}"
    t = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    t.close()
    ok = exporters[fmt](Path(t.name), session_id)
    if not ok:
        Path(t.name).unlink(missing_ok=True)
        return JSONResponse(content={"error": "Export failed"}, status_code=500)
    media = {
        "txt": "text/plain",
        "srt": "text/plain",
        "json": "application/json",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }.get(fmt, "application/octet-stream")
    return FileResponse(
        t.name,
        media_type=media,
        filename=f"transcribepro_history.{fmt}",
        background=BackgroundTask(Path(t.name).unlink, missing_ok=True),
    )


@app.post("/api/history/scene-export")
async def scene_export(d: dict):
    """Zip pack: notes.md (scene template + optional AI) + subtitles.srt."""
    import tempfile
    from core.history import history_manager
    from core.mt_engine import mt_manager
    from core.scene_export import build_scene_zip
    from core.scenes import get_scene, normalize_scene

    sid = str(d.get("session_id", "") or "")
    entries = history_manager.get_by_session(sid) if sid else history_manager.get_recent(200)
    if not entries:
        return JSONResponse(status_code=404, content={"status": "error", "message": "No transcript for this session."})

    scene_id = normalize_scene(
        d.get("scene")
        or getattr(entries[0], "scene", None)
        or settings.active_scene
    )
    scene = get_scene(scene_id)
    include_ai = bool(d.get("include_ai", True))
    ai_section = ""
    ai_error = ""

    if include_ai:
        lines = [e.translated_text or e.source_text for e in entries if (e.translated_text or e.source_text)]
        transcript = "\n".join(lines)
        try:
            if scene.get("prefer_brief"):
                timed = [
                    f"[{entry.start_ms}] {entry.translated_text or entry.source_text}"
                    for entry in entries
                    if entry.translated_text or entry.source_text
                ]
                raw = await mt_manager.summarize("\n".join(timed), "meeting_brief")
                try:
                    from core.errors import parse_llm_json
                    payload = parse_llm_json(raw)
                    if isinstance(payload, dict):
                        chunks = [str(payload.get("summary", "")).strip()]
                        for key, title in (
                            ("decisions", "Decisions"),
                            ("action_items", "Action items"),
                            ("risks", "Risks"),
                            ("open_questions", "Open questions"),
                        ):
                            items = [item for item in payload.get(key, []) if isinstance(item, dict)]
                            if not items:
                                continue
                            chunks.append(f"### {title}")
                            for item in items:
                                text = str(item.get("text", "")).strip()
                                if text:
                                    chunks.append(f"- {text}")
                        ai_section = "\n".join(c for c in chunks if c)
                    else:
                        ai_section = raw
                except json.JSONDecodeError:
                    ai_section = raw
            else:
                ai_section = await mt_manager.summarize(transcript, str(scene["summary_mode"]))
        except Exception as exc:
            ai_error = redact_text(str(exc))
            logger.warning(f"scene-export AI section skipped: {exc}")

    session_name = getattr(entries[0], "session_name", "") or sid
    zip_bytes = build_scene_zip(
        entries,
        scene_id=scene_id,
        session_name=session_name,
        session_id=sid,
        ai_section=ai_section,
    )
    t = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    t.write(zip_bytes)
    t.close()
    stamp = datetime.now().strftime("%Y%m%d")
    filename = f"transcribepro-{scene_id}-{stamp}.zip"
    headers = {}
    if ai_error:
        sanitized_ai_error = re.sub(r"[\r\n]+", " ", ai_error).strip()[:200]
        if sanitized_ai_error:
            headers["X-TranscribePro-AI-Error"] = sanitized_ai_error
    return FileResponse(
        t.name,
        media_type="application/zip",
        filename=filename,
        headers=headers,
        background=BackgroundTask(Path(t.name).unlink, missing_ok=True),
    )


@app.get("/api/glossary")
def get_glossary():
    from core.glossary import glossary_manager
    return glossary_manager.terms


@app.post("/api/glossary")
def add_glossary(d: dict):
    from core.glossary import glossary_manager
    return {"status": "ok" if glossary_manager.add_term(d) else "duplicate"}


@app.post("/api/glossary/batch")
def add_glossary_batch(d: dict):
    from core.glossary import glossary_manager
    terms = d.get("terms") if isinstance(d, dict) else None
    if not isinstance(terms, list):
        return JSONResponse(status_code=422, content={"error": "terms must be a list"})
    result = glossary_manager.add_terms_batch(terms)
    return {"status": "ok", **result}


@app.post("/api/history/term-candidates")
def term_candidates(d: dict):
    from core.history import history_manager
    from core.term_candidates import extract_term_candidates
    from core.scenes import normalize_scene

    sid = str(d.get("session_id", "") or "")
    entries = history_manager.get_by_session(sid) if sid else history_manager.get_recent(200)
    if not entries:
        return JSONResponse(status_code=404, content={"status": "error", "message": "No transcript for this session."})
    scene = normalize_scene(
        d.get("scene")
        or getattr(entries[0], "scene", None)
        or settings.active_scene
    )
    min_count = int(d.get("min_count", 2) or 2)
    limit = int(d.get("limit", 30) or 30)
    candidates = extract_term_candidates(
        entries,
        min_count=max(1, min(min_count, 10)),
        limit=max(5, min(limit, 50)),
        scene=scene,
    )
    return {
        "status": "ok",
        "session_id": sid,
        "scene": scene,
        "candidates": candidates,
        "count": len(candidates),
    }


@app.put("/api/glossary/bidirectional")
def set_all_glossary_bidirectional(d: dict):
    from core.glossary import glossary_manager
    enabled = bool((d or {}).get("bidirectional", True))
    updated = glossary_manager.set_all_bidirectional(enabled)
    return {"status": "ok", "updated": updated, "bidirectional": enabled}


@app.put("/api/glossary/{i}")
def update_glossary(i: int, d: dict):
    from core.glossary import glossary_manager
    return {"status": "ok" if glossary_manager.update_term(i, d) else "error"}


@app.delete("/api/glossary/{i}")
def del_glossary(i: int):
    from core.glossary import glossary_manager
    return {"status": "ok" if glossary_manager.delete_term(i) else "error"}


@app.post("/api/glossary/batch-delete")
def batch_delete_glossary(d: dict):
    from core.glossary import glossary_manager
    indices = d.get("indices") if isinstance(d, dict) else None
    if not isinstance(indices, list):
        return JSONResponse(status_code=422, content={"error": "indices must be a list"})
    deleted = glossary_manager.delete_terms_batch(indices)
    return {"status": "ok", "deleted": deleted}


@app.delete("/api/glossary")
def clear_glossary():
    from core.glossary import glossary_manager
    deleted = glossary_manager.clear_terms()
    return {"status": "ok", "deleted": deleted}


@app.get("/api/glossary/export")
def export_glossary(fmt: str = "csv"):
    from core.glossary import glossary_manager
    fmt = (fmt or "csv").lower()
    if fmt == "json":
        body = glossary_manager.export_json()
        return Response(
            content=body,
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": _safe_content_disposition("transcribepro-glossary.json", fallback="glossary.json")},
        )
    body = glossary_manager.export_csv()
    # UTF-8 BOM helps Excel open CJK correctly
    return Response(
        content="\ufeff" + body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": _safe_content_disposition("transcribepro-glossary.csv", fallback="glossary.csv")},
    )


_MAX_GLOSSARY_IMPORT_BYTES = 5 * 1024 * 1024
_ALLOWED_GLOSSARY_EXTENSIONS = {".csv", ".json"}


def _read_glossary_import_file(raw_path: str, fmt: str) -> tuple[str, str]:
    """Validate and read a local CSV/JSON glossary file safely."""
    cleaned_path = str(raw_path or "").strip()
    if not cleaned_path or cleaned_path.startswith(("\\\\", "//")):
        raise ValueError("Provide a valid local .csv or .json glossary file.")
    glossary_file = Path(cleaned_path)
    if glossary_file.is_symlink() or not glossary_file.is_file():
        raise FileNotFoundError("Provide content or an existing local glossary file.")
    suffix = glossary_file.suffix.lower()
    if suffix not in _ALLOWED_GLOSSARY_EXTENSIONS:
        raise ValueError("Only .csv and .json glossary files are supported.")
    if glossary_file.stat().st_size > _MAX_GLOSSARY_IMPORT_BYTES:
        raise ValueError("Glossary file exceeds the 5 MB size limit.")
    resolved_fmt = ("json" if suffix == ".json" else "csv") if fmt == "auto" else fmt
    return glossary_file.read_text(encoding="utf-8"), resolved_fmt


@app.post("/api/glossary/import")
def import_glossary(d: dict):
    """Import glossary from file path (legacy) or inline content.

    Body:
      - content: string (preferred) OR file_path
      - format: auto | csv | json
      - mode: skip | merge | replace
    """
    from core.glossary import glossary_manager

    mode = str((d or {}).get("mode") or "skip").lower()
    fmt = str((d or {}).get("format") or "auto").lower()
    default_bidirectional = bool((d or {}).get("default_bidirectional", False))
    content = (d or {}).get("content")
    if content is None:
        try:
            content, fmt = _read_glossary_import_file(str((d or {}).get("file_path") or ""), fmt)
        except FileNotFoundError:
            return JSONResponse(content={"error": "Provide content or an existing file_path"}, status_code=404)
        except ValueError as exc:
            return JSONResponse(content={"error": str(exc)}, status_code=400)
        except Exception as exc:
            return JSONResponse(content={"error": f"Cannot read file: {redact_text(str(exc))[:200]}"}, status_code=400)
    try:
        if default_bidirectional:
            result = glossary_manager.import_from_text(
                str(content), fmt=fmt, mode=mode, default_bidirectional=True,
            )
        else:
            result = glossary_manager.import_from_text(str(content), fmt=fmt, mode=mode)
    except Exception as exc:
        return JSONResponse(content={"error": redact_text(str(exc))[:300]}, status_code=422)
    return {
        "status": "ok",
        "imported": result.get("added", 0) + result.get("updated", 0),
        **result,
    }


@app.get("/api/glossary/phrases")
def glossary_phrases():
    """Phrases for live subtitle highlighting (longest-first)."""
    from core.glossary import glossary_manager
    return {
        "source": glossary_manager.match_phrases("source"),
        "target": glossary_manager.match_phrases("target"),
    }


@app.get("/api/stats")
def get_stats():
    from core.stats import stats_manager
    return stats_manager.get_summary()


@app.get("/api/diagnostics")
def get_diagnostics():
    """Privacy-safe diagnostic pack (JSON)."""
    from core.diagnostics import build_diagnostic_pack
    return build_diagnostic_pack()


@app.get("/api/diagnostics/text")
def get_diagnostics_text():
    from core.diagnostics import diagnostic_text
    body = diagnostic_text()
    return Response(
        content=body,
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": _safe_content_disposition("transcribepro-diagnostics.json", fallback="diagnostics.json")},
    )


@app.get("/api/history/session/{session_id}/speakers")
def session_speakers(session_id: str):
    from core.history import history_manager
    from core.speaker_labels import speaker_label_store

    counts = history_manager.speaker_counts(session_id)
    labels = speaker_label_store.get_session(session_id)
    speakers = []
    for row in counts:
        sid = int(row.get("speaker_id") or 0)
        speakers.append(
            {
                "speaker_id": sid,
                "count": int(row.get("count") or 0),
                "name": labels.get(str(sid), "") or f"Speaker {sid}",
                "custom": bool(labels.get(str(sid))),
            }
        )
    return {"session_id": session_id, "speakers": speakers, "labels": labels}


@app.post("/api/history/session/{session_id}/speakers/label")
def session_speaker_label(session_id: str, d: dict):
    from core.speaker_labels import speaker_label_store

    try:
        speaker_id = int(d.get("speaker_id"))
    except (TypeError, ValueError):
        return JSONResponse(status_code=422, content={"error": "speaker_id required"})
    name = str(d.get("name") or "")
    labels = speaker_label_store.set_label(session_id, speaker_id, name)
    return {"status": "ok", "labels": labels}


@app.post("/api/history/session/{session_id}/speakers/merge")
def session_speaker_merge(session_id: str, d: dict):
    from core.history import history_manager
    from core.speaker_labels import speaker_label_store

    try:
        from_id = int(d.get("from_id"))
        to_id = int(d.get("to_id"))
    except (TypeError, ValueError):
        return JSONResponse(status_code=422, content={"error": "from_id and to_id required"})
    if from_id == to_id:
        return JSONResponse(status_code=422, content={"error": "from_id and to_id must differ"})
    updated = history_manager.remapper_speaker(session_id, from_id, to_id)
    labels = speaker_label_store.merge_labels(session_id, from_id, to_id)
    return {"status": "ok", "updated": updated, "labels": labels}


@app.get("/api/tts/google-usage")
def tts_google_usage():
    from core.tts_engine import google_tts_usage
    return google_tts_usage()


@app.post("/api/tts/preview")
async def tts_preview(d: dict):
    try:
        from core.tts_engine import tts_manager, TTSUnavailable
        a, media_type = await tts_manager.synthesize(
            d.get("text", "Hello"),
            voice=d.get("voice"),
            language=d.get("language", "en"),
            engine=d.get("engine"),
        )
        return Response(content=a, media_type=media_type)
    except TTSUnavailable as e:
        return JSONResponse(content={"error": redact_text(str(e))}, status_code=503)
    except Exception as e:
        return JSONResponse(content={"error": redact_text(str(e))}, status_code=500)


def _valid_output_device(device):
    return isinstance(device, str) and re.fullmatch(r"default|system|vb-cable|[0-9]{1,6}", device)


def _valid_language(language):
    return isinstance(language, str) and re.fullmatch(r"[a-zA-Z]{2,8}([-_][a-zA-Z0-9]{2,8}){0,2}", language)


@app.post("/api/tts/send-text", status_code=202)
async def send_typed_speech(d: dict):
    from core.errors import AudioDeviceError
    from core.pipeline import MAX_TYPED_SPEECH_CHARS, TypedSpeechRejected

    text = d.get("text")
    source, target, device = d.get("source_lang"), d.get("target_lang"), d.get("output_device")
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TYPED_SPEECH_CHARS:
        return JSONResponse({"error": "typed_invalid_text"}, status_code=422)
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]", text):
        return JSONResponse({"error": "typed_invalid_text"}, status_code=422)
    if not _valid_language(source) or not _valid_language(target) or target.lower() == "auto" or not _valid_output_device(device):
        return JSONResponse({"error": "typed_route_changed"}, status_code=422)
    try:
        opened_session = await translation_manager.submit_send_text(text.strip(), source, target, device)
    except TypedSpeechRejected as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except AudioDeviceError as exc:
        return JSONResponse({"error": redact_text(str(exc))}, status_code=409)
    if opened_session:
        send_status("send")
    return {"status": "queued"}


@app.post("/api/tts/test-output")
async def test_tts_output(d: dict):
    from core.audio_capture import AudioPlayback
    from core.tts_engine import tts_manager

    device, language = d.get("output_device"), d.get("language")
    if not _valid_output_device(device):
        return JSONResponse({"error": "Select an available playback device."}, status_code=422)
    if not _valid_language(language):
        return JSONResponse({"error": "Select a target language."}, status_code=422)
    if translation_manager.send_output_busy:
        return JSONResponse({"error": "Stop the current voice output session first."}, status_code=409)
    try:
        playback = AudioPlayback(device)
        await asyncio.to_thread(playback.check_device)
        if settings.tts_mute or settings.tts_volume <= 0:
            return JSONResponse({"error": "Voice output is muted."}, status_code=409)
        if settings.live_speech_mode == "gemini_live" and not settings.offline_mode:
            from core.gemini_live_protocol import GEMINI_LIVE_OUTPUT_RATE, build_output_test_tone_pcm

            async def tone_stream():
                yield build_output_test_tone_pcm(GEMINI_LIVE_OUTPUT_RATE)

            if not await playback.play_pcm_async(tone_stream(), GEMINI_LIVE_OUTPUT_RATE):
                return JSONResponse({"error": "Voice output is muted."}, status_code=409)
            return {"status": "ok"}
        engine = settings.tts_engine
        sample = "1, 2, 3."
        if engine == "google":
            if language.lower().replace("_", "-").split("-")[0] == "fr":
                sample = "Bonjour, ceci est un test de sortie audio."
            else:
                engine = "edge"
        audio, _ = await tts_manager.synthesize(sample, language=language, engine=engine)
        if translation_manager.send_output_busy:
            return JSONResponse({"error": "A voice output session has started."}, status_code=409)
        if not await playback.play_async(audio):
            return JSONResponse({"error": "Voice output is muted."}, status_code=409)
        return {"status": "ok"}
    except Exception as exc:
        return JSONResponse({"error": redact_text(str(exc))}, status_code=503)


@app.post("/api/tts/cancel-output")
async def cancel_tts_output():
    pipeline = translation_manager.send_pipeline
    if pipeline and (pipeline._stopping or (pipeline.text_only and pipeline.has_pending_output)):
        await pipeline.cancel_speech(announce=True)
    return {"status": "ok"}


@app.post("/api/receive/playback")
async def set_receive_playback(d: dict):
    from core.errors import AudioDeviceError

    if not isinstance(d, dict) or not isinstance(d.get("enabled"), bool):
        return JSONResponse({"error": "Boolean enabled is required."}, status_code=422)
    output_device = d.get("output_device")
    if output_device is not None and not _valid_output_device(output_device):
        return JSONResponse({"error": "Select an available playback device."}, status_code=422)
    prev_enabled = settings.receive_tts_enabled
    prev_device = settings.receive_tts_output_device
    settings.receive_tts_enabled = d["enabled"]
    if output_device is not None:
        settings.receive_tts_output_device = output_device
    try:
        await translation_manager.set_receive_playback(
            settings.receive_tts_enabled, settings.receive_tts_output_device
        )
    except AudioDeviceError as exc:
        settings.receive_tts_enabled = prev_enabled
        settings.receive_tts_output_device = prev_device
        return JSONResponse({"error": redact_text(str(exc))}, status_code=409)
    except Exception as exc:
        settings.receive_tts_enabled = prev_enabled
        settings.receive_tts_output_device = prev_device
        return JSONResponse({"error": redact_text(str(exc))}, status_code=503)
    save_settings()
    return {
        "status": "ok",
        "enabled": settings.receive_tts_enabled,
        "output_device": settings.receive_tts_output_device,
    }

@app.get("/api/recordings")
def list_recs(limit: int = 50, session_id: str = "", favorites_only: bool = False):
    from core.recorder import audio_recorder
    # Best-effort retention purge (does not fail the list)
    try:
        days = int(getattr(settings, "recordings_retention_days", 0) or 0)
        if days > 0:
            cleanup_recordings({"days": days})
    except Exception as exc:
        logger.warning(f"recordings retention cleanup skipped: {exc}")
    return [{"filename": r.filename, "duration": round(r.duration, 1), "sample_rate": r.sample_rate,
             "display_name": r.display_name,
             "favorite": r.favorite,
             "recording_type": r.recording_type, "created_at": r.created_at.isoformat(),
             "session_id": getattr(r, "session_id", "") or "",
             "size_bytes": r.filepath.stat().st_size if r.filepath.exists() else 0,
             "suspect": bool(
                 (getattr(r, "duration", 0) or 0) <= 0.05
                 or (r.filepath.exists() and r.filepath.stat().st_size < 44)
             )}
            for r in audio_recorder.get_recordings(limit, session_id=session_id or None, favorites_only=favorites_only)]


@app.get("/api/recordings/dir")
def recordings_dir():
    """Absolute path of the recordings folder (for “Open in Explorer”)."""
    from core.recorder import audio_recorder
    path = str(audio_recorder.dir.resolve())
    return {"path": path, "exists": audio_recorder.dir.exists()}


@app.get("/api/recordings/by-session/{session_id}")
def list_recs_for_session(session_id: str):
    from core.recorder import audio_recorder
    rows = audio_recorder.get_for_session(session_id)
    return [{
        "filename": r.filename,
        "display_name": r.display_name,
        "favorite": r.favorite,
        "duration": round(r.duration, 1),
        "sample_rate": r.sample_rate,
        "recording_type": r.recording_type,
        "created_at": r.created_at.isoformat() if r.created_at else "",
        "session_id": getattr(r, "session_id", "") or session_id,
        "size_bytes": r.filepath.stat().st_size if r.filepath and r.filepath.exists() else 0,
        "suspect": bool(
            (getattr(r, "duration", 0) or 0) <= 0.05
            or (r.filepath and r.filepath.exists() and r.filepath.stat().st_size < 44)
        ),
    } for r in rows]


@app.patch("/api/recordings/{fn}")
def rename_rec(fn: str, data: dict):
    from core.recorder import audio_recorder
    name = data.get("display_name")
    if not isinstance(name, str) or len(name) > 120 or (name and not name.isprintable()):
        return JSONResponse(content={"error": "invalid_recording_name"}, status_code=400)
    name = name.strip()
    try:
        audio_recorder.rename_recording(fn, name)
    except FileNotFoundError:
        return JSONResponse(content={"error": "recording_not_found"}, status_code=404)
    except OSError as exc:
        logger.warning("Failed to save recording display name: {}", exc)
        return JSONResponse(content={"error": "recording_rename_failed"}, status_code=500)
    return {"display_name": name}


@app.put("/api/recordings/{fn}/favorite")
def set_rec_favorite(fn: str, data: dict):
    from core.recorder import audio_recorder
    favorite = data.get("favorite")
    if not isinstance(favorite, bool):
        return JSONResponse(content={"error": "invalid_recording_favorite"}, status_code=400)
    try:
        audio_recorder.set_recording_favorite(fn, favorite)
    except FileNotFoundError:
        return JSONResponse(content={"error": "recording_not_found"}, status_code=404)
    except OSError as exc:
        logger.warning("Failed to save recording favorite: {}", exc)
        return JSONResponse(content={"error": "recording_favorite_failed"}, status_code=500)
    return {"favorite": favorite}


@app.delete("/api/recordings/{fn}")
def del_rec(fn: str):
    from core.recorder import audio_recorder
    return {"status": "ok" if audio_recorder.delete_recording(fn) else "error"}


def _browser_friendly_wav_bytes(fp) -> bytes:
    """Re-encode capture WAVs (often 16 kHz mono PCM16) to 48 kHz PCM16 for Chromium <audio>."""
    import io
    import numpy as np
    import soundfile as sf

    data, sr = sf.read(str(fp), dtype="float32", always_2d=True)
    if data.size == 0:
        raise ValueError("empty audio")
    mono = data.mean(axis=1) if data.shape[1] > 1 else data[:, 0]
    target_sr = 48000
    if int(sr) != target_sr and len(mono) > 1:
        n = max(1, int(round(len(mono) * float(target_sr) / float(sr))))
        x_old = np.linspace(0.0, 1.0, num=len(mono), endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=n, endpoint=False)
        mono = np.interp(x_new, x_old, mono).astype(np.float32)
        sr = target_sr
    # peak normalize lightly so very quiet captures are audible
    peak = float(np.max(np.abs(mono))) if mono.size else 0.0
    if peak > 1e-6 and peak < 0.15:
        mono = np.clip(mono * (0.35 / peak), -1.0, 1.0)
    buf = io.BytesIO()
    sf.write(buf, mono, int(sr), format="WAV", subtype="PCM_16")
    return buf.getvalue()


@app.get("/api/recordings/{fn}/download")
def dl_rec(fn: str, browser: int = 0):
    from core.recorder import audio_recorder
    from urllib.parse import unquote
    # Accept both raw and URL-encoded filenames
    name = unquote(fn or "")
    fp = audio_recorder.resolve_path(name) or audio_recorder.resolve_path(fn)
    if not fp or not fp.exists():
        return JSONResponse(content={"error": f"Not found: {name}"}, status_code=404)
    # browser=1 → re-encode for reliable Chromium playback
    if browser:
        try:
            payload = _browser_friendly_wav_bytes(fp)
            return Response(
                content=payload,
                media_type="audio/wav",
                headers={
                    "Content-Disposition": _safe_content_disposition(f"{fp.stem}-play.wav", fallback="play.wav"),
                    "Cache-Control": "no-store",
                    "X-TranscribePro-Browser-Wav": "1",
                },
            )
        except Exception as exc:
            logger.warning(f"browser wav re-encode failed for {fp.name}: {exc}")
            # fall through to original file
    return FileResponse(
        str(fp),
        media_type="audio/wav",
        headers={
            "Content-Disposition": _safe_content_disposition(fp.name, fallback="recording.wav"),
            "Accept-Ranges": "bytes",
            "Cache-Control": "no-store",
            "Content-Type": "audio/wav",
        },
    )


@app.post("/api/recordings/zip")
def zip_recordings(d: dict):
    """Zip selected recordings for batch download."""
    import io
    import zipfile
    from core.recorder import audio_recorder

    names = d.get("filenames") if isinstance(d, dict) else None
    if not isinstance(names, list) or not names:
        return JSONResponse(content={"error": "filenames required"}, status_code=400)
    buf = io.BytesIO()
    added = 0
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for raw in names[:200]:
            name = str(raw or "").strip()
            if not name:
                continue
            fp = audio_recorder.resolve_path(name)
            if not fp or not fp.exists():
                continue
            zf.write(str(fp), arcname=fp.name)
            added += 1
    if added == 0:
        return JSONResponse(content={"error": "No valid files"}, status_code=404)
    from datetime import datetime as _dt
    fname = f"transcribepro-recordings-{_dt.now().strftime('%Y%m%d-%H%M%S')}.zip"
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": _safe_content_disposition(fname, fallback="recordings.zip"),
            "Cache-Control": "no-store",
            "X-TranscribePro-Zip-Count": str(added),
        },
    )


@app.post("/api/recordings/cleanup")
def cleanup_recordings(d: dict = None):
    """Delete recordings older than N days (0 = no-op)."""
    from datetime import datetime, timedelta
    from core.recorder import audio_recorder

    days = 0
    if isinstance(d, dict):
        try:
            days = int(d.get("days") or 0)
        except Exception:
            days = 0
    if days <= 0:
        days = int(getattr(settings, "recordings_retention_days", 0) or 0)
    if days <= 0:
        return {"status": "ok", "deleted": 0, "message": "retention disabled"}
    cutoff = datetime.now() - timedelta(days=days)
    deleted = 0
    for rec in audio_recorder.get_recordings(limit=5000):
        try:
            created = rec.created_at
            if created and created < cutoff:
                if audio_recorder.delete_recording(rec.filename):
                    deleted += 1
        except Exception:
            continue
    return {"status": "ok", "deleted": deleted, "days": days}


@app.get("/api/update/check")
def update_check():
    """Check for a newer Desktop build (GitHub Releases or custom JSON)."""
    from core.update_checker import check_for_update
    return check_for_update()


@app.post("/api/shutdown")
async def shutdown():
    import os
    await translation_manager.stop_all()
    from core.history import history_manager
    from core.stats import stats_manager
    history_manager.flush()
    stats_manager.flush()
    _phrase_store.close_all()
    from core.database import close_all
    close_all()
    asyncio.get_running_loop().call_later(0.5, os._exit, 0)
    return {"status": "shutting_down"}


@app.websocket("/ws/stream")
async def ws_stream(ws: WebSocket):
    origin = ws.headers.get("origin", "")
    origin_ok = origin in ("", "null", "file://", "app://.") or bool(
        re.fullmatch(r"^http://(localhost|127\.0\.0\.1):5175$", origin))
    if not DAEMON_TOKEN or not origin_ok:
        await ws.close(code=1008)
        return
    await ws.accept()
    try:
        auth_raw = await asyncio.wait_for(ws.receive_text(), timeout=5)
        auth_msg = json.loads(auth_raw)
        ws_token = auth_msg.get("token") if isinstance(auth_msg, dict) else None
        if (
            not isinstance(auth_msg, dict)
            or auth_msg.get("type") != "auth"
            or not isinstance(ws_token, str)
            or not secrets.compare_digest(ws_token, DAEMON_TOKEN)
        ):
            await ws.close(code=1008)
            return
    except (asyncio.TimeoutError, WebSocketDisconnect, json.JSONDecodeError, TypeError):
        await ws.close(code=1008)
        return
    mgr.active.add(ws)
    try:
        # The initial status sends happen *before* the receive loop, so a
        # failure here would otherwise leave the WebSocket in mgr.active
        # forever (no disconnect). Wrap them in the same try/finally as the
        # command loop so the bookkeeping is symmetric.
        for direction in ("receive", "send"):
            await ws.send_json({"type": "status", "data": pipeline_status(direction)})
        while True:
            # Wrap the JSON parse so a malformed frame becomes a normal
            # error event instead of a connection drop. Clients sometimes
            # reconnect automatically on close, so a single bad frame would
            # otherwise tear the session down for no good reason.
            try:
                raw = await ws.receive_text()
            except WebSocketDisconnect:
                raise
            try:
                msg = json.loads(raw) if raw else {}
            except json.JSONDecodeError as exc:
                logger.warning(f"WS invalid JSON frame ({exc.msg} at pos {exc.pos})")
                try:
                    await ws.send_json({"type": "error", "data": {
                        "direction": "receive",
                        "code": "bad_json",
                        "message": f"Invalid JSON: {exc.msg}",
                    }})
                except Exception:
                    pass
                continue
            if not isinstance(msg, dict):
                try:
                    await ws.send_json({"type": "error", "data": {
                        "direction": "receive",
                        "code": "bad_json",
                        "message": "Frame is not a JSON object",
                    }})
                except Exception:
                    pass
                continue
            cmd = msg.get("command")
            try:
                if cmd == "start_receive":
                    await translation_manager.start_receive(
                        msg.get("source_lang", "en"),
                        msg.get("target_lang", "zh"),
                        msg.get("device_id"),
                        process_id=msg.get("process_id"),
                        resume_session_id=msg.get("resume_session_id"),
                        receive_tts_enabled=msg.get("receive_tts_enabled"),
                        output_device=msg.get("output_device"),
                    )
                    send_status("receive")
                elif cmd == "stop_receive":
                    await translation_manager.stop_receive()
                    send_status("receive")
                elif cmd == "start_send":
                    await translation_manager.start_send(
                        msg.get("source_lang", "zh"),
                        msg.get("target_lang", "en"),
                        msg.get("device_id"),
                        msg.get("output_device"),
                        msg.get("transcribe_only"),
                        resume_session_id=msg.get("resume_session_id"),
                    )
                    send_status("send")
                elif cmd == "stop_send":
                    await translation_manager.stop_send()
                    send_status("send")
                elif cmd == "toggle_receive":
                    if translation_manager.receive_pipeline:
                        await translation_manager.stop_receive()
                    else:
                        await translation_manager.start_receive(
                            settings.last_receive_source_lang, settings.last_receive_target_lang)
                    send_status("receive")
                elif cmd == "toggle_send":
                    if translation_manager.send_microphone_running:
                        await translation_manager.stop_send()
                    else:
                        await translation_manager.start_send(
                            settings.last_send_source_lang, settings.last_send_target_lang)
                    send_status("send")
                elif cmd == "stop_all":
                    await translation_manager.stop_all()
                    send_status("receive")
                    send_status("send")
                elif cmd == "toggle_all":
                    if translation_manager.receive_pipeline or translation_manager.send_microphone_running:
                        await translation_manager.stop_all()
                    else:
                        await translation_manager.start_receive(
                            settings.last_receive_source_lang, settings.last_receive_target_lang)
                        await translation_manager.start_send(
                            settings.last_send_source_lang, settings.last_send_target_lang)
                    send_status("receive")
                    send_status("send")
                elif cmd == "toggle_live_captions":
                    enabled = settings.asr_live_captions if msg.get("enabled") is None else bool(msg.get("enabled"))
                    for pipe in (translation_manager.receive_pipeline, translation_manager.send_pipeline):
                        if pipe is not None and hasattr(pipe, "set_live_captions"):
                            await pipe.set_live_captions(enabled)
                else:
                    raise ValueError(f"Unknown command: {cmd}")
            except Exception as e:
                logger.error(f"WS command {cmd}: {e}")
                direction = "send" if cmd and ("send" in (cmd or "")) else "receive"
                try:
                    from core.errors import error_payload
                    payload = error_payload(e, direction=direction, context=cmd or "command")
                except Exception:
                    payload = {"direction": direction, "message": redact_text(str(e)), "code": "unknown"}
                await ws.send_json({"type": "error", "data": payload})
                send_status(direction)
    except WebSocketDisconnect:
        pass
    except Exception as e:
        logger.error(f"WS: {e}")
    finally:
        # Single point of cleanup so the WS is always removed from
        # mgr.active, even if the initial status sends above raise.
        mgr.disconnect(ws)


def main():
    import uvicorn
    import sys
    from core.diagnostics import safe_log_format
    logger.remove()
    logger.add(sys.stderr, diagnose=False, format=safe_log_format)
    logger.add(
        LOGS_DIR / "transcribepro-daemon.log",
        rotation="5 MB",
        retention=3,
        encoding="utf-8",
        enqueue=True,
        diagnose=False,
        format=safe_log_format,
    )
    # Loud, unmistakable warning when the daemon is started without a
    # shared secret. The HTTP middleware, the WebSocket origin check, and
    # the CORS allowlist all assume a non-empty DAEMON_TOKEN; when it is
    # empty the daemon accepts requests from any local process and any
    # browser tab (including a malicious page that opens ws://127.0.0.1:
    # <port> with `Origin: null`). The Electron wrapper always sets a
    # 64-char hex token, so this branch only fires for developers running
    # `python -m core.server` directly — and they need to know that the
    # security model has been disabled.
    if not DAEMON_TOKEN:
        logger.warning(
            "TRANSCRIBEPRO_DAEMON_TOKEN is empty; authentication bypass is ACTIVE. "
            "Electron wrapper always sets a token."
        )
        raise RuntimeError(
            "TRANSCRIBEPRO_DAEMON_TOKEN must be configured before starting the daemon"
        )
    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("TRANSCRIBEPRO_DAEMON_PORT", "18321")))

if __name__ == "__main__":
    main()
