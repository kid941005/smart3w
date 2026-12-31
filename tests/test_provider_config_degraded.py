"""P2-11：持久化 provider 配置损坏时显式降级，搜索不静默使用空配置或缓存降级结果。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mcp_server  # noqa: E402
import smart3w_core as core  # noqa: E402
import smart3w_mcp_tools.search as search_mod  # noqa: E402
import smart3w_provider_config as cfg  # noqa: E402
from smart3w_fetch_utils import TTLCache  # noqa: E402


def _row() -> dict:
    return {
        "title": "Asynchronous Rust runtime tutorial",
        "url": "https://example.com/rust",
        "snippet": "Explore concurrent tasks with practical code samples",
        "provider": "exa",
        "provider_rank": 0,
        "engines": ["exa"],
    }


def _isolate_config(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "provider_config.json"
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(path))
    for name in (
        "SMART3W_SEARCH_PROVIDER",
        "SMART3W_SEARCH_FALLBACKS",
        "SMART3W_SEARCH_FREE_PROVIDERS",
        "SEARXNG_INSTANCE",
    ):
        monkeypatch.delenv(name, raising=False)
    return path


def test_oversized_config_degrades_with_explicit_error(tmp_path, monkeypatch):
    path = _isolate_config(tmp_path, monkeypatch)
    payload = b" " * (cfg.MAX_CONFIG_FILE_BYTES + 1)
    path.write_bytes(payload)
    degraded = cfg.load_provider_config(strict=False)
    assert degraded["degraded"] is True
    assert "超过大小上限" in degraded["config_error"]
    assert degraded["keys"] == {} and degraded["runtime"] == {}
    assert path.read_bytes() == payload


def test_unreadable_config_degrades_with_explicit_error(tmp_path, monkeypatch):
    path = _isolate_config(tmp_path, monkeypatch)
    path.mkdir()
    degraded = cfg.load_provider_config(strict=False)
    assert degraded["degraded"] is True
    assert "无法读取" in degraded["config_error"]
    assert degraded["keys"] == {}


def test_degraded_config_changes_routing_signature(tmp_path, monkeypatch):
    path = _isolate_config(tmp_path, monkeypatch)
    healthy = cfg.search_routing_signature("priority")
    path.write_text("{broken", encoding="utf-8")
    degraded = cfg.search_routing_signature("priority")
    assert degraded != healthy
    assert "provider_config_degraded" not in healthy


def test_search_exposes_degraded_config_in_result_meta(tmp_path, monkeypatch):
    path = _isolate_config(tmp_path, monkeypatch)
    path.write_text("{broken", encoding="utf-8")
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["exa"], []))
    monkeypatch.setattr(core, "search_external", lambda name, *args, **kwargs: [_row()])
    out = core.search_web("rust async runtime", count=5, provider="priority")
    assert out["success"] is True
    assert out["config_degraded"] is True
    assert "JSON" in out["config_error"]
    meta = out["resultMeta"]
    assert meta["degraded"] is True
    assert meta["quality"]["level"] == "medium"
    assert "provider_config_degraded" in meta["quality"]["reasons"]
    assert "provider_config_degraded" in meta["uncertainty"]["reasons"]


def test_degraded_config_search_result_is_not_cached(tmp_path, monkeypatch):
    path = _isolate_config(tmp_path, monkeypatch)
    path.write_text("{broken", encoding="utf-8")
    monkeypatch.setattr(mcp_server, "SEARCH_CACHE", TTLCache(ttl=300, max_size=64))
    with search_mod._SEARCH_FLIGHT_LOCK:
        search_mod._SEARCH_FLIGHTS.clear()
    calls: list[str] = []

    def fake_search(query, *args, **kwargs):
        calls.append(query)
        return {
            "success": True,
            "query": query,
            "results": [_row()],
            "result_count": 1,
            "config_degraded": True,
            "config_error": "provider 配置文件不是合法 JSON",
        }

    monkeypatch.setattr(mcp_server, "search_web", fake_search)
    try:
        first = mcp_server.smart3w_search("p2-11-degraded-cache", 3, response_mode="full")
        second = mcp_server.smart3w_search("p2-11-degraded-cache", 3, response_mode="full")
        assert first["success"] is True and first["config_degraded"] is True
        assert second.get("cached") is not True
        assert calls == ["p2-11-degraded-cache", "p2-11-degraded-cache"]
        assert mcp_server.SEARCH_CACHE.get("p2-11-degraded-cache") is None
    finally:
        with search_mod._SEARCH_FLIGHT_LOCK:
            search_mod._SEARCH_FLIGHTS.clear()
