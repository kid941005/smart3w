"""SearXNG 地址从 WebUI 到搜索、连通性测试与子进程环境的全链路测试。"""

from __future__ import annotations

import pytest

import mcp_server as srv
import smart3w_core as core
import smart3w_provider_config as cfg
import smart3w_search_providers as sp


@pytest.fixture
def state_env(tmp_path, monkeypatch):
    path = tmp_path / "provider_config.json"
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(path))
    for name in (
        "SEARXNG_INSTANCE",
        "SEARXNG_INSTANCES",
        "SMART3W_SEARCH_PROVIDER",
        "SMART3W_SEARCH_FALLBACKS",
        "SMART3W_SEARCH_FREE_PROVIDERS",
    ):
        monkeypatch.delenv(name, raising=False)
    return path


def _fake_searxng_result() -> dict:
    return {
        "success": True,
        "engine": "searxng",
        "results": [
            {
                "title": "result",
                "url": "https://example.com/result",
                "snippet": "snippet",
                "content": "snippet",
                "engines": ["google"],
            }
        ],
        "result_count": 1,
    }


def test_search_web_uses_webui_instance_over_env_and_honors_explicit(state_env, monkeypatch):
    monkeypatch.setenv("SEARXNG_INSTANCE", "https://env-search.example.com")
    cfg.set_searxng_instance("https://webui-search.example.com/searx/")
    seen: list[str | None] = []

    def fake_searxng(query, count=10, instance=None, *args, **kwargs):
        seen.append(instance)
        return _fake_searxng_result()

    monkeypatch.setattr(core, "_search_searxng", fake_searxng)
    first = core.search_web("q", count=1, provider="searxng")
    assert first["success"] is True and first["provider"] == "searxng"
    assert seen == ["https://webui-search.example.com/searx"]
    explicit = core.search_web("q", count=1, instance="https://explicit-search.example.com", provider="searxng")
    assert explicit["success"] is True
    assert seen[-1] == "https://explicit-search.example.com"
    cfg.set_searxng_instance(None)
    fallback = core.search_web("q", count=1, provider="searxng")
    assert fallback["success"] is True
    assert seen[-1] == "https://env-search.example.com"


def test_low_level_searxng_search_resolves_saved_instance(state_env, monkeypatch):
    cfg.set_searxng_instance("https://webui-lowlevel.example.com/")
    seen: list[str] = []

    def fake_fetch(instance, *args, **kwargs):
        seen.append(instance)
        return {
            "results": [
                {
                    "title": "result",
                    "url": "https://example.com/result",
                    "content": "snippet",
                    "engines": ["google"],
                }
            ],
            "number_of_results": 1,
        }

    monkeypatch.setattr(core, "_fetch_search", fake_fetch)
    result = core._search_searxng("q", 1)
    assert result["success"] is True
    assert seen == ["https://webui-lowlevel.example.com"]


def test_provider_status_and_connection_test_use_effective_instance(state_env, monkeypatch):
    monkeypatch.setenv("SEARXNG_INSTANCE", "https://env-status.example.com")
    cfg.set_searxng_instance("https://webui-status.example.com/searx/")
    status = next(item for item in sp.provider_status() if item["name"] == "searxng")
    assert status["base_url"] == "https://webui-status.example.com/searx"
    seen: list[str | None] = []

    def fake_searxng(query, count=10, instance=None, *args, **kwargs):
        seen.append(instance)
        return _fake_searxng_result()

    monkeypatch.setattr(core, "_search_searxng", fake_searxng)
    result = sp.test_provider_connection("searxng")
    assert result["success"] is True and result["result_count"] == 1
    assert seen == ["https://webui-status.example.com/searx"]
    cfg.set_searxng_instance(None)
    status = next(item for item in sp.provider_status() if item["name"] == "searxng")
    assert status["base_url"] == "https://env-status.example.com"
    assert sp.test_provider_connection("searxng")["success"] is True
    assert seen[-1] == "https://env-status.example.com"


