"""Provider 元数据单一来源（smart3w_provider_meta）的契约与兼容性测试。"""

from __future__ import annotations

import ast
import dataclasses
import re
import sys
from pathlib import Path
from types import MappingProxyType

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import smart3w_provider_config as cfg  # noqa: E402
import smart3w_provider_usage as usage  # noqa: E402
import smart3w_search_providers as sp  # noqa: E402
import smart3w_time_capabilities as time_caps  # noqa: E402
import smart3w_webui as ui  # noqa: E402
from smart3w_provider_meta import (  # noqa: E402
    EXTERNAL_PROVIDER_ORDER,
    KEYLESS_PROVIDERS,
    NEED_CONTENT_PROVIDER_ORDER,
    PROVIDER_METAS,
    PROVIDER_NAMES,
    PROVIDER_ORDER,
    SEARXNG,
    ProviderMeta,
    get_provider_meta,
    provider_display_meta,
    provider_label,
    provider_meta_dict,
    require_provider_meta,
)
from smart3w_query import parse_query  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

EXPECTED_ORDER = (
    "searxng",
    "deepseek",
    "tavily",
    "brave",
    "exa",
    "firecrawl",
    "yuanbao",
    "doubao",
    "anysearch",
)
EXPECTED_KEYLESS = frozenset({"tavily", "exa", "firecrawl", "anysearch"})
EXPECTED_ACCESS_MODES = {
    "searxng": ("anonymous",),
    "deepseek": ("authenticated",),
    "tavily": ("anonymous", "authenticated"),
    "brave": ("authenticated",),
    "exa": ("anonymous", "authenticated"),
    "firecrawl": ("anonymous", "authenticated"),
    "yuanbao": ("authenticated",),
    "doubao": ("authenticated",),
    "anysearch": ("anonymous", "authenticated"),
}
EXPECTED_KEY_ENVS = {
    "searxng": (),
    "deepseek": ("SMART3W_DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY"),
    "tavily": ("SMART3W_TAVILY_API_KEY", "TAVILY_API_KEY"),
    "brave": ("SMART3W_BRAVE_API_KEY", "BRAVE_SEARCH_API_KEY", "BRAVE_API_KEY"),
    "exa": ("SMART3W_EXA_API_KEY", "EXA_API_KEY"),
    "firecrawl": ("SMART3W_FIRECRAWL_API_KEY", "FIRECRAWL_API_KEY"),
    "yuanbao": (
        "SMART3W_YUANBAO_API_KEY",
        "YUANBAO_API_KEY",
        "YUANBAO_SEARCH_API_KEY",
        "TENCENT_YUANBAO_API_KEY",
    ),
    "doubao": (
        "SMART3W_DOUBAO_API_KEY",
        "DOUBAO_API_KEY",
        "DOUBAO_SEARCH_API_KEY",
        "VOLCENGINE_SEARCH_API_KEY",
        "VOLCENGINE_API_KEY",
    ),
    "anysearch": (
        "SMART3W_ANYSEARCH_API_KEY",
        "ANYSEARCH_API_KEY",
        "ANY_SEARCH_API_KEY",
        "ANYSEARCH_SEARCH_API_KEY",
    ),
}
EXPECTED_MULTI_KEY_ENVS = {
    "searxng": (),
    "deepseek": ("SMART3W_DEEPSEEK_API_KEYS", "DEEPSEEK_API_KEYS"),
    "tavily": ("SMART3W_TAVILY_API_KEYS", "TAVILY_API_KEYS"),
    "brave": ("SMART3W_BRAVE_API_KEYS", "BRAVE_SEARCH_API_KEYS", "BRAVE_API_KEYS"),
    "exa": ("SMART3W_EXA_API_KEYS", "EXA_API_KEYS"),
    "firecrawl": ("SMART3W_FIRECRAWL_API_KEYS", "FIRECRAWL_API_KEYS"),
    "yuanbao": (
        "SMART3W_YUANBAO_API_KEYS",
        "YUANBAO_API_KEYS",
        "YUANBAO_SEARCH_API_KEYS",
        "TENCENT_YUANBAO_API_KEYS",
    ),
    "doubao": (
        "SMART3W_DOUBAO_API_KEYS",
        "DOUBAO_API_KEYS",
        "DOUBAO_SEARCH_API_KEYS",
        "VOLCENGINE_SEARCH_API_KEYS",
        "VOLCENGINE_API_KEYS",
    ),
    "anysearch": (
        "SMART3W_ANYSEARCH_API_KEYS",
        "ANYSEARCH_API_KEYS",
        "ANY_SEARCH_API_KEYS",
        "ANYSEARCH_SEARCH_API_KEYS",
    ),
}
EXPECTED_DISPLAY = {
    "searxng": ("SearXNG", "SX", "teal", "https://docs.searxng.org/"),
    "deepseek": ("DeepSeek Search", "DS", "blue", "https://api-docs.deepseek.com/"),
    "tavily": ("Tavily", "TV", "violet", "https://docs.tavily.com/"),
    "brave": (
        "Brave Search",
        "BR",
        "amber",
        "https://api-dashboard.search.brave.com/app/documentation/web-search",
    ),
    "exa": ("Exa", "EX", "cyan", "https://docs.exa.ai/"),
    "firecrawl": ("Firecrawl", "FC", "orange", "https://docs.firecrawl.dev/"),
    "yuanbao": (
        "元宝搜索（腾讯云）",
        "YB",
        "red",
        "https://cloud.tencent.com/document/api/1806/121811",
    ),
    "doubao": (
        "豆包搜索（火山引擎）",
        "DB",
        "orange",
        "https://www.volcengine.com/docs/87788/2112893",
    ),
    "anysearch": ("AnySearch", "AS", "violet", "https://www.anysearch.com/"),
}


