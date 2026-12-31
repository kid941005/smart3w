"""搜索 provider 运行时配置：持久化、校验、密钥管理、与搜索链集成。"""

from __future__ import annotations

import json
import os
import stat
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import smart3w_provider_config as cfg  # noqa: E402
import smart3w_search_providers as sp  # noqa: E402
from smart3w_provider_health import key_fingerprint  # noqa: E402
from smart3w_query import parse_query  # noqa: E402


@pytest.fixture
def config_env(tmp_path, monkeypatch):
    path = tmp_path / "state" / "provider_config.json"
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(path))
    for key in ("SMART3W_SEARCH_PROVIDER", "SMART3W_SEARCH_FREE_PROVIDERS", "SEARXNG_INSTANCE"):
        monkeypatch.delenv(key, raising=False)
    for provider in sp.PROVIDERS.values():
        for env_name in (*provider.key_envs, *provider.multi_key_envs):
            monkeypatch.delenv(env_name, raising=False)
    return path


def test_defaults_do_not_create_file(config_env):
    config = cfg.load_provider_config()
    assert config == {
        "version": 1,
        "order": None,
        "free_order": None,
        "disabled": [],
        "default_provider": None,
        "keys": {},
        "searxng_instance": None,
        "runtime": {},
    }
    assert cfg.effective_priority_order() == [
        "searxng",
        "deepseek",
        "tavily",
        "brave",
        "exa",
        "firecrawl",
        "yuanbao",
        "doubao",
        "anysearch",
    ]
    assert not config_env.exists()


def test_mutations_persist_and_reload(config_env):
    order = ["yuanbao", "exa", "searxng", "firecrawl", "deepseek", "tavily", "brave", "doubao", "anysearch"]
    cfg.set_provider_order(order)
    cfg.set_free_providers(["exa", "searxng", "exa"])
    cfg.set_provider_enabled("tavily", False)
    cfg.set_default_provider("free")
    cfg.add_provider_key("exa", "stored-exa-secret-123456")
    stored = json.loads(config_env.read_text(encoding="utf-8"))
    assert stored["order"] == order
    assert stored["free_order"] == ["exa", "searxng"]
    assert stored["disabled"] == ["tavily"]
    assert stored["default_provider"] == "free"
    assert stored["keys"] == {"exa": ["stored-exa-secret-123456"]}
    assert cfg.effective_priority_order() == order
    assert cfg.load_provider_config()["order"] == order
    cfg.set_provider_enabled("tavily", True)
    assert cfg.load_provider_config()["disabled"] == []


def test_order_valid_all_unique_known_providers_and_keeps_previous_value(config_env):
    original = ["brave", *[name for name in cfg.PROVIDER_NAMES if name != "brave"]]
    cfg.set_provider_order(original)
    before = config_env.read_bytes()
    for bad in (original[:-1], [*original[:-1], "unknown"], [original[0], *original[1:-1], original[0]], "exa", [1, 2]):
        with pytest.raises(cfg.ProviderConfigError):
            cfg.set_provider_order(bad)  # type: ignore[arg-type]
    assert config_env.read_bytes() == before


def test_free_list_empty_is_explicit_and_overrides_env(config_env, monkeypatch):
    monkeypatch.setenv("SMART3W_SEARCH_FREE_PROVIDERS", "exa,brave")
    assert sp.free_provider_chain() == ["exa", "brave"]
    cfg.set_free_providers([])
    assert cfg.load_provider_config()["free_order"] == []
    assert sp.free_provider_chain() == []
    with pytest.raises(cfg.ProviderConfigError):
        cfg.set_free_providers(["unknown"])
    with pytest.raises(cfg.ProviderConfigError):
        cfg.set_free_providers("exa")  # type: ignore[arg-type]


def test_default_provider_validation_and_env_reset(config_env, monkeypatch):
    monkeypatch.setenv("SMART3W_SEARCH_PROVIDER", "tavily")
    assert cfg.resolve_requested_provider("") == "tavily"
    for value in ("free", "priority", "auto", "multi", "deep", "exa", "yuanbao-search"):
        cfg.set_default_provider(value)
        expected = "yuanbao" if value == "yuanbao-search" else value
        assert cfg.load_provider_config()["default_provider"] == expected
        assert cfg.resolve_requested_provider("") == expected
    cfg.set_default_provider("env")
    assert cfg.load_provider_config()["default_provider"] is None
    before = config_env.read_bytes()
    for bad in ("nonexistent", "balanced", "fusion", "deep-search", "single"):
        with pytest.raises(cfg.ProviderConfigError, match="multi"):
            cfg.set_default_provider(bad)
    with pytest.raises(cfg.ProviderConfigError):
        cfg.set_default_provider(123)  # type: ignore[arg-type]
    assert config_env.read_bytes() == before


