"""Shared local-model fetch helper.

Single responsibility: make sure ONNX model artifacts exist under MODELS_DIR,
downloading them atomically when missing. Two shapes are supported:
- ensure_onnx_model: single .onnx file
- ensure_archive:     a .tar.bz2 bundle that must be extracted (multi-file
                      models such as sherpa-onnx TTS voice packs)
"""
import shutil
import socket
import sys
import tarfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

from config import MODELS_DIR
from loguru import logger

_FETCH_LOCKS_GUARD = threading.Lock()
_FETCH_LOCKS: dict[str, threading.Lock] = {}


def _lock_for(key: str) -> threading.Lock:
    with _FETCH_LOCKS_GUARD:
        lock = _FETCH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _FETCH_LOCKS[key] = lock
        return lock

# Path-traversal guard for tarfile.extractall. Python 3.12+ accepts the
# `filter='data'` kwarg and refuses members with absolute paths or `..`
# segments. On older Python we fall back to a manual pre-check that rejects
# the same dangerous members before any extraction happens.
_TARFILE_FILTER_SUPPORTED = sys.version_info >= (3, 12)

# Network timeouts for the model downloads. 30 s to establish the TCP
# connection / TLS handshake; 60 s between subsequent reads. These caps
# prevent a stalled mirror from pinning the daemon (and the whole app
# startup) for minutes on a flaky network.
_DOWNLOAD_TIMEOUT = (30, 60)


def _download_with_timeout(url: str, dest: str) -> None:
    """Stream ``url`` to ``dest`` over HTTPS with explicit per-socket timeouts.

    ``urllib.request.urlretrieve`` has no timeout parameter and a stalled
    server can pin the whole daemon for minutes; we pass an explicit timeout
    directly to ``urlopen`` (without mutating global socket defaults) and
    verify the final post-redirect URL remains HTTPS.
    """
    if not isinstance(url, str) or not url.startswith("https://"):
        raise ValueError(f"Unsupported model download URL scheme: {str(url)[:32]!r}")
    try:
        with urllib.request.urlopen(url, timeout=_DOWNLOAD_TIMEOUT[0]) as resp:
            final_url = resp.geturl() if hasattr(resp, "geturl") else url
            if isinstance(final_url, str) and not final_url.startswith("https://"):
                raise ValueError(f"Refusing non-HTTPS redirect target: {final_url[:32]!r}")
            with open(dest, "wb") as out:
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
    except (socket.timeout, TimeoutError) as exc:
        raise RuntimeError(
            f"download timed out after {_DOWNLOAD_TIMEOUT[0]}/{_DOWNLOAD_TIMEOUT[1]}s"
        ) from exc
    except urllib.error.URLError as exc:
        # URLError wraps a socket.timeout in some Python versions; convert
        # to the same RuntimeError so the caller's except clause catches
        # both transparently.
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            raise RuntimeError(
                f"download timed out: {exc.reason}"
            ) from exc
        raise


def _safe_extract(tf: tarfile.TarFile, dest: Path) -> None:
    """Extract `tf` into `dest`, refusing any member that tries to escape.

    Model bundles contain files and directories only. Reject links and
    special files before extraction on every supported Python version.
    """
    dest_resolved = dest.resolve()
    for member in tf.getmembers():
        if (not member.name or member.name.startswith("/") or "\\" in member.name
                or ":" in member.name or not (member.isfile() or member.isdir())):
            raise RuntimeError(f"Refusing unsafe tar member: {member.name!r}")
        member_path = (dest / member.name).resolve()
        try:
            member_path.relative_to(dest_resolved)
        except ValueError:
            raise RuntimeError(f"Refusing path-traversal tar member: {member.name!r}") from None
    if _TARFILE_FILTER_SUPPORTED:
        tf.extractall(dest, filter="data")
    else:
        tf.extractall(dest)


def ensure_onnx_model(filename: str, url: str, *, subdir: str = "",
                      min_bytes: int = 1_000_000, label: str = "") -> Path:
    """Return a ready-to-use model path, downloading it if necessary.

    - filename is resolved against MODELS_DIR (optionally under subdir)
    - existing files larger than min_bytes are reused as-is
    - downloads go through a .partial temp file and are renamed atomically
    """
    dest_dir = Path(MODELS_DIR) / subdir if subdir else Path(MODELS_DIR)
    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / filename
    if path.is_file() and path.stat().st_size >= min_bytes:
        return path

    tmp = path.with_suffix(path.suffix + ".partial")
    logger.info(f"Downloading {label or filename} ...")
    try:
        _download_with_timeout(url, str(tmp))
        if not tmp.is_file() or tmp.stat().st_size < min_bytes:
            raise RuntimeError("downloaded file is missing or too small")
        tmp.replace(path)
        logger.info(f"Model ready: {path}")
        return path
    except Exception as exc:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise RuntimeError(f"Failed to download {label or filename}: {exc}") from exc


def _archive_bundle_intact(root: Path) -> bool:
    """True only if .complete exists AND at least one real model payload file survived."""
    if not (root / ".complete").is_file():
        return False
    try:
        return any(
            p.is_file() and p.name != ".complete" and p.stat().st_size > 0
            for p in root.rglob("*")
        )
    except OSError:
        return False


def ensure_archive(url: str, *, subdir: str = "", min_bytes: int = 1_000_000,
                   label: str = "") -> Path:
    """Download a .tar.bz2 model bundle once and extract it under MODELS_DIR.

    Returns the extracted root directory. A `.complete` marker makes the
    operation idempotent; crashed installs are wiped before retry.
    """
    archive_name = url.rsplit("/", 1)[-1]
    stem = archive_name[:-8] if archive_name.endswith(".tar.bz2") else archive_name
    base_dir = Path(MODELS_DIR) / subdir if subdir else Path(MODELS_DIR)
    root = base_dir / stem
    if _archive_bundle_intact(root):
        return root

    with _lock_for(str(root.resolve())):
        if _archive_bundle_intact(root):
            return root
        base_dir.mkdir(parents=True, exist_ok=True)
        tmp_arch = base_dir / (stem + ".partial.tar.bz2")
        tmp_root = base_dir / (stem + ".partial")
        logger.info(f"Downloading {label or archive_name} ...")
        try:
            _download_with_timeout(url, str(tmp_arch))
            if not tmp_arch.is_file() or tmp_arch.stat().st_size < min_bytes:
                raise RuntimeError("downloaded archive is missing or too small")
            shutil.rmtree(tmp_root, ignore_errors=True)
            tmp_root.mkdir(parents=True)
            with tarfile.open(tmp_arch, "r:bz2") as tf:
                _safe_extract(tf, tmp_root)
            inner = tmp_root / stem
            extracted = inner if inner.is_dir() else tmp_root
            shutil.rmtree(root, ignore_errors=True)  # clear crashed leftovers
            # Windows Defender / Search Indexer can briefly lock a freshly extracted folder.
            for attempt in range(5):
                try:
                    extracted.rename(root)
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.15 * (attempt + 1))
            (root / ".complete").write_text("ok", encoding="utf-8")
            logger.info(f"Model bundle ready: {root}")
            return root
        except Exception as exc:
            raise RuntimeError(f"Failed to download {label or archive_name}: {exc}") from exc
        finally:
            for leftover in (tmp_arch,):
                try:
                    leftover.unlink(missing_ok=True)
                except OSError:
                    pass
            shutil.rmtree(tmp_root, ignore_errors=True)