@pytest.fixture
def clean_env(tmp_path, monkeypatch):
    for meta in PROVIDER_METAS.values():
        for var in (*meta.key_envs, *meta.multi_key_envs):
            monkeypatch.delenv(var, raising=False)
    for var in (
        "SMART3W_SEARCH_PROVIDER",
        "SMART3W_SEARCH_FREE_PROVIDERS",
        "SMART3W_SEARCH_FALLBACKS",
        "SEARXNG_INSTANCE",
        "SMART3W_PROVIDER_CONFIG_FILE",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(tmp_path / "provider_config.json"))
    return tmp_path


def test_provider_meta_is_pure_leaf_module():
    source = (ROOT / "smart3w_provider_meta.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported <= {"__future__", "dataclasses", "types", "typing"}
    assert not any(name.startswith("smart3w_") for name in imported)


def test_nine_providers_metadata_complete_and_values_match_legacy_behavior():
    assert PROVIDER_ORDER == EXPECTED_ORDER
    assert PROVIDER_NAMES == EXPECTED_ORDER
    assert EXTERNAL_PROVIDER_ORDER == EXPECTED_ORDER[1:]
    assert tuple(PROVIDER_METAS) == EXPECTED_ORDER
    assert SEARXNG == "searxng"
    assert KEYLESS_PROVIDERS == EXPECTED_KEYLESS
    for name in EXPECTED_ORDER:
        meta = PROVIDER_METAS[name]
        assert isinstance(meta, ProviderMeta) and meta.id == name
        assert meta.label and meta.description and meta.docs_url.startswith("https://")
        label, monogram, accent, docs_url = EXPECTED_DISPLAY[name]
        assert (meta.label, meta.monogram, meta.accent, meta.docs_url) == (label, monogram, accent, docs_url)
        assert meta.keyless is (name in EXPECTED_KEYLESS)
        assert meta.access_modes == EXPECTED_ACCESS_MODES[name]
        assert meta.key_envs == EXPECTED_KEY_ENVS[name]
        assert meta.multi_key_envs == EXPECTED_MULTI_KEY_ENVS[name]
        assert meta.time_capable is (name != "anysearch")
        assert meta.explicit_only is False
        assert not set(meta.key_envs) & set(meta.multi_key_envs)
        if name == SEARXNG:
            assert meta.keyless is False
            assert meta.access_modes == ("anonymous",)
            assert meta.key_envs == () and meta.multi_key_envs == ()
        else:
            assert meta.key_envs and meta.multi_key_envs
            assert ("anonymous" in meta.access_modes) is meta.keyless
            assert "authenticated" in meta.access_modes


def test_provider_meta_and_containers_are_immutable():
    meta = PROVIDER_METAS["exa"]
    assert dataclasses.is_dataclass(meta)
    with pytest.raises(dataclasses.FrozenInstanceError):
        meta.label = "changed"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        meta.keyless = True  # type: ignore[misc]
    assert isinstance(PROVIDER_METAS, MappingProxyType)
    with pytest.raises(TypeError):
        PROVIDER_METAS["exa"] = meta  # type: ignore[index]
    with pytest.raises(TypeError):
        PROVIDER_METAS["new"] = meta  # type: ignore[index]
    for item in PROVIDER_METAS.values():
        assert isinstance(item.access_modes, tuple)
        assert isinstance(item.key_envs, tuple)
        assert isinstance(item.multi_key_envs, tuple)
    display = provider_display_meta()
    display["exa"]["label"] = "mutated"
    assert provider_display_meta()["exa"]["label"] == "Exa"
    full = provider_meta_dict("exa")
    assert full is not None
    full["access_modes"].append("x")
    full["key_envs"].append("x")
    assert provider_meta_dict("exa")["access_modes"] == ["anonymous", "authenticated"]
    assert provider_meta_dict("exa")["key_envs"] == ["SMART3W_EXA_API_KEY", "EXA_API_KEY"]
    assert provider_meta_dict("missing") is None
    with pytest.raises(KeyError):
        require_provider_meta("missing")
    assert get_provider_meta("missing") is None
    assert provider_label(" Exa ") == "Exa"
    assert provider_label("missing") == "missing"
    assert provider_label("") == ""


def test_legacy_exports_derive_from_single_source(monkeypatch):
    assert cfg.SEARXNG == SEARXNG
    assert cfg.EXTERNAL_PROVIDER_ORDER == EXTERNAL_PROVIDER_ORDER
    assert cfg.PROVIDER_NAMES == PROVIDER_NAMES
    assert ui.PROVIDER_META == provider_display_meta()
    assert list(ui.PROVIDER_META) == list(PROVIDER_ORDER)
    for name, meta in PROVIDER_METAS.items():
        assert ui.PROVIDER_META[name] == meta.display_fields()
        assert set(ui.PROVIDER_META[name]) == {"label", "description", "docs_url", "accent", "monogram"}
        assert isinstance(ui.PROVIDER_META[name], dict)
    assert sp.KEYLESS_PROVIDERS is KEYLESS_PROVIDERS
    # 读取路径单一：provider_display_meta 逐项调用 ProviderMeta.display_fields()。
    monkeypatch.setattr(
        ProviderMeta,
        "display_fields",
        lambda self: {"label": "probe:" + self.id, "description": "", "docs_url": "", "accent": "", "monogram": ""},
    )
    probe = provider_display_meta()
    assert list(probe) == list(PROVIDER_ORDER)
    assert all(probe[name]["label"] == "probe:" + name for name in PROVIDER_ORDER)


def test_consumers_have_no_handwritten_provider_metadata_copies():
    webui_src = (ROOT / "smart3w_webui.py").read_text(encoding="utf-8")
    config_src = (ROOT / "smart3w_provider_config.py").read_text(encoding="utf-8")
    sp_src = (ROOT / "smart3w_search_providers.py").read_text(encoding="utf-8")
    time_src = (ROOT / "smart3w_time_capabilities.py").read_text(encoding="utf-8")
    usage_src = (ROOT / "smart3w_provider_usage.py").read_text(encoding="utf-8")
    assert "PROVIDER_META: dict[str, dict[str, str]] = provider_display_meta()" in webui_src
    assert "PROVIDER_META = {" not in webui_src
    for meta in PROVIDER_METAS.values():
        assert meta.docs_url not in webui_src
    assert "from smart3w_provider_meta import" in config_src
    assert "EXTERNAL_PROVIDER_ORDER = (" not in config_src
    assert "PROVIDER_NAMES = (" not in config_src
    assert not re.search(r"SMART3W_[A-Z0-9_]+_(?:API_KEY|API_KEYS)\b", sp_src)
    assert "KEYLESS_PROVIDERS = frozenset" not in sp_src
    assert "require_provider_meta" in sp_src
    assert "PROVIDER_TIME_NAMES = frozenset(PROVIDER_ORDER)" in time_src
    assert not re.search(r"SMART3W_[A-Z0-9_]+_(?:API_KEY|API_KEYS)\b", usage_src)
    assert "PROVIDER_METAS" in usage_src


def test_provider_instances_and_registry_match_metadata():
    assert sp.provider_names() == list(PROVIDER_ORDER)
    assert list(sp.PROVIDERS) == list(EXTERNAL_PROVIDER_ORDER)
    assert sp.KEYLESS_PROVIDERS == KEYLESS_PROVIDERS
    for name, provider in sp.PROVIDERS.items():
        meta = require_provider_meta(name)
        assert type(provider).name == name
        assert provider.key_envs == meta.key_envs
        assert provider.multi_key_envs == meta.multi_key_envs
        assert provider.keyless_capable is meta.keyless
        assert provider.access_modes == meta.access_modes
        assert provider.time_capable is meta.time_capable
        assert provider.base_url.startswith("https://")
        assert type(provider).key_envs == meta.key_envs
        assert type(provider).multi_key_envs == meta.multi_key_envs
        assert type(provider).keyless_capable is meta.keyless
        assert type(provider).access_modes == meta.access_modes
        assert type(provider).time_capable is meta.time_capable
        assert sp.provider_keyless_capable(name) is meta.keyless
        assert sp.provider_access_modes(name) == list(meta.access_modes)
    for name, meta in PROVIDER_METAS.items():
        assert sp.provider_keyless_capable(name) is meta.keyless
        assert sp.provider_access_modes(name) == list(meta.access_modes)
    assert sp.provider_keyless_capable("unknown") is False
    assert sp.provider_access_modes("unknown") == []
    assert sp.provider_keyless_capable(" Exa ") is True
    assert sp.provider_access_modes(" Exa ") == ["anonymous", "authenticated"]


def test_provider_status_shape_and_values(clean_env):
    statuses = sp.provider_status()
    assert [item["name"] for item in statuses] == list(PROVIDER_ORDER)
    searxng = statuses[0]
    assert searxng["available"] is True
    assert searxng["keyless"] is False
    assert searxng["access_modes"] == ["anonymous"]
    assert searxng["key_env"] == []
    assert searxng["base_url"] == sp.effective_searxng_instance()
    for item in statuses[1:]:
        meta = require_provider_meta(item["name"])
        assert item["keyless"] is meta.keyless
        assert item["access_modes"] == list(meta.access_modes)
        assert item["key_env"] == list(meta.key_envs)
        assert item["multi_key_env"] == list(meta.multi_key_envs)
        assert item["key_count"] == 0
        assert item["available"] is meta.keyless


def test_provider_capability_helpers_read_metadata_dynamically(monkeypatch):
    probe = ProviderMeta(
        id="probe",
        label="Probe",
        description="probe",
        docs_url="https://example.test/",
        accent="blue",
        monogram="PR",
        keyless=True,
        access_modes=("anonymous", "authenticated"),
        time_capable=True,
    )
    monkeypatch.setattr(sp, "get_provider_meta", lambda name: probe if str(name).strip().lower() == "probe" else None)
    assert sp.provider_keyless_capable("probe") is True
    assert sp.provider_access_modes("probe") == ["anonymous", "authenticated"]
    assert sp.provider_keyless_capable("other") is False
    assert sp.provider_access_modes("other") == []


def test_need_content_order_is_single_source_and_routing_unchanged():
    assert NEED_CONTENT_PROVIDER_ORDER == (
        "deepseek",
        "tavily",
        "exa",
        "firecrawl",
        "yuanbao",
        "doubao",
        "anysearch",
        "searxng",
        "brave",
    )
    assert set(NEED_CONTENT_PROVIDER_ORDER) == set(PROVIDER_ORDER)
    assert len(NEED_CONTENT_PROVIDER_ORDER) == len(set(NEED_CONTENT_PROVIDER_ORDER)) == 9
    chain = sp._auto_chain(parse_query("python"), True, "", "")
    assert chain == list(NEED_CONTENT_PROVIDER_ORDER)
    assert sp._auto_chain(parse_query("python"), False, "", "") == [*EXTERNAL_PROVIDER_ORDER, SEARXNG]
    assert sp._auto_chain(parse_query("python"), False, "bing", "") == [SEARXNG, *EXTERNAL_PROVIDER_ORDER]


def test_time_capabilities_and_usage_tables_derive_from_metadata():
    assert time_caps.PROVIDER_TIME_NAMES == frozenset(PROVIDER_ORDER)
    for name, meta in PROVIDER_METAS.items():
        assert (name in time_caps.PROVIDER_TIME_NAMES) is True
        assert meta.time_capable is (name != "anysearch")
    assert usage._KEY_ENV_CANDIDATES == {
        name: (*meta.key_envs, *meta.multi_key_envs) for name, meta in PROVIDER_METAS.items() if name != SEARXNG
    }
    for name in PROVIDER_ORDER:
        assert usage._canonical_provider(name) == name
        assert usage._ALIASES.get(name, name) == name
    for alias, target in usage._ALIASES.items():
        assert target in PROVIDER_METAS
    for alias, target in cfg.PROVIDER_ALIASES.items():
        assert usage._canonical_provider(alias) == target
        assert target in PROVIDER_METAS
    providers = usage.usage_providers()
    assert len(providers) == len(set(providers))
    assert SEARXNG in providers


def test_webui_build_ui_state_provider_fields_stay_compatible(clean_env):
    state = ui.build_ui_state("test-version")
    assert state["version"] == "test-version"
    assert state["order"] == list(PROVIDER_ORDER)
    assert state["free"]["providers"] == [SEARXNG]
    assert [item["name"] for item in state["providers"]] == list(PROVIDER_ORDER)
    expected_keys = {
        "name",
        "label",
        "description",
        "docs_url",
        "accent",
        "monogram",
        "enabled",
        "free",
        "available",
        "keyless",
        "access_modes",
        "anonymous_fingerprint",
        "endpoint",
        "key_envs",
        "multi_key_envs",
        "keys",
        "key_count",
        "supports_keys",
    }
    for item in state["providers"]:
        name = item["name"]
        meta = PROVIDER_METAS[name]
        assert set(item) == expected_keys
        assert "time_capable" not in item and "explicit_only" not in item
        assert {
            key: item[key] for key in ("label", "description", "docs_url", "accent", "monogram")
        } == meta.display_fields()
        assert {
            key: item[key] for key in ("label", "description", "docs_url", "accent", "monogram")
        } == ui.PROVIDER_META[name]
        assert item["enabled"] is True
        assert item["free"] is (name == SEARXNG)
        assert item["access_modes"] == list(meta.access_modes)
        assert item["key_envs"] == list(meta.key_envs)
        assert item["multi_key_envs"] == list(meta.multi_key_envs)
        assert item["key_count"] == len(item["keys"]) == 0
        if name == SEARXNG:
            assert item["supports_keys"] is False
            assert item["available"] is True
            assert item["keyless"] is False
            assert item["anonymous_fingerprint"] == ""
            assert item["endpoint"] == ui.DEFAULT_SEARXNG_INSTANCE
        else:
            provider = sp.PROVIDERS[name]
            assert item["supports_keys"] is True
            assert item["available"] is meta.keyless
            assert item["keyless"] is meta.keyless
            assert item["endpoint"] == provider.base_url
            assert item["anonymous_fingerprint"] == (sp.anonymous_fingerprint(name) if meta.keyless else "")