def test_resolve_requested_provider_precedence(config_env, monkeypatch):
    monkeypatch.setenv("SMART3W_SEARCH_PROVIDER", "tavily")
    assert cfg.resolve_requested_provider("") == "tavily"
    assert cfg.resolve_requested_provider("Exa") == "exa"
    cfg.set_default_provider("free")
    assert cfg.resolve_requested_provider("") == "free"
    assert cfg.resolve_requested_provider("auto") == "auto"
    cfg.set_default_provider("env")
    monkeypatch.delenv("SMART3W_SEARCH_PROVIDER")
    assert cfg.resolve_requested_provider("") == "multi"
    assert cfg.search_routing_signature("") == cfg.search_routing_signature("multi")


@pytest.mark.parametrize("bad", ["", "   ", "has space", "tab\tkey", "line\nkey", "nul\x00key", "x" * 8193])
def test_validate_api_key_rejects_bad_values(config_env, bad):
    with pytest.raises(cfg.ProviderConfigError):
        cfg.add_provider_key("exa", bad)
    assert not config_env.exists()


def test_key_validation_accepts_surrounding_whitespace_by_trimming(config_env):
    cfg.add_provider_key("exa", "  trimmed-exa-key-123  ")
    assert cfg.load_provider_config()["keys"]["exa"] == ["trimmed-exa-key-123"]
    for name in ("searxng", "unknown"):
        with pytest.raises(cfg.ProviderConfigError):
            cfg.add_provider_key(name, "valid-looking-key-123")


def test_add_key_deduplicates_and_remove_only_targets_stored_key(config_env, monkeypatch):
    monkeypatch.setenv("EXA_API_KEY", "env-exa-key-123456")
    cfg.add_provider_key("exa", "stored-key-one-123456")
    cfg.add_provider_key("exa", "stored-key-two-123456")
    cfg.add_provider_key("exa", "stored-key-one-123456")
    assert cfg.load_provider_config()["keys"]["exa"] == ["stored-key-one-123456", "stored-key-two-123456"]
    with pytest.raises(cfg.ProviderKeyNotFound):
        cfg.remove_provider_key("exa", key_fingerprint("exa", "env-exa-key-123456"))
    cfg.remove_provider_key("exa", key_fingerprint("exa", "stored-key-one-123456"))
    assert cfg.load_provider_config()["keys"]["exa"] == ["stored-key-two-123456"]
    cfg.remove_provider_key("exa", key_fingerprint("exa", "stored-key-two-123456"))
    assert cfg.load_provider_config()["keys"] == {}
    with pytest.raises(cfg.ProviderKeyNotFound):
        cfg.remove_provider_key("exa", key_fingerprint("exa", "stored-key-two-123456"))
    with pytest.raises(cfg.ProviderConfigError):
        cfg.remove_provider_key("exa", "")


@pytest.mark.parametrize(
    "payload",
    [
        b"{bad json",
        b"[]",
        b'{"version": 99}',
        b'{"order": 5}',
        b'{"keys": []}',
        b'{"searxng_instance": "ftp://search.example.com"}',
        b'{"searxng_instance": 42}',
    ],
)
def test_corrupt_or_invalid_config_strict_raises_runtime_falls_back(config_env, payload):
    config_env.parent.mkdir(parents=True, exist_ok=True)
    config_env.write_bytes(payload)
    with pytest.raises(cfg.ProviderConfigError):
        cfg.load_provider_config()
    degraded = cfg.load_provider_config(strict=False)
    assert degraded["degraded"] is True
    assert degraded["config_error"]
    base = dict(degraded)
    base.pop("degraded")
    base.pop("config_error")
    assert base == cfg._empty_config()
    with pytest.raises(cfg.ProviderConfigError):
        cfg.set_provider_enabled("tavily", False)
    assert config_env.read_bytes() == payload


def test_oversized_config_is_rejected(config_env):
    config_env.parent.mkdir(parents=True, exist_ok=True)
    config_env.write_bytes(b" " * (cfg.MAX_CONFIG_FILE_BYTES + 1))
    with pytest.raises(cfg.ProviderConfigError, match="超过大小上限"):
        cfg.load_provider_config()


