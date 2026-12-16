"""Hardware tier detection and in-app Ollama model pull management for Private Mode."""
from __future__ import annotations

import asyncio
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import psutil
from loguru import logger

from config import MODELS_DIR, settings
from core.diagnostics import redact_text
from core.provider_http import provider_url

_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,120}$")

# Curated, publicly trusted open-weight models ordered by VRAM/RAM footprint.
CURATED_LOCAL_MODELS: List[Dict[str, Any]] = [
    {
        "id": "gemma2:2b",
        "label": "Gemma 2 2B (Google · ~1.6 GB)",
        "size_gb": 1.6,
        "min_tier": "light",
        "note": "Fastest on 4 GB VRAM or CPU-only laptops",
    },
    {
        "id": "llama3.2:3b",
        "label": "Llama 3.2 3B (Meta · ~2.0 GB)",
        "size_gb": 2.0,
        "min_tier": "light",
        "note": "Balanced light model for 4 GB VRAM",
    },
    {
        "id": "gemma3:4b",
        "label": "Gemma 3 4B (Google · ~3.3 GB)",
        "size_gb": 3.3,
        "min_tier": "standard",
        "note": "Recommended for 6-8 GB VRAM: fast (<0.2s) with VRAM headroom for calls",
    },
    {
        "id": "llama3.1:8b",
        "label": "Llama 3.1 8B (Meta · ~4.9 GB)",
        "size_gb": 4.9,
        "min_tier": "high",
        "note": "High accuracy for 8-12 GB+ VRAM",
    },
    {
        "id": "gemma2:9b",
        "label": "Gemma 2 9B (Google · ~5.4 GB)",
        "size_gb": 5.4,
        "min_tier": "high",
        "note": "Top translation fluency for 12 GB+ VRAM (tight fit on 8 GB laptops)",
    },
]

_TIER_ORDER = {"blocked": 0, "light": 1, "standard": 2, "high": 3}


def _detect_gpu_sync() -> tuple[str, float, bool]:
    """Return (gpu_name, vram_gb, is_dedicated). Never raises."""
    if sys.platform == "darwin" and platform.machine().lower() in ("arm64", "aarch64"):
        ram_gb = round(psutil.virtual_memory().total / (1024 ** 3), 1)
        return ("Apple Silicon Unified GPU", ram_gb, True)

    # 1) NVIDIA SMI gives exact VRAM in MiB for all GeForce / Quadro / RTX GPUs.
    try:
        completed = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if completed.returncode == 0 and completed.stdout.strip():
            best_name, best_mib = "", 0.0
            for line in completed.stdout.strip().splitlines():
                parts = [p.strip() for p in line.split(",")]
                if len(parts) >= 2:
                    try:
                        mib = float(parts[1])
                    except ValueError:
                        continue
                    if mib > best_mib:
                        best_name, best_mib = parts[0], mib
            if best_mib > 0:
                return (best_name, round(best_mib / 1024.0, 1), True)
    except Exception:
        pass

    # 2) Windows fallback via WMI/CIM for AMD/Intel GPUs (note: AdapterRAM is uint32, caps at ~4 GB).
    if os.name == "nt":
        try:
            completed = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "Get-CimInstance Win32_VideoController | Select-Object Name,AdapterRAM | ConvertTo-Json -Compress",
                ],
                capture_output=True,
                text=True,
                timeout=4,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if completed.returncode == 0 and completed.stdout.strip():
                raw = json.loads(completed.stdout.strip())
                items = raw if isinstance(raw, list) else [raw]
                best_name, best_gb, dedicated = "", 0.0, False
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    name = str(item.get("Name") or "").strip()
                    ram_bytes = float(item.get("AdapterRAM") or 0)
                    gb = round(ram_bytes / (1024 ** 3), 1) if ram_bytes > 0 else 0.0
                    is_discrete = any(k in name.lower() for k in ("nvidia", "geforce", "rtx", "gtx", "radeon rx", "radeon pro", "arc "))
                    if is_discrete and (not dedicated or gb > best_gb):
                        best_name, best_gb, dedicated = name, gb, True
                    elif not dedicated and gb >= best_gb and name:
                        best_name, best_gb = name, gb
                if best_name:
                    return (best_name, best_gb if dedicated else 0.0, dedicated)
        except Exception:
            pass

    return ("", 0.0, False)


