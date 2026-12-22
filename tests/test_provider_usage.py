"""官方用量元数据、密钥来源与不支持/缺密钥行为（全部离线，不发起真实请求）。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

import smart3w_provider_health as provider_health
import smart3w_provider_usage as usage
import smart3w_search_providers as sp

KNOWN_PROVIDERS = [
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
UNSUPPORTED = ("searxng", "brave", "exa", "yuanbao", "doubao", "anysearch")
SUPPORTED = ("deepseek", "tavily", "firecrawl")


def _known_key_envs() -> set[str]:
    names = {name for group in usage._KEY_ENV_CANDIDATES.values() for name in group}
    for provider in sp.PROVIDERS.values():
        names.update(getattr(provider, "key_envs", ()))
        names.update(getattr(provider, "multi_key_envs", ()))
    return names


@pytest.fixture(autouse=True)
def _isolate_usage_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in sorted(_known_key_envs()):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("SMART3W_HOME", raising=False)
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(tmp_path / "provider_config.json"))


def _write_config(keys: dict[str, list[str]]) -> None:
    path = Path(os.environ["SMART3W_PROVIDER_CONFIG_FILE"])
    path.write_text(json.dumps({"version": 1, "keys": keys}, ensure_ascii=False), encoding="utf-8")


def _forbid_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("unsupported/missing-key path must not open an HTTP client")

    monkeypatch.setattr(usage.httpx, "Client", fail)


def _dumped(result: dict[str, Any], *secrets: str) -> str:
    dumped = json.dumps(result, ensure_ascii=False, allow_nan=False)
    for secret in secrets:
        assert secret not in dumped
    return dumped


def test_meta_covers_known_providers_with_contract_fields() -> None:
    assert list(usage.PROVIDER_USAGE_META) == KNOWN_PROVIDERS
    names = usage.usage_providers()
    assert names[: len(KNOWN_PROVIDERS)] == KNOWN_PROVIDERS
    assert len(names) == len(set(names))
    for name in KNOWN_PROVIDERS:
        meta = usage.PROVIDER_USAGE_META[name]
        assert meta["label"]
        assert meta["note"]
        assert meta["docs_url"]
        assert meta["status"] == ("supported" if name in SUPPORTED else "unsupported")
        assert meta["supported"] is (name in SUPPORTED)
        if name in SUPPORTED:
            assert meta["kind"] in ("free_quota", "credits", "account_balance")
            assert meta["reason_code"] == ""
        else:
            assert meta["kind"] == "unavailable"
            assert meta["unit"] is None
            assert meta["reason_code"]
            if name != "searxng":
                assert meta["console_url"]
            assert "不支持" in meta["summary"]
    assert usage.PROVIDER_USAGE_META["tavily"]["kind"] == "free_quota"
    assert usage.PROVIDER_USAGE_META["tavily"]["unit"] == "次"
    assert usage.PROVIDER_USAGE_META["firecrawl"]["kind"] == "credits"
    assert usage.PROVIDER_USAGE_META["firecrawl"]["unit"] == "credits"
    assert usage.PROVIDER_USAGE_META["deepseek"]["kind"] == "account_balance"
    assert usage.PROVIDER_USAGE_META["deepseek"]["unit"] is None


@pytest.mark.parametrize("name", ["brave", "exa"])
def test_unsupported_with_separate_admin_api_has_no_fake_free_quota_note(name: str) -> None:
    meta = usage.PROVIDER_USAGE_META[name]
    assert meta["quota_note"] == ""
    assert "API Key" in meta["note"] or "Admin Key" in meta["note"] or "管理权限" in meta["note"]


def test_unsupported_notes_expose_official_docs_and_rule_based_quota_caveats() -> None:
    meta = usage.PROVIDER_USAGE_META
    assert "admin-api" in meta["brave"]["docs_url"]
    assert "/admin/v1/usage" in meta["brave"]["note"]
    assert "usage:read" in meta["brave"]["note"]
    assert "Admin Key" in meta["brave"]["note"]
    assert "exa.ai" in meta["exa"]["docs_url"]
    assert "Team Management" in meta["exa"]["note"]
    assert "服务账号" in meta["exa"]["note"]
    assert "searxng" in meta["searxng"]["docs_url"]
    assert "自建" in meta["searxng"]["note"] or "自托管" in meta["searxng"]["note"]
    assert meta["searxng"]["quota_note"] == ""
    assert "cloud.tencent.com" in meta["yuanbao"]["docs_url"]
    assert "TC3" in meta["yuanbao"]["note"]
    assert "SecretId/SecretKey" in meta["yuanbao"]["note"]
    assert "2,000" in meta["yuanbao"]["quota_note"]
    assert "非实时余额" in meta["yuanbao"]["quota_note"]
    assert "volcengine.com" in meta["doubao"]["docs_url"]
    assert "控制台" in meta["doubao"]["note"]
    assert "500" in meta["doubao"]["quota_note"]
    assert "非实时余额" in meta["doubao"]["quota_note"]
    assert "anysearch.com" in meta["anysearch"]["docs_url"]
    assert "Console" in meta["anysearch"]["note"]
    assert "20" in meta["anysearch"]["quota_note"]
    assert "1,000" in meta["anysearch"]["quota_note"]
    assert "2,000" in meta["anysearch"]["quota_note"]
    assert "非实时余额" in meta["anysearch"]["quota_note"]


@pytest.mark.parametrize("name", UNSUPPORTED)
def test_unsupported_provider_does_not_send_request_or_invent_values(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forbid_network(monkeypatch)
    result = usage.query_provider_usage(name)
    assert result["provider"] == name
    assert result["status"] == "unsupported"
    assert result["supported"] is False
    assert result["reason_code"] == usage.PROVIDER_USAGE_META[name]["reason_code"]
    assert result["kind"] == "unavailable"
    assert result["unit"] is None
    for field in ("remaining", "limit", "used", "percent_used"):
        assert result[field] is None
    assert result["summary"] == usage.PROVIDER_USAGE_META[name]["summary"]
    assert result["note"] == usage.PROVIDER_USAGE_META[name]["note"]
    assert result["quota_note"] == usage.PROVIDER_USAGE_META[name]["quota_note"]
    assert result["docs_url"] == usage.PROVIDER_USAGE_META[name]["docs_url"]
    assert result["keys"] == []
    assert (result["key_count"], result["ok_count"], result["error_count"]) == (0, 0, 0)
    assert isinstance(result["checked_at"], str) and result["checked_at"].endswith("Z")
    _dumped(result)


@pytest.mark.parametrize(
    ("name", "env_name"),
    [
        ("brave", "SMART3W_BRAVE_API_KEY"),
        ("exa", "EXA_API_KEY"),
        ("yuanbao", "SMART3W_YUANBAO_API_KEY"),
        ("doubao", "SMART3W_DOUBAO_API_KEY"),
        ("anysearch", "SMART3W_ANYSEARCH_API_KEY"),
    ],
)
def test_unsupported_with_env_key_reports_only_identity_without_request(
    name: str, env_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = f"test-{name}-secret-env-0001"
    monkeypatch.setenv(env_name, key)
    _forbid_network(monkeypatch)
    result = usage.query_provider_usage(name)
    assert result["status"] == "unsupported"
    assert result["supported"] is False
    assert result["summary"] == usage.PROVIDER_USAGE_META[name]["summary"]
    assert result["key_count"] == 1
    assert result["ok_count"] == 0
    assert result["error_count"] == 0
    entry = result["keys"][0]
    assert entry["status"] == "unsupported"
    assert entry["kind"] == "unavailable"
    assert entry["masked"] == sp.mask_api_key(key)
    assert key not in entry["masked"]
    assert entry["fingerprint"] == provider_health.key_fingerprint(name, key)
    assert entry["source"] == "env"
    assert entry["source_label"] == f"环境变量 {env_name}"
    assert entry["removable"] is False
    assert "未发起请求" in entry["summary"]
    assert "不支持自动查询官方用量" in entry["summary"]
    for field in ("remaining", "limit", "used", "unit", "percent_used"):
        assert entry[field] is None
    _dumped(result, key)


def test_unsupported_webui_key_is_reported_without_request(monkeypatch: pytest.MonkeyPatch) -> None:
    key = "brave-webui-test-key-0001"
    _write_config({"brave": [key]})
    _forbid_network(monkeypatch)
    result = usage.query_provider_usage("brave")
    assert result["status"] == "unsupported"
    assert result["key_count"] == 1
    entry = result["keys"][0]
    assert entry["masked"] == sp.mask_api_key(key)
    assert entry["fingerprint"] == provider_health.key_fingerprint("brave", key)
    assert entry["source"] == "webui"
    assert entry["source_label"] == "WebUI 配置"
    assert entry["removable"] is True
    assert entry["status"] == "unsupported"
    _dumped(result, key)


@pytest.mark.parametrize("name", SUPPORTED)
def test_missing_key_is_explicit_and_does_not_open_client(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forbid_network(monkeypatch)
    result = usage.query_provider_usage(name)
    meta = usage.PROVIDER_USAGE_META[name]
    assert result["provider"] == name
    assert result["status"] == "missing_key"
    assert result["supported"] is True
    assert result["kind"] == meta["kind"]
    assert result["unit"] == meta["unit"]
    assert result["reason_code"] == "missing_key"
    assert result["summary"] == f"未配置 {meta['label']} API Key，无法查询官方用量"
    assert result["docs_url"] == meta["docs_url"]
    assert result["note"] == meta["note"]
    assert result["keys"] == []
    assert (result["key_count"], result["ok_count"], result["error_count"]) == (0, 0, 0)
    for field in ("remaining", "limit", "used", "percent_used"):
        assert result[field] is None
    _dumped(result)


@pytest.mark.parametrize(
    ("alias", "canonical", "expected_status"),
    [
        ("searx", "searxng", "unsupported"),
        ("Brave-Search", "brave", "unsupported"),
        ("tencent-yuanbao", "yuanbao", "unsupported"),
        ("yuanbao-search", "yuanbao", "unsupported"),
        ("any-search", "anysearch", "unsupported"),
        ("volcengine", "doubao", "unsupported"),
        ("volcengine-search", "doubao", "unsupported"),
        ("deepseek-search", "deepseek", "missing_key"),
        ("Firecrawl_Search", "firecrawl", "missing_key"),
        ("Tavily", "tavily", "missing_key"),
    ],
)
def test_aliases_are_canonicalized_before_dispatch(
    alias: str, canonical: str, expected_status: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forbid_network(monkeypatch)
    result = usage.query_provider_usage(alias)
    assert result["provider"] == canonical
    assert result["status"] == expected_status
    assert result["keys"] == []
    _dumped(result)


@pytest.mark.parametrize("name", ["", "   ", "not-a-search-provider", "https://evil.example/usage"])
def test_unknown_provider_is_unsupported_without_request(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forbid_network(monkeypatch)
    result = usage.query_provider_usage(name)
    assert result["status"] == "unsupported"
    assert result["supported"] is False
    assert result["kind"] == "unavailable"
    assert result["reason_code"] == "unknown_provider"
    assert result["docs_url"] == ""
    assert result["keys"] == []
    if not name.strip():
        assert result["provider"] == "unknown"
        assert result["label"] == "未知 provider"
    else:
        assert result["provider"] == name.strip().lower()
    for field in ("remaining", "limit", "used", "unit", "percent_used"):
        assert result[field] is None
    _dumped(result)


def test_registered_provider_without_endpoint_reports_no_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sp.PROVIDERS, "future-search", object())
    assert "future-search" in usage.usage_providers()
    _forbid_network(monkeypatch)
    result = usage.query_provider_usage("future-search")
    assert result["provider"] == "future-search"
    assert result["label"] == "future-search"
    assert result["status"] == "unsupported"
    assert result["supported"] is False
    assert result["reason_code"] == "no_endpoint"
    assert result["kind"] == "unavailable"
    assert "暂未接入" in result["summary"]
    assert result["keys"] == []
    assert result["key_count"] == 0
    _dumped(result)


def test_fallback_key_sources_split_env_and_dedupe_webui(monkeypatch: pytest.MonkeyPatch) -> None:
    key_a = "test-doubao-env-a-0001"
    key_b = "test-doubao-env-b-0002"
    key_c = "test-doubao-env-c-0003"
    key_d = "test-doubao-webui-d-0004"
    monkeypatch.setenv("SMART3W_DOUBAO_API_KEY", f"{key_a}\n{key_b}")
    monkeypatch.setenv("SMART3W_DOUBAO_SEARCH_API_KEY", key_b)
    monkeypatch.setenv("DOUBAO_API_KEY", key_c)
    _write_config({"doubao": [key_a, key_d, key_d]})
    sources = usage._fallback_key_sources("doubao")
    keys = [key for key, _label in sources]
    labels = {key: label for key, label in sources}
    assert len(sources) == 4
    assert set(keys) == {key_a, key_b, key_c, key_d}
    assert labels[key_a] == "环境变量 SMART3W_DOUBAO_API_KEY"
    assert labels[key_b] == "环境变量 SMART3W_DOUBAO_API_KEY"
    assert labels[key_c] == "环境变量 DOUBAO_API_KEY"
    assert labels[key_d] == "WebUI 配置"


def test_fallback_key_sources_cover_anysearch_alias_env(monkeypatch: pytest.MonkeyPatch) -> None:
    key_a = "test-anysearch-env-a-0001"
    key_b = "test-anysearch-env-b-0002"
    key_c = "test-anysearch-webui-c-0003"
    monkeypatch.setenv("ANYSEARCH_SEARCH_API_KEY", key_b)
    monkeypatch.setenv("ANY_SEARCH_API_KEY", f"{key_a}; {key_a}")
    _write_config({"anysearch": [key_a, key_b, key_c, key_c]})
    sources = usage._fallback_key_sources("anysearch")
    keys = [key for key, _label in sources]
    labels = {key: label for key, label in sources}
    assert len(sources) == 3
    assert set(keys) == {key_a, key_b, key_c}
    assert labels[key_a] == "环境变量 ANY_SEARCH_API_KEY"
    assert labels[key_b] == "环境变量 ANYSEARCH_SEARCH_API_KEY"
    assert labels[key_c] == "WebUI 配置"


@pytest.mark.parametrize(
    ("name", "default_env"),
    [("doubao", "SMART3W_DOUBAO_API_KEY"), ("anysearch", "SMART3W_ANYSEARCH_API_KEY")],
)
def test_new_lookup_only_provider_exposes_env_and_webui_keys_without_request(
    name: str, default_env: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    registered = sp.PROVIDERS.get(name)
    key_envs = tuple(getattr(registered, "key_envs", ())) if registered is not None else ()
    env_name = key_envs[0] if key_envs else default_env
    env_key = f"test-{name}-env-key-0001"
    webui_key = f"test-{name}-webui-key-0002"
    monkeypatch.setenv(env_name, env_key)
    _write_config({name: [env_key, webui_key]})
    _forbid_network(monkeypatch)
    result = usage.query_provider_usage(name)
    assert result["status"] == "unsupported"
    assert result["supported"] is False
    assert result["quota_note"] == usage.PROVIDER_USAGE_META[name]["quota_note"]
    assert result["key_count"] == 2
    rows = result["keys"]
    by_source = {row["source"]: row for row in rows}
    assert set(by_source) == {"env", "webui"}
    assert by_source["env"]["fingerprint"] == provider_health.key_fingerprint(name, env_key)
    assert by_source["env"]["masked"] == sp.mask_api_key(env_key)
    assert by_source["env"]["source_label"] == f"环境变量 {env_name}"
    assert by_source["env"]["removable"] is False
    assert by_source["webui"]["fingerprint"] == provider_health.key_fingerprint(name, webui_key)
    assert by_source["webui"]["masked"] == sp.mask_api_key(webui_key)
    assert by_source["webui"]["source_label"] == "WebUI 配置"
    assert by_source["webui"]["removable"] is True
    for row in rows:
        assert row["status"] == "unsupported"
        assert row["kind"] == "unavailable"
        assert row["remaining"] is None and row["limit"] is None and row["used"] is None
    _dumped(result, env_key, webui_key)


def test_missing_private_key_helper_falls_back_to_env_and_config(monkeypatch: pytest.MonkeyPatch) -> None:
    env_key = "test-tavily-env-fallback-0001"
    webui_key = "test-tavily-webui-fallback-0002"
    monkeypatch.setenv("SMART3W_TAVILY_API_KEY", env_key)
    _write_config({"tavily": [env_key, webui_key]})
    monkeypatch.delattr(sp, "_provider_key_sources", raising=False)
    sources = usage._key_sources("tavily")
    assert [key for key, _label in sources] == [env_key, webui_key]
    assert [label for _key, label in sources] == ["环境变量 SMART3W_TAVILY_API_KEY", "WebUI 配置"]


def test_searxng_has_no_key_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    _forbid_network(monkeypatch)
    assert usage._key_sources("searxng") == []
    result = usage.query_provider_usage("searxng")
    assert result["status"] == "unsupported"
    assert result["keys"] == []
    _dumped(result)


def test_key_env_candidates_match_registered_provider_constants() -> None:
    mismatches = []
    for name, candidates in usage._KEY_ENV_CANDIDATES.items():
        registered = sp.PROVIDERS.get(name)
        if registered is None:
            continue
        actual = tuple(getattr(registered, "key_envs", ())) + tuple(getattr(registered, "multi_key_envs", ()))
        if tuple(candidates) != actual:
            mismatches.append((name, tuple(candidates), actual))
    assert mismatches == []


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (
            "doubao",
            (
                "SMART3W_DOUBAO_API_KEY",
                "DOUBAO_API_KEY",
                "DOUBAO_SEARCH_API_KEY",
                "VOLCENGINE_SEARCH_API_KEY",
                "VOLCENGINE_API_KEY",
                "SMART3W_DOUBAO_API_KEYS",
                "DOUBAO_API_KEYS",
                "DOUBAO_SEARCH_API_KEYS",
                "VOLCENGINE_SEARCH_API_KEYS",
                "VOLCENGINE_API_KEYS",
            ),
        ),
        (
            "anysearch",
            (
                "SMART3W_ANYSEARCH_API_KEY",
                "ANYSEARCH_API_KEY",
                "ANY_SEARCH_API_KEY",
                "ANYSEARCH_SEARCH_API_KEY",
                "SMART3W_ANYSEARCH_API_KEYS",
                "ANYSEARCH_API_KEYS",
                "ANY_SEARCH_API_KEYS",
                "ANYSEARCH_SEARCH_API_KEYS",
            ),
        ),
    ],
)
def test_new_provider_env_candidates_use_real_aliases_only(name: str, expected: tuple[str, ...]) -> None:
    assert tuple(usage._KEY_ENV_CANDIDATES[name]) == expected
    registered = sp.PROVIDERS.get(name)
    if registered is not None:
        actual = tuple(getattr(registered, "key_envs", ())) + tuple(getattr(registered, "multi_key_envs", ()))
        assert tuple(usage._KEY_ENV_CANDIDATES[name]) == actual


def test_volcengine_and_anysearch_multi_key_aliases_are_read_and_deduplicated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cases = {
        "doubao": (
            "VOLCENGINE_SEARCH_API_KEYS",
            "VOLCENGINE_API_KEYS",
            "VOLCENGINE_SEARCH_API_KEY",
            "VOLCENGINE_API_KEY",
        ),
        "anysearch": (
            "ANY_SEARCH_API_KEYS",
            "ANYSEARCH_SEARCH_API_KEYS",
            "ANY_SEARCH_API_KEY",
            "ANYSEARCH_SEARCH_API_KEY",
        ),
    }
    for name, env_names in cases.items():
        keys = [f"test-{name}-alias-{index}-000{index}" for index in range(1, len(env_names) + 1)]
        for env_name, key in zip(env_names, keys, strict=True):
            monkeypatch.setenv(env_name, key)
        sources = usage._key_sources(name)
        assert [key for key, _label in sources] == keys
        assert [label for _key, label in sources] == [f"环境变量 {env_name}" for env_name in env_names]
        _forbid_network(monkeypatch)
        result = usage.query_provider_usage(name)
        assert result["status"] == "unsupported"
        assert result["key_count"] == len(keys)
        assert [row["source_label"] for row in result["keys"]] == [f"环境变量 {env_name}" for env_name in env_names]
        _dumped(result, *keys)
