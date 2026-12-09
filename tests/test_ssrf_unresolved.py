"""DNS 解析失败默认拒绝（P1-6）。"""

import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from smart3w_fetch_utils import ssrf_blocked  # noqa: E402

PROXY_KEYS = (
    "SMART3W_PROXY_URL",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "NO_PROXY",
    "no_proxy",
    "SMART3W_TRUST_PROXY_DNS",
    "SMART3W_ALLOW_PRIVATE_IPS",
)


def _clean_env(monkeypatch):
    for name in PROXY_KEYS:
        monkeypatch.delenv(name, raising=False)


def test_unresolved_hostname_fails_closed(monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [])
    error = ssrf_blocked("https://unresolved.example.com/")
    assert error is not None
    assert "拒绝放行" in error


def test_allow_unresolved_opt_in(monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.setenv("SMART3W_ALLOW_UNRESOLVED", "1")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [])
    assert ssrf_blocked("https://unresolved.example.com/") is None