def classify_hardware(
    *,
    ram_gb: float,
    disk_free_gb: float,
    vram_gb: float,
    gpu_name: str = "",
    has_dedicated_gpu: bool = False,
) -> Dict[str, Any]:
    """Classify local hardware into blocked / light / standard / high tiers."""
    reasons: List[str] = []
    if ram_gb < 7.5:
        reasons.append(f"RAM {ram_gb:.1f} GB (< 8 GB required)")
    if disk_free_gb < 10.0:
        reasons.append(f"Free disk {disk_free_gb:.1f} GB (< 10 GB required)")

    if reasons:
        return {
            "tier": "blocked",
            "can_run_local": False,
            "block_reasons": reasons,
            "ram_gb": round(ram_gb, 1),
            "disk_free_gb": round(disk_free_gb, 1),
            "vram_gb": round(vram_gb, 1),
            "gpu_name": gpu_name,
            "has_dedicated_gpu": has_dedicated_gpu,
            "recommended_ollama_model": "",
            "recommended_asr_model": "",
            "allowed_models": [],
        }

    if has_dedicated_gpu and vram_gb >= 11.5 and ram_gb >= 15.0:
        tier = "high"
        rec_ollama = "gemma2:9b"
        rec_asr = "medium"
    elif has_dedicated_gpu and vram_gb >= 7.5 and ram_gb >= 15.0:
        # 8 GB laptops share ~1.5-2.5 GB VRAM with Windows/Teams/browser; gemma3:4b
        # (~3.3 GB) stays 100% on GPU for real-time speech latency while high-tier
        # models (llama3.1:8b / gemma2:9b) remain selectable manually.
        tier = "high"
        rec_ollama = "gemma3:4b"
        rec_asr = "small"
    elif has_dedicated_gpu and vram_gb >= 5.5:
        tier = "standard"
        rec_ollama = "gemma3:4b"
        rec_asr = "small"
    else:
        tier = "light"
        rec_ollama = "gemma2:2b"
        rec_asr = "small"

    tier_rank = _TIER_ORDER[tier]
    allowed = [
        dict(model)
        for model in CURATED_LOCAL_MODELS
        if _TIER_ORDER[model["min_tier"]] <= tier_rank
    ]

    return {
        "tier": tier,
        "can_run_local": True,
        "block_reasons": [],
        "ram_gb": round(ram_gb, 1),
        "disk_free_gb": round(disk_free_gb, 1),
        "vram_gb": round(vram_gb, 1),
        "gpu_name": gpu_name,
        "has_dedicated_gpu": has_dedicated_gpu,
        "recommended_ollama_model": rec_ollama,
        "recommended_asr_model": rec_asr,
        "allowed_models": allowed,
    }


_CACHED_GPU: Optional[tuple[str, float, bool]] = None


