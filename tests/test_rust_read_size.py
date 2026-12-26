"""Rust 桥接输出读取大小回归测试（不依赖已构建的 smart3w-rs 二进制）。

用临时伪装的可执行文件模拟 sidecar 输出，验证 _invoke 只按实际输出大小读取，
同时保留配置上限、超限拒绝、UTF-8 宽容解码、失败语义与临时文件清理。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import smart3w_rust  # noqa: E402

_JSON_PREFIX = b'{"ok": true, "markdown": "'
_JSON_SUFFIX = b'"}'

_FAKE_BACKEND = r"""
import os
import sys

sys.stdin.buffer.read()
mode = os.environ.get("FAKE_RUST_MODE", "json")
if mode == "nonzero":
    sys.stderr.write("boom")
    raise SystemExit(3)
if mode == "not_json":
    payload = b"not json"
elif mode == "invalid_utf8":
    payload = b'{"ok": true, "markdown": "a\xffb"}'
else:
    target = int(os.environ["FAKE_RUST_OUTPUT_BYTES"])
    prefix = b'{"ok": true, "markdown": "'
    suffix = b'"}'
    payload = prefix + b"x" * (target - len(prefix) - len(suffix)) + suffix
sys.stdout.buffer.write(payload)
sys.stdout.buffer.flush()
"""


class _TrackingFile:
    """转发到真实临时文件并记录每次 read 请求的字节数。"""

    def __init__(self, inner):
        self._inner = inner
        self.read_requests: list[int] = []
        self.closed = False

    def read(self, n=-1):
        self.read_requests.append(n)
        return self._inner.read(n)

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def __enter__(self):
        self._inner.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.closed = True
        return self._inner.__exit__(exc_type, exc, tb)


def _install_fake_backend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "fake_smart3w_rs.py"
    script.write_text(_FAKE_BACKEND, encoding="utf-8")
    if os.name == "nt":
        exe = tmp_path / "smart3w-rs.cmd"
        exe.write_text(f'@echo off\r\n"{sys.executable}" "{script}"\r\n', encoding="utf-8")
    else:
        exe = tmp_path / "smart3w-rs"
        exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}"\n', encoding="utf-8")
        exe.chmod(0o755)
    monkeypatch.setattr(smart3w_rust, "binary_path", lambda: str(exe))


def _track_temporary_files(monkeypatch: pytest.MonkeyPatch) -> list[_TrackingFile]:
    opened: list[_TrackingFile] = []
    real_temporary_file = smart3w_rust.tempfile.TemporaryFile

    def factory(*args, **kwargs):
        wrapped = _TrackingFile(real_temporary_file(*args, **kwargs))
        opened.append(wrapped)
        return wrapped

    monkeypatch.setattr(smart3w_rust.tempfile, "TemporaryFile", factory)
    return opened


def _markdown_body_size(output_bytes: int) -> int:
    return output_bytes - len(_JSON_PREFIX) - len(_JSON_SUFFIX)


def test_small_output_reads_only_actual_size(tmp_path, monkeypatch):
    _install_fake_backend(tmp_path, monkeypatch)
    monkeypatch.delenv("SMART3W_MAX_DOCUMENT_BYTES", raising=False)
    output_bytes = 256
    monkeypatch.setenv("FAKE_RUST_OUTPUT_BYTES", str(output_bytes))
    opened = _track_temporary_files(monkeypatch)

    result = smart3w_rust._invoke("doctor", b"")

    assert result is not None
    assert result["ok"] is True
    assert result["markdown"] == "x" * _markdown_body_size(output_bytes)
    assert opened and opened[0].closed is True
    requests = opened[0].read_requests
    assert requests
    # 默认上限是 64MiB；小输出的读取请求绝不能按 limit + 1 申请 64MiB。
    assert max(requests) <= output_bytes
    assert sum(n for n in requests if n > 0) <= output_bytes + 1


@pytest.mark.parametrize(
    ("limit_delta", "accepted"),
    [(0, True), (1, False)],
    ids=["exact-limit", "limit-plus-one"],
)
def test_output_size_limit_boundary(tmp_path, monkeypatch, limit_delta, accepted):
    _install_fake_backend(tmp_path, monkeypatch)
    limit = 1024 * 1024
    output_bytes = limit + limit_delta
    monkeypatch.setenv("SMART3W_MAX_DOCUMENT_BYTES", str(limit))
    monkeypatch.setenv("FAKE_RUST_OUTPUT_BYTES", str(output_bytes))

    result = smart3w_rust._invoke("doctor", b"")

    if accepted:
        assert result is not None
        assert result["ok"] is True
        assert result["markdown"] == "x" * _markdown_body_size(output_bytes)
    else:
        assert result is None


def test_large_output_read_without_limit_sized_buffer(tmp_path, monkeypatch):
    _install_fake_backend(tmp_path, monkeypatch)
    monkeypatch.delenv("SMART3W_MAX_DOCUMENT_BYTES", raising=False)
    output_bytes = 4 * 1024 * 1024
    monkeypatch.setenv("FAKE_RUST_OUTPUT_BYTES", str(output_bytes))
    opened = _track_temporary_files(monkeypatch)

    result = smart3w_rust._invoke("doctor", b"")

    assert result is not None and result["ok"] is True
    assert result["markdown"] == "x" * _markdown_body_size(output_bytes)
    assert opened and opened[0].closed is True
    requests = opened[0].read_requests
    assert requests
    # 只按实际 4MiB 输出申请缓冲区，而不是默认上限 64MiB+1。
    assert max(requests) <= output_bytes
    assert sum(n for n in requests if n > 0) <= output_bytes + 1


def test_invalid_utf8_is_replaced_not_rejected(tmp_path, monkeypatch):
    _install_fake_backend(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_RUST_MODE", "invalid_utf8")

    result = smart3w_rust._invoke("doctor", b"")

    assert result is not None
    assert result["ok"] is True
    assert result["markdown"] == "a�b"


@pytest.mark.parametrize("mode", ["nonzero", "not_json"])
def test_subprocess_and_parse_failures_return_none_and_close_temp(tmp_path, monkeypatch, mode):
    _install_fake_backend(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_RUST_MODE", mode)
    opened = _track_temporary_files(monkeypatch)

    assert smart3w_rust._invoke("doctor", b"") is None
    assert opened and opened[0].closed is True


def test_missing_executable_returns_none_and_closes_temp(tmp_path, monkeypatch):
    monkeypatch.setattr(smart3w_rust, "binary_path", lambda: str(tmp_path / "missing-smart3w-rs.exe"))
    opened = _track_temporary_files(monkeypatch)

    assert smart3w_rust._invoke("doctor", b"") is None
    assert opened and opened[0].closed is True
