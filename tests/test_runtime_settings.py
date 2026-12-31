"""WebUI 运行期设置：校验、持久化、优先级、即时生效与缓存清理。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mcp_server as srv  # noqa: E402
import smart3w_provider_config as cfg  # noqa: E402
import smart3w_runtime_settings as rt  # noqa: E402


@pytest.fixture
def runtime_env(tmp_path, monkeypatch):
    path = tmp_path / "state" / "provider_config.json"
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(path))
    for spec in rt.RUNTIME_SPECS:
        if spec.env:
            monkeypatch.delenv(spec.env, raising=False)
    monkeypatch.setenv("SEARCH_PROVIDER", "tavily")
    monkeypatch.setenv("SMART3W_SEARCH_PROVIDER", "tavily")
    srv.FETCH_CACHE.clear()
    srv.SEARCH_CACHE.clear()
    srv.FETCH_CACHE.max_size = 64
    srv.SEARCH_CACHE.max_size = 64
    yield path
    srv.FETCH_CACHE.clear()
    srv.SEARCH_CACHE.clear()


def test_defaults_and_no_file_created(runtime_env):
    assert not runtime_env.exists()
    state = rt.runtime_settings_state()
    values = {field["key"]: field for field in state["fields"]}
    assert len(values) == len(rt.RUNTIME_SPECS)
    assert values["search_count"]["value"] == 10
    assert values["read_top"]["value"] == 0
    assert values["fetch_timeout"]["value"] == 30
    assert values["crawl_max_depth"]["value"] == 1
    assert values["crawl_max_pages"]["value"] == 20
    assert values["cache_max_entries"]["value"] == 64
    assert all(field["source"] == "default" for field in values.values())
    assert all(field["override"] is None for field in values.values())
    assert not runtime_env.exists()
    assert cfg.load_provider_config()["runtime"] == {}


def test_persist_validation_reset_and_unknown_field(runtime_env):
    saved = rt.set_runtime_settings(
        {
            "search_count": 25,
            "read_top": 2,
            "crawl_max_depth": 3,
            "max_fetch_seconds": 45,
        }
    )
    assert saved["runtime"] == {
        "search_count": 25,
        "read_top": 2,
        "crawl_max_depth": 3,
        "max_fetch_seconds": 45,
    }
    stored = json.loads(runtime_env.read_text(encoding="utf-8"))
    assert stored["runtime"]["search_count"] == 25
    assert stored["version"] == 1
    before = runtime_env.read_bytes()
    for bad in (
        {"search_count": 0},
        {"search_count": 101},
        {"search_count": True},
        {"search_count": 2.5},
        {"search_count": "10"},
        {"unknown_setting": 1},
        {"read_top": 6},
        {"crawl_max_depth": 6},
        {"max_crawl_seconds": 9},
        {"cache_ttl": -1},
        {"cache_max_entries": 0},
        set(["search_count"]),
    ):
        with pytest.raises(rt.RuntimeSettingsError):
            rt.set_runtime_settings(bad)  # type: ignore[arg-type]
        assert runtime_env.read_bytes() == before

    rt.set_runtime_settings({"search_count": 15})
    assert cfg.load_provider_config()["runtime"]["search_count"] == 15
    assert cfg.load_provider_config()["runtime"]["read_top"] == 2
    rt.set_runtime_settings({"search_count": None, "read_top": None})
    assert cfg.load_provider_config()["runtime"] == {
        "crawl_max_depth": 3,
        "max_fetch_seconds": 45,
    }
    rt.set_runtime_settings({"crawl_max_depth": None, "max_fetch_seconds": None})
    assert cfg.load_provider_config()["runtime"] == {}


def test_env_defaults_clamped_and_fallback(runtime_env, monkeypatch):
    monkeypatch.setenv("SMART3W_CACHE_TTL", "900")
    assert rt.effective_runtime_settings()["cache_ttl"] == 900
    assert rt.effective_runtime_settings()["search_cache_ttl"] == 900
    monkeypatch.setenv("SMART3W_SEARCH_CACHE_TTL", "120")
    assert rt.effective_runtime_settings()["cache_ttl"] == 900
    assert rt.effective_runtime_settings()["search_cache_ttl"] == 120
    monkeypatch.setenv("SMART3W_TIMEOUT", "99999")
    assert rt.effective_runtime_settings()["fetch_timeout"] == 120
    monkeypatch.setenv("SMART3W_TIMEOUT", "not-a-number")
    assert rt.effective_runtime_settings()["fetch_timeout"] == 30
    monkeypatch.setenv("SMART3W_READ_TOP_TIMEOUT", "7")
    state = {f["key"]: f for f in rt.runtime_settings_state()["fields"]}
    assert state["fetch_timeout"]["source"] == "default"
    assert state["read_top_timeout"]["source"] == "env"
    assert state["read_top_timeout"]["value"] == 7


def test_runtime_override_has_priority_and_falls_back_to_monkeypatched_constant(runtime_env, monkeypatch):
    monkeypatch.setattr(srv, "MAX_CRAWL_SECONDS", 0.05)
    assert rt.get_runtime_setting("max_crawl_seconds", srv.MAX_CRAWL_SECONDS) == 0.05
    rt.set_runtime_settings({"max_crawl_seconds": 55})
    assert rt.get_runtime_setting("max_crawl_seconds", srv.MAX_CRAWL_SECONDS) == 55
    rt.set_runtime_settings({"max_crawl_seconds": None})
    assert rt.get_runtime_setting("max_crawl_seconds", srv.MAX_CRAWL_SECONDS) == 0.05


def test_search_default_count_read_top_and_ttl(runtime_env, monkeypatch):
    captured = []
    puts = []
    original_search_web = srv.search_web

    def fake_search_web(query, count, instance, **kwargs):
        captured.append({"query": query, "count": count, **kwargs})
        return {"success": True, "query": query, "results": [{"title": "ok"}], "result_count": 1}

    monkeypatch.setattr(srv, "search_web", fake_search_web)
    monkeypatch.setattr(srv, "SEARCH_CACHE", type(srv.SEARCH_CACHE)())
    monkeypatch.setattr(
        srv.SEARCH_CACHE,
        "put",
        lambda key, value, ttl=None: puts.append({"key": key, "ttl": ttl}),
    )
    rt.set_runtime_settings(
        {
            "search_count": 23,
            "read_top": 0,
            "search_cache_ttl": 180,
            "search_recent_cache_ttl": 33,
        }
    )
    try:
        out = srv.smart3w_search("hello", response_mode="full")
        assert out["success"] is True
        assert captured[-1]["count"] == 23
        assert puts[-1]["ttl"] == 180
        out2 = srv.smart3w_search("hello", count=7, time_range="day", response_mode="full")
        assert out2["success"] is True
        assert captured[-1]["count"] == 7
        assert puts[-1]["ttl"] == 33

        rt.set_runtime_settings({"read_top": 2})
        # 避免即读正文触发真实抓取：只验证搜索未显式 read_top 时读取新默认值。
        monkeypatch.setattr(
            srv,
            "_attach_search_content",
            lambda data, read_top, content_max_chars: {
                **data,
                "observed_read_top": read_top,
            },
        )
        out3 = srv.smart3w_search("hello2", response_mode="full")
        assert out3["observed_read_top"] == 2
    finally:
        monkeypatch.setattr(srv, "search_web", original_search_web)


def test_fetch_crawl_extract_and_interact_defaults_use_runtime(runtime_env, monkeypatch):
    calls = []
    monkeypatch.setattr(srv, "_validate_http_url", lambda url: "")

    def fake_run_fetch_file(url, mode, compress, timeout, max_length, start_index, **kwargs):
        calls.append({"url": url, "mode": mode, "timeout": timeout, "kind": "fetch"})
        return {"success": True, "url": url, "content": "ok"}

    monkeypatch.setattr(srv, "_run_fetch_file", fake_run_fetch_file)
    rt.set_runtime_settings({"fetch_timeout": 44})

    out = srv.smart3w_fetch("https://example.com/a")
    assert out["success"] is True
    assert calls[-1]["timeout"] == 44
    srv.smart3w_fetch("https://example.com/a", timeout=9)
    assert calls[-1]["timeout"] == 9

    crawl_calls = []

    def fake_crawl_site(seed, mode, compress, timeout, max_len, robots, depth, pages, *rest):
        crawl_calls.append({"seed": seed, "timeout": timeout, "depth": depth, "pages": pages})
        return {"success": True, "results": []}

    monkeypatch.setattr(srv, "_crawl_site", fake_crawl_site)
    rt.set_runtime_settings({"crawl_max_depth": 3, "crawl_max_pages": 42})
    srv.smart3w_crawl(seed_url="https://example.com/", timeout=None)
    assert crawl_calls[-1] == {
        "seed": "https://example.com/",
        "timeout": 44,
        "depth": 3,
        "pages": 42,
    }
    srv.smart3w_crawl(seed_url="https://example.com/", timeout=12, max_depth=0, max_pages=5)
    assert crawl_calls[-1]["timeout"] == 12
    assert crawl_calls[-1]["depth"] == 1
    assert crawl_calls[-1]["pages"] == 5

    extract_calls = []

    def fake_extract_fetch(url, mode, compress, timeout, max_length, start_index, **kwargs):
        extract_calls.append(timeout)
        return {"success": True, "url": url, "content": "<html><body><h1>t</h1></body></html>"}

    monkeypatch.setattr(srv, "_run_fetch_file", fake_extract_fetch)
    extracted = srv.smart3w_extract(
        ["https://example.com/"],
        {"title": "h1"},
        mode="css",
    )
    assert extract_calls == [44]
    assert extracted["succeeded"] == 1


def test_runtime_crawl_depth_does_not_turn_url_list_into_seed_mode(runtime_env, monkeypatch):
    monkeypatch.setattr(srv, "_validate_http_url", lambda url: "")
    monkeypatch.setattr(
        srv,
        "_run_fetch_file",
        lambda url, mode, compress, timeout, max_length, start_index, **kwargs: {
            "success": True,
            "url": url,
            "content": "ok",
            "mode": mode,
        },
    )
    seed_calls = []
    monkeypatch.setattr(
        srv,
        "_crawl_site",
        lambda seed, mode, compress, timeout, maxlen, robots, depth, pages, *rest: (
            seed_calls.append({"seed": seed, "depth": depth, "pages": pages}) or {"success": True, "results": []}
        ),
    )
    rt.set_runtime_settings({"crawl_max_depth": 4, "crawl_max_pages": 37})

    batch = srv.smart3w_crawl(["https://example.com/a", "https://example.com/b"])
    assert batch["success"] is True
    assert batch["requested"] == 2
    assert [item["url"] for item in batch["results"]] == [
        "https://example.com/a",
        "https://example.com/b",
    ]
    assert seed_calls == []

    # 兼容旧语义：调用方显式 max_depth>0 且只传一个 URL 时才转成递归种子。
    seed_result = srv.smart3w_crawl(["https://example.com/start"], max_depth=2)
    assert seed_result["success"] is True
    assert seed_calls[-1] == {
        "seed": "https://example.com/start",
        "depth": 2,
        "pages": 37,
    }

    rt.set_runtime_settings({"crawl_max_depth": 3})
    srv.smart3w_crawl(seed_url="https://example.com/start")
    assert seed_calls[-1] == {
        "seed": "https://example.com/start",
        "depth": 3,
        "pages": 37,
    }


def test_runtime_save_clears_caches_and_updates_limits(runtime_env):
    srv.FETCH_CACHE.put("k", "v")
    srv.SEARCH_CACHE.put("s", "v")
    assert srv.FETCH_CACHE.get("k") == "v"
    assert srv.SEARCH_CACHE.get("s") == "v"
    rt.set_runtime_settings({"cache_ttl": 60, "cache_max_entries": 12})
    assert srv.FETCH_CACHE.get("k") is None
    assert srv.SEARCH_CACHE.get("s") is None
    assert srv.FETCH_CACHE.max_size == 12
    assert srv.SEARCH_CACHE.max_size == 12


def test_invalid_runtime_in_file_rejected_strict_and_ignored_runtime(runtime_env, monkeypatch):
    runtime_env.parent.mkdir(parents=True, exist_ok=True)
    runtime_env.write_text(
        json.dumps({"version": 1, "runtime": {"search_count": 0}}),
        encoding="utf-8",
    )
    with pytest.raises(cfg.ProviderConfigError):
        cfg.load_provider_config(strict=True)
    assert cfg.load_provider_config(strict=False)["runtime"] == {}
    assert rt.effective_runtime_settings()["search_count"] == 10


def test_search_ttl_inherits_saved_fetch_ttl_without_breaking_env_priority(runtime_env, monkeypatch):
    monkeypatch.setenv("SMART3W_CACHE_TTL", "900")
    rt.set_runtime_settings({"cache_ttl": 120, "search_cache_ttl": 90})
    assert rt.get_runtime_setting("search_cache_ttl", 300) == 90
    rt.set_runtime_settings({"search_cache_ttl": None})
    assert rt.effective_runtime_settings()["search_cache_ttl"] == 120
    assert rt.get_runtime_setting("search_cache_ttl", 900) == 120
    fields = {f["key"]: f for f in rt.runtime_settings_state()["fields"]}
    assert fields["search_cache_ttl"]["value"] == 120
    assert fields["search_cache_ttl"]["override"] is None
    assert fields["search_cache_ttl"]["source"] == "webui"
    monkeypatch.setenv("SMART3W_SEARCH_CACHE_TTL", "45")
    assert rt.effective_runtime_settings()["search_cache_ttl"] == 45
    assert rt.get_runtime_setting("search_cache_ttl", 45) == 45
    assert fields["search_cache_ttl"]["source"] == "webui"
    state = {f["key"]: f for f in rt.runtime_settings_state()["fields"]}
    assert state["search_cache_ttl"]["source"] == "env"
    rt.set_runtime_settings({"search_cache_ttl": 80})
    assert rt.get_runtime_setting("search_cache_ttl", 45) == 80
    state = {f["key"]: f for f in rt.runtime_settings_state()["fields"]}
    assert state["search_cache_ttl"]["source"] == "webui"
    rt.set_runtime_settings({"search_cache_ttl": None, "cache_ttl": None})
    monkeypatch.delenv("SMART3W_SEARCH_CACHE_TTL")
    assert rt.get_runtime_setting("search_cache_ttl", 300) == 300
    assert rt.effective_runtime_settings()["search_cache_ttl"] == 900


def _probe_env_constants(overrides):
    import os
    import subprocess

    env = dict(os.environ)
    env["SMART3W_PROVIDER_CONFIG_FILE"] = str(
        Path(__file__).resolve().parent / "_missing_provider_config_for_env_probe.json"
    )
    env.update(overrides)
    script = (
        "import json, mcp_server as srv, smart3w_fetch_utils as fu, "
        "smart3w_runtime_settings as rt; "
        "print(json.dumps({"
        "'timeout': srv.DEFAULT_TIMEOUT, "
        "'request_budget': srv.MAX_REQUEST_BUDGET_SECONDS, "
        "'fetch_seconds': srv.MAX_FETCH_SECONDS, "
        "'crawl_seconds': srv.MAX_CRAWL_SECONDS, "
        "'concurrent_fetches': srv.MAX_CONCURRENT_FETCHES, "
        "'concurrent_interacts': srv.MAX_CONCURRENT_INTERACTS, "
        "'fetch_output': srv.MAX_FETCH_OUTPUT_BYTES, "
        "'subprocess_output': srv.MAX_SUBPROCESS_OUTPUT_BYTES, "
        "'job_result': srv.JOB_RESULT_MAX_BYTES, "
        "'search_cache_ttl': srv.SEARCH_CACHE_TTL, "
        "'search_recent_ttl': srv.SEARCH_CACHE_RECENT_TTL, "
        "'cache_ttl': fu.DEFAULT_CACHE_TTL, "
        "'cache_size': fu.DEFAULT_CACHE_SIZE, "
        "'getter_timeout': rt.get_runtime_setting('fetch_timeout', srv.DEFAULT_TIMEOUT), "
        "'getter_cache_ttl': rt.get_runtime_setting('cache_ttl', fu.DEFAULT_CACHE_TTL), "
        "'getter_cache_size': rt.get_runtime_setting('cache_max_entries', fu.DEFAULT_CACHE_SIZE)"
        "}))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(Path(__file__).resolve().parents[1]),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_env_constants_over_range_are_clamped():
    values = _probe_env_constants(
        {
            "SMART3W_TIMEOUT": "99999",
            "SMART3W_REQUEST_BUDGET_SECONDS": "99999",
            "SMART3W_MAX_FETCH_SECONDS": "99999",
            "SMART3W_MAX_CRAWL_SECONDS": "99999",
            "SMART3W_MAX_CONCURRENT_FETCHES": "99999",
            "SMART3W_MAX_CONCURRENT_INTERACTS": "99999",
            "SMART3W_MAX_FETCH_OUTPUT_BYTES": "999999999",
            "SMART3W_MAX_SUBPROCESS_OUTPUT_BYTES": "999999999",
            "SMART3W_JOB_RESULT_MAX_BYTES": "999999999",
            "SMART3W_CACHE_TTL": "999999",
            "SMART3W_SEARCH_CACHE_TTL": "999999",
            "SMART3W_SEARCH_RECENT_CACHE_TTL": "999999",
            "SMART3W_CACHE_SIZE": "999999",
        }
    )
    assert values == {
        "timeout": 120,
        "request_budget": 600,
        "fetch_seconds": 600,
        "crawl_seconds": 600,
        "concurrent_fetches": 64,
        "concurrent_interacts": 16,
        "fetch_output": 64 * 1024 * 1024,
        "subprocess_output": 64 * 1024 * 1024,
        "job_result": 64 * 1024 * 1024,
        "search_cache_ttl": 604800,
        "search_recent_ttl": 604800,
        "cache_ttl": 604800,
        "cache_size": 4096,
        "getter_timeout": 120,
        "getter_cache_ttl": 604800,
        "getter_cache_size": 4096,
    }


def test_env_constants_below_range_are_clamped():
    values = _probe_env_constants(
        {
            "SMART3W_TIMEOUT": "0",
            "SMART3W_REQUEST_BUDGET_SECONDS": "0",
            "SMART3W_MAX_FETCH_SECONDS": "0",
            "SMART3W_MAX_CRAWL_SECONDS": "0",
            "SMART3W_MAX_CONCURRENT_FETCHES": "0",
            "SMART3W_MAX_CONCURRENT_INTERACTS": "0",
            "SMART3W_CACHE_TTL": "-5",
            "SMART3W_SEARCH_CACHE_TTL": "-5",
            "SMART3W_SEARCH_RECENT_CACHE_TTL": "-5",
            "SMART3W_CACHE_SIZE": "0",
        }
    )
    assert values["timeout"] == 1
    assert values["request_budget"] == 10
    assert values["fetch_seconds"] == 10
    assert values["crawl_seconds"] == 10
    assert values["concurrent_fetches"] == 1
    assert values["concurrent_interacts"] == 1
    assert values["cache_ttl"] == 0
    assert values["search_cache_ttl"] == 0
    assert values["search_recent_ttl"] == 0
    assert values["cache_size"] == 1
    assert values["getter_timeout"] == 1
    assert values["getter_cache_ttl"] == 0
    assert values["getter_cache_size"] == 1


def test_get_runtime_setting_clamps_integer_fallback(runtime_env):
    assert rt.get_runtime_setting("fetch_timeout", 600) == 120
    assert rt.get_runtime_setting("fetch_timeout", 0) == 1
    assert rt.get_runtime_setting("cache_ttl", 999999) == 604800
    assert rt.get_runtime_setting("cache_max_entries", 999999) == 4096
    assert rt.get_runtime_setting("read_top", -3) == 0


def test_fetch_default_timeout_accepts_over_range_env_fallback(runtime_env, monkeypatch):
    calls = []
    monkeypatch.setattr(srv, "_validate_http_url", lambda url: "")
    monkeypatch.setattr(srv, "DEFAULT_TIMEOUT", 600)

    def fake_run_fetch_file(url, mode, compress, timeout, max_length, start_index, **kwargs):
        calls.append(timeout)
        return {"success": True, "url": url, "content": "ok"}

    monkeypatch.setattr(srv, "_run_fetch_file", fake_run_fetch_file)
    out = srv.smart3w_fetch("https://example.com/a")
    assert out["success"] is True
    assert calls == [120]
