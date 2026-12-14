"""Unit tests for model_fetch._safe_extract (path-traversal guard)."""
from __future__ import annotations

import bz2
import io
import tarfile
import tempfile
from pathlib import Path

import pytest


def _make_tar(entries: list[tuple[str, bytes]]) -> Path:
    """Build a .tar.bz2 with the given (name, content) entries."""
    tmp = Path(tempfile.mkdtemp())
    tar_path = tmp / "x.tar.bz2"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, content in entries:
            info = tarfile.TarInfo(name=name)
            info.size = len(content)
            tf.addfile(info, io.BytesIO(content))
    tar_path.write_bytes(bz2.compress(buf.getvalue()))
    return tar_path


def _import():
    # Avoid importing core.config at module load (it has side effects on cwd).
    import types, sys
    fake_log = types.ModuleType("loguru")
    fake_log.logger = type(
        "L",
        (),
        {"info": staticmethod(lambda *a, **k: None),
         "warning": staticmethod(lambda *a, **k: None)},
    )()
    sys.modules.setdefault("loguru", fake_log)
    return __import__("core.model_fetch", fromlist=["_safe_extract"])


def test_safe_extract_blocks_relative_escape(monkeypatch, tmp_path):
    monkeypatch.setenv("TRANSCRIBEPRO_DATA_DIR", str(tmp_path))
    mf = _import()
    tar = _make_tar([
        ("good.txt", b"hello"),
        ("../../escape.txt", b"pwned"),
    ])
    dest = tmp_path / "dest"
    dest.mkdir()
    with tarfile.open(str(tar), "r:bz2") as tf:
        with pytest.raises(Exception):
            mf._safe_extract(tf, dest)
    # Critical assertion: nothing escaped outside `dest`.
    assert not (tmp_path / "escape.txt").exists()


def test_safe_extract_blocks_absolute_path(monkeypatch, tmp_path):
    """Absolute paths must NOT escape the destination. Python 3.12+ `data`
    filter strips leading `/` and treats the entry as relative; our fallback
    on older Python must also not let the file land outside `dest`."""
    monkeypatch.setenv("TRANSCRIBEPRO_DATA_DIR", str(tmp_path))
    mf = _import()
    tar = _make_tar([("/etc/passwd", b"should not land")])
    dest = tmp_path / "dest"
    dest.mkdir()
    leaked = False
    try:
        with tarfile.open(str(tar), "r:bz2") as tf:
            mf._safe_extract(tf, dest)
    except Exception:
        pass
    # Either extraction is rejected, OR the file lands inside dest (safe).
    # Either way, it must NOT be created at tmp_path / "etc" (outside dest).
    if (tmp_path / "etc" / "passwd").exists():
        # this is the safe outcome (file is contained inside dest)
        assert (dest / "etc" / "passwd").exists()
    # No file should ever land at a sibling of dest.
    siblings = [p for p in tmp_path.iterdir() if p.is_dir() and p != dest and (p / "passwd").exists()]
    assert not siblings, f"file escaped to: {siblings}"
def test_safe_extract_allows_clean_archives(monkeypatch, tmp_path):
    monkeypatch.setenv("TRANSCRIBEPRO_DATA_DIR", str(tmp_path))
    mf = _import()
    tar = _make_tar([("subdir/a.txt", b"A"), ("subdir/b.txt", b"B")])
    dest = tmp_path / "dest"
    dest.mkdir()
    with tarfile.open(str(tar), "r:bz2") as tf:
        mf._safe_extract(tf, dest)
    assert (dest / "subdir" / "a.txt").read_bytes() == b"A"
    assert (dest / "subdir" / "b.txt").read_bytes() == b"B"


@pytest.mark.parametrize("bad_url", [
    "http://example.com/model.onnx",
    "file:///etc/passwd",
    "ftp://example.com/model.onnx",
    "javascript:alert(1)",
])
def test_download_with_timeout_rejects_non_https_schemes(monkeypatch, tmp_path, bad_url):
    monkeypatch.setenv("TRANSCRIBEPRO_DATA_DIR", str(tmp_path))
    mf = _import()
    with pytest.raises(ValueError, match="Unsupported model download URL scheme"):
        mf._download_with_timeout(bad_url, str(tmp_path / "out.bin"))