def test_fetch_child_process_env_receives_effective_instance(state_env, monkeypatch):
    monkeypatch.setenv("SEARXNG_INSTANCE", "https://env-child.example.com")
    cfg.set_searxng_instance("https://webui-child.example.com/searx/")
    child_env = srv._fetch_process_env()
    assert child_env["SEARXNG_INSTANCE"] == "https://webui-child.example.com/searx"
    cfg.set_searxng_instance(None)
    child_env = srv._fetch_process_env()
    assert child_env["SEARXNG_INSTANCE"] == "https://env-child.example.com"
    monkeypatch.delenv("SEARXNG_INSTANCE")
    child_env = srv._fetch_process_env()
    assert child_env["SEARXNG_INSTANCE"] == cfg.DEFAULT_SEARXNG_INSTANCE


def test_mcp_search_uses_saved_instance_immediately_and_isolates_cache(state_env, monkeypatch):
    env_instance = "https://env-mcp.example.com"
    saved_instance = "https://webui-mcp.example.com/searx"
    monkeypatch.setenv("SEARXNG_INSTANCE", env_instance)
    seen: list[str | None] = []

    def fake_searxng(query, count=10, instance=None, *args, **kwargs):
        seen.append(instance)
        return {
            "success": True,
            "engine": "searxng",
            "instance": instance,
            "results": [
                {
                    "title": f"result from {instance}",
                    "url": "https://example.com/result",
                    "snippet": "snippet",
                    "content": "snippet",
                    "engines": ["google"],
                }
            ],
            "result_count": 1,
        }

    monkeypatch.setattr(core, "_search_searxng", fake_searxng)
    query = "mcp-search-dynamic-searxng-instance-cache-regression"

    first = srv.smart3w_search(query, count=1, response_mode="full", provider="searxng")
    assert first["success"] is True
    assert first["instance"] == env_instance
    assert first["results"][0]["title"] == f"result from {env_instance}"
    assert not first.get("cached", False)
    assert seen == [env_instance]

    cfg.set_searxng_instance(saved_instance + "/")
    second = srv.smart3w_search(query, count=1, response_mode="full", provider="searxng")
    assert second["success"] is True
    assert second["instance"] == saved_instance
    assert second["results"][0]["title"] == f"result from {saved_instance}"
    assert second.get("cached") is not True
    assert seen == [env_instance, saved_instance]

    # 同一保存地址的重复查询仍可命中缓存，且不会再次访问上游。
    third = srv.smart3w_search(query, count=1, response_mode="full", provider="searxng")
    assert third["cached"] is True
    assert third["instance"] == saved_instance
    assert seen == [env_instance, saved_instance]

    cfg.set_searxng_instance(None)
    reset_query = query + "-after-reset"
    fourth = srv.smart3w_search(reset_query, count=1, response_mode="full", provider="searxng")
    assert fourth["success"] is True
    assert fourth["instance"] == env_instance
    assert fourth.get("cached") is not True
    assert seen == [env_instance, saved_instance, env_instance]


def test_mcp_map_and_doctor_search_use_effective_instance(state_env, monkeypatch):
    import smart3w_mcp_tools.doctor as doctor_tools

    env_instance = "https://env-map-doctor.example.com"
    saved_instance = "https://webui-map-doctor.example.com/searx"
    monkeypatch.setenv("SEARXNG_INSTANCE", env_instance)
    monkeypatch.setattr(srv, "_validate_http_url", lambda url: None)
    seen: list[str | None] = []

    def fake_search(query, count=10, instance=None, **kwargs):
        seen.append(instance)
        if query == "smart3w":
            return {"success": True, "instance": instance, "result_count": 0}
        return {"success": False, "error": "stub search failure"}

    monkeypatch.setattr(srv, "search_web", fake_search)

    mapped = srv.smart3w_map(
        "https://example.com/",
        include_sitemap=False,
        include_homepage=False,
        search="dynamic instance",
        limit=5,
    )
    assert mapped["search_error"] == "stub search failure"
    health = doctor_tools._check_search_health()
    assert health["success"] is True
    assert health["instance"] == env_instance
    assert seen == [env_instance, env_instance]

    cfg.set_searxng_instance(saved_instance + "/")
    srv.smart3w_map(
        "https://example.com/",
        include_sitemap=False,
        include_homepage=False,
        search="dynamic instance",
        limit=5,
    )
    health = doctor_tools._check_search_health()
    assert health["success"] is True
    assert health["instance"] == saved_instance
    assert seen == [env_instance, env_instance, saved_instance, saved_instance]