def test_failed_atomic_replace_preserves_old_file_and_cleans_temp(config_env, monkeypatch):
    cfg.set_free_providers(["exa"])
    before = config_env.read_bytes()

    def fail_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(cfg.os, "replace", fail_replace)
    with pytest.raises(cfg.ProviderConfigError, match="无法保存"):
        cfg.set_free_providers(["brave"])
    assert config_env.read_bytes() == before
    leftovers = list(config_env.parent.glob("*.tmp"))
    assert leftovers == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_config_file_permissions_are_owner_only(config_env):
    cfg.add_provider_key("exa", "secret-permission-test-123")
    assert stat.S_IMODE(config_env.stat().st_mode) == 0o600


def test_concurrent_mutations_do_not_lose_keys(config_env):
    keys = [f"concurrent-exa-key-{index:02d}" for index in range(8)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda key: cfg.add_provider_key("exa", key), keys))
    assert sorted(cfg.load_provider_config()["keys"]["exa"]) == sorted(keys)


def test_runtime_key_order_env_first_then_webui_and_entries_never_leak(config_env, monkeypatch):
    monkeypatch.setenv("EXA_API_KEYS", "env-exa-key-one, env-exa-key-two")
    cfg.add_provider_key("exa", "stored-exa-key-one")
    cfg.add_provider_key("exa", "env-exa-key-two")
    provider = sp.PROVIDERS["exa"]
    assert provider.api_keys() == ["env-exa-key-one", "env-exa-key-two", "stored-exa-key-one"]
    assert provider.available() is True
    entries = sp.provider_key_entries("exa")
    assert [entry["source"] for entry in entries] == ["env", "env", "webui"]
    assert [entry["removable"] for entry in entries] == [False, False, True]
    assert entries[0]["fingerprint"] == key_fingerprint("exa", "env-exa-key-one")
    serialized = json.dumps(entries, ensure_ascii=False)
    for secret in ("env-exa-key-one", "env-exa-key-two", "stored-exa-key-one"):
        assert secret not in serialized
    assert entries[1]["masked"] == "en***wo"
    assert entries[1]["masked"] != "env-exa-key-two"
    assert sp.provider_key_entries("searxng") == []
    with pytest.raises(sp.ProviderError):
        sp.provider_key_entries("unknown")


def test_resolve_chain_free_mode_uses_free_list_then_fallback_and_priority(config_env, monkeypatch):
    for name, key in (("exa", "exa-key-123456789"), ("brave", "brave-key-123456789"), ("yuanbao", "yb-key-123456789")):
        cfg.add_provider_key(name, key)
    cfg.set_provider_order(
        ["yuanbao", "brave", "exa", "searxng", "deepseek", "tavily", "firecrawl", "doubao", "anysearch"]
    )
    cfg.set_free_providers(["brave"])
    parsed = parse_query("test query")
    usable, skipped = sp.resolve_chain("free", "exa", parsed)
    # free 模式自动追加全部 keyless-capable 来源（Tavily/Exa/Firecrawl/AnySearch），
    # 即使没有密钥也按匿名档可用；DeepSeek 与豆包没有密钥仍跳过。
    assert usable == ["brave", "tavily", "exa", "firecrawl", "anysearch", "yuanbao", "searxng"]
    assert {item["provider"] for item in skipped} >= {"deepseek", "doubao"}
    cfg.set_provider_enabled("brave", False)
    usable, skipped = sp.resolve_chain("free", "exa", parsed)
    assert usable == ["tavily", "exa", "firecrawl", "anysearch", "yuanbao", "searxng"]
    assert {"provider": "brave", "reason": "已在 WebUI 停用"} in skipped


def test_resolve_chain_priority_and_disabled_searxng(config_env):
    cfg.add_provider_key("exa", "exa-key-123456789")
    cfg.add_provider_key("yuanbao", "yb-key-123456789")
    cfg.set_provider_order(
        ["yuanbao", "exa", "searxng", "deepseek", "tavily", "brave", "firecrawl", "doubao", "anysearch"]
    )
    usable, _ = sp.resolve_chain("priority", "", parse_query("test query"))
    # 未配置密钥的 Tavily/Firecrawl/AnySearch 通过匿名档继续可用，Brave/豆包被跳过。
    assert usable == ["yuanbao", "exa", "searxng", "tavily", "firecrawl", "anysearch"]
    cfg.set_provider_enabled("searxng", False)
    usable, skipped = sp.resolve_chain("priority", "", parse_query("test query"))
    assert usable == ["yuanbao", "exa", "tavily", "firecrawl", "anysearch"]
    assert any(item["provider"] == "searxng" and "停用" in item["reason"] for item in skipped)