def probe_hardware(models_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Detect RAM, disk space, and GPU VRAM for Private Mode readiness."""
    global _CACHED_GPU
    target = Path(models_dir or MODELS_DIR)
    try:
        target.mkdir(parents=True, exist_ok=True)
        disk_free_gb = shutil.disk_usage(target).free / (1024 ** 3)
    except OSError:
        disk_free_gb = 0.0
    ram_gb = psutil.virtual_memory().total / (1024 ** 3)
    if _CACHED_GPU is None:
        _CACHED_GPU = _detect_gpu_sync()
    gpu_name, vram_gb, has_dedicated = _CACHED_GPU
    return classify_hardware(
        ram_gb=ram_gb,
        disk_free_gb=disk_free_gb,
        vram_gb=vram_gb,
        gpu_name=gpu_name,
        has_dedicated_gpu=has_dedicated,
    )


async def fetch_ollama_tags(base_url: Optional[str] = None) -> Dict[str, Any]:
    """Query local Ollama /api/tags and return running state + installed model names."""
    raw_base = (base_url or settings.ollama_base_url or "http://localhost:11434").strip().rstrip("/")
    try:
        safe_base = provider_url(raw_base).rstrip("/")
    except ValueError as exc:
        return {"running": False, "models": [], "error": str(exc)}

    try:
        async with httpx.AsyncClient(
            timeout=3.0, trust_env=safe_base.startswith("https://"), follow_redirects=False
        ) as client:
            resp = await client.get(f"{safe_base}/api/tags")
            resp.raise_for_status()
            payload = resp.json()
            raw_models = payload.get("models") if isinstance(payload, dict) else []
            names = [
                str(m.get("name") or "").strip()
                for m in (raw_models or [])
                if isinstance(m, dict) and str(m.get("name") or "").strip()
            ]
            return {"running": True, "models": names, "error": ""}
    except Exception as exc:
        return {"running": False, "models": [], "error": redact_text(str(exc))[:300]}


def find_cached_asr_models(models_dir: Optional[Path] = None) -> List[str]:
    """Return faster-whisper model sizes already completely cached on disk."""
    root = Path(models_dir or MODELS_DIR)
    if not root.is_dir():
        return []
    found: List[str] = []
    prefix = "models--Systran--faster-whisper-"
    try:
        for entry in sorted(root.iterdir()):
            if not entry.is_dir() or not entry.name.startswith(prefix):
                continue
            size_name = entry.name[len(prefix):].strip().lower()
            if not size_name:
                continue
            snapshots = entry / "snapshots"
            if snapshots.is_dir() and any(
                p.is_file() and p.stat().st_size >= 20_000_000
                for p in snapshots.rglob("model.bin")
            ):
                found.append(size_name)
    except OSError:
        return []
    return found


def is_ollama_model_installed(requested: str, installed: List[str]) -> bool:
    """Match 'gemma2:2b' or bare 'llama3.1' against Ollama's tag list ('llama3.1:latest')."""
    want = str(requested or "").strip().lower()
    if not want:
        return False
    normalized = {m.strip().lower() for m in installed if m}
    if want in normalized:
        return True
    if ":" not in want and f"{want}:latest" in normalized:
        return True
    return False


class OllamaPullManager:
    """In-process manager streaming `POST /api/pull` progress to the desktop UI."""

    def __init__(self) -> None:
        self._task: Optional[asyncio.Task] = None
        self._state: Dict[str, Any] = {
            "active": False,
            "model": "",
            "status": "idle",
            "completed": 0,
            "total": 0,
            "percent": 0,
            "done": False,
            "error": "",
        }

    def status(self) -> Dict[str, Any]:
        return dict(self._state)

    def start(self, model: str, base_url: Optional[str] = None) -> Dict[str, Any]:
        clean = str(model or "").strip()
        if not clean or not _MODEL_NAME_RE.fullmatch(clean):
            raise ValueError("Invalid Ollama model name.")
        raw_base = (base_url or settings.ollama_base_url or "http://localhost:11434").strip().rstrip("/")
        safe_base = provider_url(raw_base).rstrip("/")

        if self._task is not None and not self._task.done():
            if self._state.get("model") == clean:
                return self.status()
            raise RuntimeError(f"Another download is already running ({self._state.get('model')}).")

        self._state = {
            "active": True,
            "model": clean,
            "status": "starting",
            "completed": 0,
            "total": 0,
            "percent": 0,
            "done": False,
            "error": "",
        }
        loop = asyncio.get_running_loop()
        self._task = loop.create_task(self._run_pull(clean, safe_base))
        return self.status()

    async def _run_pull(self, model: str, safe_base: str) -> None:
        try:
            timeout = httpx.Timeout(connect=10.0, read=120.0, write=10.0, pool=10.0)
            async with httpx.AsyncClient(
                timeout=timeout, trust_env=safe_base.startswith("https://"), follow_redirects=False
            ) as client:
                async with client.stream(
                    "POST",
                    f"{safe_base}/api/pull",
                    json={"name": model, "stream": True},
                ) as resp:
                    if resp.status_code >= 400:
                        body = (await resp.aread()).decode("utf-8", errors="replace")
                        raise RuntimeError(f"Ollama pull HTTP {resp.status_code}: {body[:200]}")
                    async for line in resp.aiter_lines():
                        if not line.strip():
                            continue
                        try:
                            event = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(event, dict):
                            continue
                        if event.get("error"):
                            raise RuntimeError(str(event["error"]))
                        st = str(event.get("status") or self._state["status"])
                        total = int(event.get("total") or 0)
                        completed = int(event.get("completed") or 0)
                        if total > 0:
                            pct = max(0, min(100, int(round(completed * 100 / total))))
                            self._state.update(status=st, completed=completed, total=total, percent=pct)
                        else:
                            self._state["status"] = st
                        if st.lower() == "success":
                            self._state.update(percent=100, done=True)
            self._state.update(active=False, done=True, percent=100, status="ready", error="")
            logger.info(f"Ollama model pulled successfully: {model}")
        except asyncio.CancelledError:
            self._state.update(active=False, status="cancelled", error="Download cancelled.")
            raise
        except Exception as exc:
            err = redact_text(str(exc))[:300]
            logger.warning(f"Ollama pull failed for {model}: {err}")
            self._state.update(active=False, done=False, status="error", error=err)


ollama_pull_manager = OllamaPullManager()
