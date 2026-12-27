"""搜索 provider 元数据单一来源（纯叶模块，只依赖标准库）。

所有 provider 的展示信息（label/description/docs_url/accent/monogram）、展示顺序、
免 Key 匿名档、访问档、时间过滤能力与密钥环境变量声明都在本模块维护。
本模块不得导入 smart3w_webui / smart3w_provider_config / smart3w_search_providers，
以保证配置层、provider 层与 WebUI 层都能安全地单向依赖它。

字段语义（与迁移前的真实行为一一对应）：
- keyless: 是否存在无需 API Key 的匿名调用档。SearXNG 本身无需 Key，但它不是 dual-tier
  provider，其 access_modes 为 ("anonymous",)，keyless 仍为 False，以保持
  provider_keyless_capable("searxng") is False 与 WebUI keyless 字段的既有语义。
- access_modes: provider_access_modes() 的声明顺序（anonymous 在 authenticated 之前）。
- time_capable: provider 是否实现任何时间过滤参数/映射；见 smart3w_time_capabilities.py
  的 time_filter_capability()。AnySearch 接口没有时间参数，故为 False，其余 8 个为 True。
- explicit_only: 是否只能被显式点名而不能出现在自动/免费回退链中。当前所有 provider
  都参与自动链（resolve_chain/_auto_chain），没有任何 provider 是 explicit-only，故全部为
  False（保留字段以表达未来或上层策略，不改变现有路由行为）。
- key_envs / multi_key_envs: 与迁移前各 Provider 类上的顺序完全一致；key 解析顺序仍为
  multi_key_envs 后 key_envs（见 SearchProvider.api_keys / _provider_key_sources）。
- base_url 仍由 smart3w_search_providers 中的 URL 常量与各 Provider 类提供，不在此重复。
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping

SEARXNG = "searxng"


@dataclass(frozen=True)
class ProviderMeta:
    """单个搜索 provider 的只读元数据。"""

    id: str
    label: str
    description: str
    docs_url: str
    accent: str
    monogram: str
    keyless: bool
    access_modes: tuple[str, ...]
    time_capable: bool
    key_envs: tuple[str, ...] = ()
    multi_key_envs: tuple[str, ...] = ()
    explicit_only: bool = False

    def display_fields(self) -> dict[str, str]:
        """旧 WebUI PROVIDER_META 的 5 字段展示形状（新 dict，可安全修改）。"""
        return {
            "label": self.label,
            "description": self.description,
            "docs_url": self.docs_url,
            "accent": self.accent,
            "monogram": self.monogram,
        }

    def to_dict(self) -> dict[str, Any]:
        """完整元数据的 JSON 友好副本（tuple 转为 list）。"""
        return {
            "id": self.id,
            **self.display_fields(),
            "keyless": self.keyless,
            "access_modes": list(self.access_modes),
            "time_capable": self.time_capable,
            "key_envs": list(self.key_envs),
            "multi_key_envs": list(self.multi_key_envs),
            "explicit_only": self.explicit_only,
        }


_PROVIDER_META_ENTRIES: tuple[ProviderMeta, ...] = (
    ProviderMeta(
        id="searxng",
        label="SearXNG",
        description="自托管元搜索，无需 API Key；默认的免费搜索来源。",
        docs_url="https://docs.searxng.org/",
        accent="teal",
        monogram="SX",
        keyless=False,
        access_modes=("anonymous",),
        time_capable=True,
        key_envs=(),
        multi_key_envs=(),
    ),
    ProviderMeta(
        id="deepseek",
        label="DeepSeek Search",
        description="DeepSeek tools/search 接口，支持时效与查询改写。",
        docs_url="https://api-docs.deepseek.com/",
        accent="blue",
        monogram="DS",
        keyless=False,
        access_modes=("authenticated",),
        time_capable=True,
        key_envs=("SMART3W_DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY"),
        multi_key_envs=("SMART3W_DEEPSEEK_API_KEYS", "DEEPSEEK_API_KEYS"),
    ),
    ProviderMeta(
        id="tavily",
        label="Tavily",
        description="面向 AI Agent 的搜索 API，支持正文、摘要与域名过滤。",
        docs_url="https://docs.tavily.com/",
        accent="violet",
        monogram="TV",
        keyless=True,
        access_modes=("anonymous", "authenticated"),
        time_capable=True,
        key_envs=("SMART3W_TAVILY_API_KEY", "TAVILY_API_KEY"),
        multi_key_envs=("SMART3W_TAVILY_API_KEYS", "TAVILY_API_KEYS"),
    ),
    ProviderMeta(
        id="brave",
        label="Brave Search",
        description="独立网页索引，支持时效、语言与站点过滤。",
        docs_url="https://api-dashboard.search.brave.com/app/documentation/web-search",
        accent="amber",
        monogram="BR",
        keyless=False,
        access_modes=("authenticated",),
        time_capable=True,
        key_envs=("SMART3W_BRAVE_API_KEY", "BRAVE_SEARCH_API_KEY", "BRAVE_API_KEY"),
        multi_key_envs=("SMART3W_BRAVE_API_KEYS", "BRAVE_SEARCH_API_KEYS", "BRAVE_API_KEYS"),
    ),
    ProviderMeta(
        id="exa",
        label="Exa",
        description="面向研究与语义检索的搜索 API，可选返回正文。",
        docs_url="https://docs.exa.ai/",
        accent="cyan",
        monogram="EX",
        keyless=True,
        access_modes=("anonymous", "authenticated"),
        time_capable=True,
        key_envs=("SMART3W_EXA_API_KEY", "EXA_API_KEY"),
        multi_key_envs=("SMART3W_EXA_API_KEYS", "EXA_API_KEYS"),
    ),
    ProviderMeta(
        id="firecrawl",
        label="Firecrawl",
        description="网页搜索与抓取，可按需同时返回页面正文。",
        docs_url="https://docs.firecrawl.dev/",
        accent="orange",
        monogram="FC",
        keyless=True,
        access_modes=("anonymous", "authenticated"),
        time_capable=True,
        key_envs=("SMART3W_FIRECRAWL_API_KEY", "FIRECRAWL_API_KEY"),
        multi_key_envs=("SMART3W_FIRECRAWL_API_KEYS", "FIRECRAWL_API_KEYS"),
    ),
    ProviderMeta(
        id="yuanbao",
        label="元宝搜索（腾讯云）",
        description="腾讯云元宝搜索 SearchPro API，支持时效与站点范围。",
        docs_url="https://cloud.tencent.com/document/api/1806/121811",
        accent="red",
        monogram="YB",
        keyless=False,
        access_modes=("authenticated",),
        time_capable=True,
        key_envs=(
            "SMART3W_YUANBAO_API_KEY",
            "YUANBAO_API_KEY",
            "YUANBAO_SEARCH_API_KEY",
            "TENCENT_YUANBAO_API_KEY",
        ),
        multi_key_envs=(
            "SMART3W_YUANBAO_API_KEYS",
            "YUANBAO_API_KEYS",
            "YUANBAO_SEARCH_API_KEYS",
            "TENCENT_YUANBAO_API_KEYS",
        ),
    ),
    ProviderMeta(
        id="doubao",
        label="豆包搜索（火山引擎）",
        description="火山引擎 URL 联网搜索 API，每账号每月含免费额度。",
        docs_url="https://www.volcengine.com/docs/87788/2112893",
        accent="orange",
        monogram="DB",
        keyless=False,
        access_modes=("authenticated",),
        time_capable=True,
        key_envs=(
            "SMART3W_DOUBAO_API_KEY",
            "DOUBAO_API_KEY",
            "DOUBAO_SEARCH_API_KEY",
            "VOLCENGINE_SEARCH_API_KEY",
            "VOLCENGINE_API_KEY",
        ),
        multi_key_envs=(
            "SMART3W_DOUBAO_API_KEYS",
            "DOUBAO_API_KEYS",
            "DOUBAO_SEARCH_API_KEYS",
            "VOLCENGINE_SEARCH_API_KEYS",
            "VOLCENGINE_API_KEYS",
        ),
    ),
    ProviderMeta(
        id="anysearch",
        label="AnySearch",
        description="AnySearch 网页搜索 API，按免费/套餐额度调用。",
        docs_url="https://www.anysearch.com/",
        accent="violet",
        monogram="AS",
        keyless=True,
        access_modes=("anonymous", "authenticated"),
        time_capable=False,
        key_envs=(
            "SMART3W_ANYSEARCH_API_KEY",
            "ANYSEARCH_API_KEY",
            "ANY_SEARCH_API_KEY",
            "ANYSEARCH_SEARCH_API_KEY",
        ),
        multi_key_envs=(
            "SMART3W_ANYSEARCH_API_KEYS",
            "ANYSEARCH_API_KEYS",
            "ANY_SEARCH_API_KEYS",
            "ANYSEARCH_SEARCH_API_KEYS",
        ),
    ),
)

# 只读映射：外部只能读取，不能替换或修改条目。
PROVIDER_METAS: Mapping[str, ProviderMeta] = MappingProxyType(
    {meta.id: meta for meta in _PROVIDER_META_ENTRIES}
)
PROVIDER_ORDER: tuple[str, ...] = tuple(meta.id for meta in _PROVIDER_META_ENTRIES)
EXTERNAL_PROVIDER_ORDER: tuple[str, ...] = tuple(
    name for name in PROVIDER_ORDER if name != SEARXNG
)
PROVIDER_NAMES: tuple[str, ...] = PROVIDER_ORDER
KEYLESS_PROVIDERS: frozenset[str] = frozenset(
    name for name, meta in PROVIDER_METAS.items() if meta.keyless
)
# auto 路由且需要正文（need_content=True）时的既有优先顺序；
# 与展示顺序不同（searxng 与 brave 位置特殊），集中在此以保持路由行为不变。
NEED_CONTENT_PROVIDER_ORDER: tuple[str, ...] = (
    "deepseek",
    "tavily",
    "exa",
    "firecrawl",
    "yuanbao",
    "doubao",
    "anysearch",
    SEARXNG,
    "brave",
)


def _normalize_name(name: object) -> str:
    return str(name or "").strip().lower()


def get_provider_meta(name: object) -> ProviderMeta | None:
    """按 provider 名（大小写/首尾空白不敏感）取元数据；未知名称返回 None。"""
    return PROVIDER_METAS.get(_normalize_name(name))


def require_provider_meta(name: object) -> ProviderMeta:
    """按 provider 名取元数据；未知名称抛 KeyError。"""
    meta = get_provider_meta(name)
    if meta is None:
        raise KeyError(f"unknown provider: {name}")
    return meta


def provider_meta_dict(name: object) -> dict[str, Any] | None:
    """完整元数据的 JSON 友好 dict；未知名称返回 None。"""
    meta = get_provider_meta(name)
    return meta.to_dict() if meta is not None else None


def provider_label(name: object) -> str:
    """展示用 label；未知名称回退为规范化后的名称字符串（不抛异常）。"""
    meta = get_provider_meta(name)
    return meta.label if meta is not None else _normalize_name(name)


def provider_display_meta() -> dict[str, dict[str, str]]:
    """旧 WebUI PROVIDER_META 形状（dict[str, dict] 仅 5 个展示字段），按展示顺序返回新副本。"""
    return {name: PROVIDER_METAS[name].display_fields() for name in PROVIDER_ORDER}