def test_resolve_chain_webui_default_applies_when_request_is_empty(config_env):
    cfg.add_provider_key("exa", "exa-key-123456789")
    cfg.add_provider_key("brave", "brave-key-123456789")
    cfg.set_free_providers(["brave"])
    cfg.set_default_provider("free")
    usable, _ = sp.resolve_chain("", "", parse_query("test query"))
    # 免费清单（brave）之后自动追加 keyless-capable 来源（tavily/exa/...），
    # 再是 fallback（默认 searxng）与 WebUI 优先级补入的其余来源。
    assert usable[:3] == ["brave", "tavily", "exa"]


# ---------- SearXNG 实例地址（WebUI 配置） ----------


def test_searxng_instance_defaults_precedence_persist_and_clear(config_env, monkeypatch):
    assert cfg.DEFAULT_SEARXNG_INSTANCE == "https://searxng.example.com:59826"
    assert cfg.effective_searxng_instance() == cfg.DEFAULT_SEARXNG_INSTANCE
    monkeypatch.setenv("SEARXNG_INSTANCE", "https://env-search.example.com/base/")
    assert cfg.effective_searxng_instance() == "https://env-search.example.com/base/"
    # 调用方本次显式指定的地址仍然优先，不被管理台或环境变量劫持。
    explicit = "https://caller-search.example.com"
    assert cfg.effective_searxng_instance(explicit) == explicit
    saved = cfg.set_searxng_instance("  https://saved-search.example.com/searx/  ")
    assert saved["searxng_instance"] == "https://saved-search.example.com/searx"
    stored = json.loads(config_env.read_text(encoding="utf-8"))
    assert stored["searxng_instance"] == "https://saved-search.example.com/searx"
    assert cfg.effective_searxng_instance() == "https://saved-search.example.com/searx"
    assert cfg.effective_searxng_instance(explicit) == explicit
    # 清除 WebUI 覆盖后依次回退环境变量、内置默认值。
    assert cfg.set_searxng_instance(None)["searxng_instance"] is None
    assert cfg.effective_searxng_instance() == "https://env-search.example.com/base/"
    cfg.set_searxng_instance("https://saved-again.example.com")
    cfg.set_searxng_instance("   ")
    assert cfg.effective_searxng_instance() == "https://env-search.example.com/base/"
    monkeypatch.delenv("SEARXNG_INSTANCE")
    assert cfg.effective_searxng_instance() == cfg.DEFAULT_SEARXNG_INSTANCE


def test_searxng_instance_roundtrip_preserves_other_webui_settings(config_env):
    cfg.add_provider_key("exa", "exa-preserved-key-123")
    cfg.set_default_provider("free")
    cfg.set_provider_enabled("firecrawl", False)
    cfg.set_searxng_instance("http://[::1]:8080/searx/")
    saved = cfg.set_searxng_instance(None)
    assert saved["searxng_instance"] is None
    assert saved["keys"]["exa"] == ["exa-preserved-key-123"]
    assert saved["default_provider"] == "free"
    assert saved["disabled"] == ["firecrawl"]


@pytest.mark.parametrize(
    "bad",
    [
        123,
        ["https://example.com"],
        "search.example.com",
        "ftp://search.example.com",
        "http://",
        "https://example.com:bad",
        "https://user:pass@example.com",
        "https://example.com/search?q=x",
        "https://example.com/#fragment",
        "https://example.com/a b",
        "https://example.com/a\nb",
        "https://example.com/backslash\\x",
        "https://" + "a" * 2048,
    ],
)
def test_searxng_instance_rejects_invalid_values_without_modifying_file(config_env, bad):
    with pytest.raises(cfg.ProviderConfigError) as caught:
        cfg.set_searxng_instance(bad)
    assert "pass@" not in str(caught.value)
    assert not config_env.exists()


def test_searxng_instance_policy_and_routing_signature(config_env, monkeypatch):
    initial = cfg.search_routing_signature()
    monkeypatch.setenv("SEARXNG_INSTANCE", "https://env-signature.example.com")
    env_changed = cfg.search_routing_signature()
    assert env_changed != initial
    cfg.set_searxng_instance("https://webui-signature.example.com/")
    saved_changed = cfg.search_routing_signature()
    assert saved_changed != env_changed
    cfg.set_searxng_instance(None)
    assert cfg.search_routing_signature() == env_changed
    cfg.set_searxng_instance("https://webui-signature.example.com/")
    assert cfg.search_routing_signature() == saved_changed
